"""Typed linear execution, bounded search back-edge, optional data quality branches.

The client transmits only names and parameters. Handlers here are trusted local
capabilities. There is no script evaluator, module path or arbitrary network target.
"""

from dataclasses import dataclass
from typing import Callable, Literal
from fastapi import APIRouter, Depends, Header, HTTPException, Path
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from . import opt_evidence
from .cap_plugins import COMPOSITE
from .opt_evidence import verify_binding as verify_binding
from .core import require, actor, audit, get_db, load, dump, now, uid
from .opt_rules import (
    BASELINE,
    fingerprint,
    partition,
    score,
    generate,
    CONFIRM,
    compare,
    score_issues,
)


class Params(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, str_strip_whitespace=True)


class Node(Params):
    use: str = Field(min_length=1, max_length=64)
    params: dict = Field(default_factory=dict)


class Flow(Params):
    protocol: Literal["fdg/optimization@1", "fdg/0.1"]
    name: str = Field(min_length=1, max_length=80)
    nodes: list[Node] = Field(min_length=1, max_length=20)
    parent: str | None = Field(None, max_length=80)

    @model_validator(mode="before")
    @classmethod
    def import_workflow(cls, value):
        if not isinstance(value, dict):
            return value
        if value.get("kind") == "WorkflowTemplate" or "steps" in value:
            fields = [
                k
                for k in (
                    "trigger",
                    "pins",
                    "limits",
                    "entry",
                    "steps",
                    "outputs",
                    "bindings",
                )
                if k in value
            ]
            raise HTTPException(
                422,
                "WorkflowTemplate 不可自动迁移到 fdg/optimization@1。请将以下设计字段转换为受支持的线性节点和独立预算配置："
                + "、".join(fields or ["kind"]),
            )
        metadata = {"id", "family", "revision", "created_at", "digest"}
        if metadata.issubset(value):
            raw = {k: v for k, v in value.items() if k not in metadata}
            if "parent" in raw or fingerprint(raw) != value["digest"]:
                raise HTTPException(422, "导出流程的内容摘要不符，请重新导出。")
            return raw
        return value


class ToolRef(Params):
    tool_id: str = Field(min_length=1, max_length=100)
    binding_digest: str = Field(pattern="^[a-f0-9]{64}$")


class Rule(Params):
    when: list[Literal["CONFIRMED", "PENDING", "REJECTED"]] = Field(
        min_length=1, max_length=3
    )
    then: Literal["success", "withhold"]


class Branches(Params):
    rules: list[Rule] = Field(min_length=1, max_length=3)


class Coverage(Params):
    min_pct: int = Field(80, ge=0, le=100)


class Threshold(Params):
    min_count: int = Field(1, ge=1, le=500)


class Evidence(Params):
    missing: Literal["queue", "pause"] = "queue"


class Order(Params):
    by: Literal["status", "request_id", "id"] = "status"


@dataclass(frozen=True)
class Capability:
    title: str
    takes: str
    gives: str
    phase: str
    schema: type[Params]
    handler: Callable
    recovery: str
    optional: bool


REGISTRY: dict[str, Capability] = {}


def capability(
    name,
    title,
    src,
    dst,
    phase,
    schema=Params,
    *,
    recovery="校正输入后另起版本",
    optional=False,
):
    def register(fn):
        REGISTRY[name] = Capability(
            title, src, dst, phase, schema, fn, recovery, optional
        )
        return fn

    return register


def trace(r, node, result, summary):
    r.setdefault("node_log", []).append(
        {
            "use": node["use"],
            "at": now(),
            "result": result,
            "summary": summary,
            "round": len(r["rounds"]) + (REGISTRY[node["use"]].phase == "search"),
        }
    )


def block(r, reason, state="review"):
    r.update(state=state, reason=reason)
    return "blocked", reason


@capability("snapshot.read@1", "读取冻结快照", "snapshot", "rows", "prepare")
def read(r, c, p):
    c["rows"] = r["snapshot"]
    return "ok", f"已锁定 {len(c['rows'])} 笔请求"


@capability(
    COMPOSITE,
    "组合工具核对回执",
    "rows",
    "rows",
    "prepare",
    ToolRef,
    recovery="核对组合工具的授权、来源版本和回复时点证据后重新冻结",
    optional=True,
)
def check_evidence(r, c, p):
    return opt_evidence.reconcile(r, c)


@capability(
    "evidence.coverage@1",
    "要求证据覆盖率",
    "rows",
    "rows",
    "prepare",
    Coverage,
    recovery="补齐时点回执并重新冻结样本",
    optional=True,
)
def coverage(r, c, p):
    rows = c["rows"]
    good = sum(row["status"] is not None for row in rows)
    ratio = 100 * good / len(rows)
    if ratio < p["min_pct"]:
        return block(r, f"覆盖率 {ratio:.1f}% 低于 {p['min_pct']}%，请补证后重建快照")
    return "ok", f"证据覆盖率 {ratio:.1f}%"


@capability(
    "evidence.partition@1",
    "按时点证据分流",
    "rows",
    "known",
    "prepare",
    Evidence,
    recovery="补证后关联新快照，既有记录不改写",
)
def split(r, c, p):
    known, gaps = partition(c["rows"])
    c["known"] = known
    if not known or (gaps and p["missing"] == "pause"):
        return block(r, "证据不足，已保留补证清单。补齐后请创建新快照。", "handoff")
    return "branch" if gaps else "ok", f"继续 {len(known)} 笔，独立补证 {len(gaps)} 笔"


@capability(
    "evidence.minimum@1",
    "要求最少可评数量",
    "known",
    "known",
    "prepare",
    Threshold,
    optional=True,
)
def minimum(r, c, p):
    n = len(c["known"])
    if n < p["min_count"]:
        return block(r, f"可评样本 {n} 笔，不足 {p['min_count']} 笔")
    return "ok", f"可评 {n} 笔"


@capability(
    "evidence.order@1",
    "调整回放顺序",
    "known",
    "known",
    "prepare",
    Order,
    optional=True,
)
def order(r, c, p):
    c["known"] = sorted(c["known"], key=lambda row: row[p["by"]])
    return "ok", "按 " + p["by"] + " 排序，分母保持不变"


@capability("diagnosis.cluster@1", "按误报状态聚类", "known", "diagnosis", "prepare")
def diagnose(r, c, p):
    r["replay_order"] = [row["id"] for row in c["known"]]
    r["baseline"] = score(r["snapshot"], BASELINE)
    if not r["baseline"]["false_claims"]:
        r.update(state="stable", reason="当前开发集未发现可修复的规则误报。")
        return "stable", r["reason"]
    return "ok", f"发现 {len(r['baseline']['mistakes'])} 类规则误报"


@capability(
    "optimizer.generate@1",
    "按反馈生成候选",
    "diagnosis",
    "candidates",
    "search",
    recovery="候选重复或无进展时停止，转人工复核",
)
def propose(r, c, p):
    parent = c["parent"]
    cfg = r["config"]
    # Give the leader priority, but repair the other branch too. A single
    # replay can verify the same policy proposed by more than one branch.
    sources = [parent]
    if r["rounds"]:
        sources.extend(
            item
            for item in r["rounds"][-1]["candidates"]
            if item["digest"] != parent["digest"]
        )
    variants = {}
    for source in sources:
        proposals = (
            [CONFIRM]
            if cfg["strategy"] == "strict" and not r["rounds"]
            else generate(
                source["allow"], source["score"], c["seen"], cfg["max_candidates"]
            )
        )
        for allow in proposals:
            key = tuple(allow)
            if key not in variants and len(variants) >= cfg["max_candidates"]:
                continue
            variants.setdefault(key, []).append(fingerprint(source["allow"]))
    if not variants:
        return block(r, "没有新候选，搜索停止")
    c["variants"] = variants
    return "ok", f"从 {len(sources)} 条规则生成 {len(variants)} 个不同候选"


@capability(
    "optimizer.rules@1",
    "使用自定义条件分支",
    "diagnosis",
    "candidates",
    "search",
    Branches,
    recovery="未达标即送复核，请调整规则后重新提交",
)
def manual(r, c, p):
    matched = {
        x for rule in p["rules"] if rule["then"] == "success" for x in rule["when"]
    }
    allow = tuple(s for s in BASELINE if s in matched)
    c["variants"] = {allow: [fingerprint(c["parent"]["allow"])]}
    return "ok", f"已执行 {len(p['rules'])} 条互斥条件，未知状态禁止承诺"


def _grade(r, result):
    issues = score_issues(r["baseline"], result, r["config"]["max_errors"])
    return {"score": result, "qualified": not issues, "issues": issues}


@capability(
    "replay.compare_batch@1",
    "隔离回放与评分",
    "candidates",
    "scores",
    "search",
    recovery="缺少快照则补证，预算不足则停止本次搜索",
)
def replay(r, c, p):
    n = len(c["variants"]) * r["baseline"]["known"]
    if r["used"] + n > r["config"]["max_replays"]:
        return block(r, "剩余回放额度不足以完成本轮")
    r["used"] += n
    c["used"] = n
    c["candidates"] = []
    rows = {row["id"]: row for row in r["snapshot"]}
    for policy, parents in c["variants"].items():
        allow = list(policy)
        first = next(
            (
                i
                for i in r["replay_order"]
                if compare(rows[i], allow)["first_divergence"]
            ),
            None,
        )
        result = score(r["snapshot"], allow)
        c["candidates"].append(
            {
                "allow": allow,
                **_grade(r, result),
                "digest": fingerprint(allow),
                "parent": parents[0],
                "parents": parents,
                "first": first,
            }
        )
    return "ok", f"本轮回放 {n} 次，未连接外部系统"


@capability(
    "replay.require_gain@1",
    "最少须修复的误报数",
    "scores",
    "scores",
    "search",
    Threshold,
    optional=True,
)
def gain(r, c, p):
    for item in c["candidates"]:
        fixed = r["baseline"]["false_claims"] - item["score"]["false_claims"]
        if fixed < p["min_count"]:
            reason = f"至少需修复 {p['min_count']} 笔误报，当前只修复了 {fixed} 笔。"
            item.update(qualified=False, reason=reason)
            item["issues"].append(
                dict(
                    code="min_gain",
                    actual=fixed,
                    expected=p["min_count"],
                    message=reason,
                )
            )
    return "ok", f"额外要求至少修复 {p['min_count']} 笔误报"


def assess_replay(r, result):
    """Apply the frozen score filters to a single sandbox trial, without mutating the run."""
    trial = _grade(r, result)
    for node in r["workflow"]["nodes"]:
        cap = REGISTRY[node["use"]]
        if cap.phase == "search" and cap.takes == cap.gives == "scores":
            cap.handler(r, {"candidates": [trial]}, node["params"])
    return trial


@capability(
    "optimizer.rank@1",
    "按保护条件选优",
    "scores",
    "winner",
    "search",
    recovery="仅开发集反馈可进入下一轮，超限转人工复核",
)
def rank(r, c, p):
    best = min(
        c["candidates"], key=lambda v: (not v["qualified"], v["score"]["false_claims"])
    )
    c["round"] = {
        "round": len(r["rounds"]) + 1,
        "candidates": c["candidates"],
        "used": c["used"],
        "completed_at": now(),
    }
    r["leader"] = best
    if best["qualified"]:
        r.update(state="candidate", winner=best)
        return "ok", "候选通过开发条件，等待独立验收"
    if (
        c["manual"]
        or best["score"]["false_claims"] >= c["parent"]["score"]["false_claims"]
    ):
        return block(r, "当前候选未满足保护条件或无进展，需人工复查")
    if (
        len(r["rounds"]) + 1 >= r["config"]["max_rounds"]
        or r["used"] >= r["config"]["max_replays"]
    ):
        return block(r, "通过条件未满足，已用完轮次或回放额度")
    return "iterate", "未满足开发条件，仅回传开发集错误分布"


@capability(
    "evaluation.gate@1",
    "独立验收",
    "winner",
    "report",
    "gate",
    recovery="仅允许一次独立验收，未通过即转复核",
)
def gate(r, c, p):
    c["evaluate"](c["db"], c["tenant"], r)
    return (
        ("ok", "独立验收通过，等待另一人审批")
        if r["state"] == "approval"
        else ("blocked", r["reason"])
    )


DEFAULT = {
    "protocol": "fdg/optimization@1",
    "name": "预约回复 · 受限搜索",
    "nodes": [
        {"use": key, "params": cap.schema().model_dump()}
        for key, cap in REGISTRY.items()
        if not cap.optional and cap.schema is not Branches
    ],
}


def compile_flow(flow):
    current = "snapshot"
    result = []
    seen = set()
    for i, node in enumerate(flow.nodes, 1):
        cap = REGISTRY.get(node.use)
        if not cap or node.use in seen:
            raise HTTPException(422, f"节点 {i} 未注册或重复")
        if cap.takes != current:
            raise HTTPException(
                422, f"节点 {i}「{cap.title}」需要 {cap.takes}，上游提供 {current}"
            )
        try:
            params = cap.schema.model_validate(node.params).model_dump()
        except ValidationError:
            raise HTTPException(422, f"节点 {i}「{cap.title}」参数不符合契约") from None
        if cap.schema is Branches:
            states = [x for rule in params["rules"] for x in rule["when"]]
            if sorted(states) != sorted(BASELINE):
                raise HTTPException(
                    422, "已知状态须逐一覆盖且互斥。请检查重复或遗漏的分支。"
                )
        result.append({"use": node.use, "params": params})
        seen.add(node.use)
        current = cap.gives
    if current != "report":
        raise HTTPException(422, "流程必须以独立验收结束，不能跳过保护节点")
    return {"protocol": flow.protocol, "name": flow.name, "nodes": result}


def execute(r, phase, **execution):
    spec = r["workflow"]
    ctx = {
        **execution,
        "manual": any(n["use"] == "optimizer.rules@1" for n in spec["nodes"]),
    }
    for node in spec["nodes"]:
        cap = REGISTRY[node["use"]]
        if cap.phase != phase:
            continue
        result, summary = cap.handler(r, ctx, node["params"])
        trace(r, node, result, summary)
        if result in ("blocked", "stable"):
            r["recovery"] = cap.recovery
            break
    if "round" in ctx:
        r["rounds"].append(ctx["round"])


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS opt_workflows(
        tenant TEXT, id TEXT, family TEXT, revision INTEGER, data TEXT,
        actor TEXT, created_at TEXT, PRIMARY KEY(tenant,id),UNIQUE(tenant,family,revision))""")
    db.execute("""CREATE TABLE IF NOT EXISTS opt_workflow_saves(
        tenant TEXT NOT NULL, actor TEXT NOT NULL, operation_id TEXT NOT NULL,
        request_digest TEXT NOT NULL, workflow_id TEXT NOT NULL,
        PRIMARY KEY(tenant,actor,operation_id),
        FOREIGN KEY(tenant,workflow_id) REFERENCES opt_workflows(tenant,id))""")


def resolve(db, tenant, ref):
    if not ref:
        return {
            **DEFAULT,
            "id": "builtin",
            "revision": 1,
            "digest": fingerprint(DEFAULT),
        }
    q = db.execute(
        "SELECT data FROM opt_workflows WHERE tenant=? AND id=?", (tenant, ref)
    ).fetchone()
    if not q:
        raise HTTPException(404, "流程版本不存在或不可访问")
    data = load(q[0])
    raw = {key: data[key] for key in ("name", "protocol", "nodes")}
    if (
        data["digest"] != fingerprint(raw)
        or compile_flow(Flow.model_validate(raw)) != raw
    ):
        raise HTTPException(409, "流程契约已变化，需重新校验")
    opt_evidence.verify_flow(db, tenant, data)
    return data


router = APIRouter(prefix="/plans")


@router.get("/catalog")
def catalog(u=Depends(actor), db=Depends(get_db)):
    require(u, "fde")
    saved = db.execute(
        "SELECT data FROM opt_workflows WHERE tenant=? ORDER BY created_at DESC",
        (u["tenant"],),
    )
    tools = opt_evidence.available(db, u["tenant"]) if u["mode"] == "full" else []
    pinned = {t["id"]: t["binding_digest"] for t in tools}
    versions = [load(q[0]) for q in saved]
    disabled = [
        flow["id"]
        for flow in versions
        if any(
            node["use"] == COMPOSITE
            and pinned.get(node["params"]["tool_id"])
            != node["params"]["binding_digest"]
            for node in flow["nodes"]
        )
    ]
    return {
        "default": DEFAULT,
        "evidence_tools": tools,
        "disabled_workflow_ids": disabled,
        "saved": versions,
        "capabilities": {
            key: {
                "title": c.title,
                "input": c.takes,
                "output": c.gives,
                "optional": c.optional,
                "recovery": c.recovery,
                "phase": c.phase,
                "parameters": c.schema.model_json_schema(),
            }
            for key, c in REGISTRY.items()
            if key != COMPOSITE or tools
        },
    }


@router.post("/validate")
def validate(flow: Flow, u=Depends(actor), db=Depends(get_db)):
    require(u, "fde")
    compiled = compile_flow(flow)
    opt_evidence.verify_flow(db, u["tenant"], compiled)
    return compiled


_OPERATION_ID = r"^[a-zA-Z0-9_-]{8,96}$"


def _save_access(u):
    require(u, "fde")
    if u["mode"] != "full":
        raise HTTPException(403, "仅输入输出环境不能保存业务状态调优流程")


def _saved_operation(db, u, operation_id):
    return db.execute(
        """SELECT request_digest, workflow_id FROM opt_workflow_saves
        WHERE tenant=? AND actor=? AND operation_id=?""",
        (u["tenant"], u["id"], operation_id),
    ).fetchone()


@router.get("/receipt/{operation_id}")
def save_receipt(
    operation_id: str = Path(pattern=_OPERATION_ID),
    u=Depends(actor),
    db=Depends(get_db),
):
    _save_access(u)
    scope = {"tenant": u["tenant"], "actor": u["id"], "operation_id": operation_id}
    row = _saved_operation(db, u, operation_id)
    if not row:
        # A late write may still commit. Only retry with this same key.
        return dict(scope, status="missing")
    workflow = resolve(db, u["tenant"], row["workflow_id"])
    return dict(scope, status="recorded", workflow=workflow)


@router.post("/save")
def save(
    flow: Flow,
    u=Depends(actor),
    db=Depends(get_db),
    operation_id: str | None = Header(
        None, alias="Idempotency-Key", pattern=_OPERATION_ID
    ),
):
    _save_access(u)
    compiled = compile_flow(flow)
    tenant = u["tenant"]
    opt_evidence.verify_flow(db, tenant, compiled)
    if operation_id:
        # BEGIN IMMEDIATE serializes this lookup with the workflow and audit inserts.
        request_digest = fingerprint({"workflow": compiled, "parent": flow.parent})
        previous = _saved_operation(db, u, operation_id)
        if previous:
            if previous["request_digest"] != request_digest:
                raise HTTPException(409, "本次保存已记录其他草稿，请核对保存结果。")
            return resolve(db, tenant, previous["workflow_id"])
    revision = 1
    family = uid("flow_")
    if flow.parent:
        parent = resolve(db, tenant, flow.parent)
        family = parent["family"]
        revision = parent["revision"] + 1
        if db.execute(
            "SELECT 1 FROM opt_workflows WHERE tenant=? AND family=? AND revision>=?",
            (tenant, family, revision),
        ).fetchone():
            message = "已有新版本。请载入最新流程或另存。"
            if operation_id:
                # This parent can no longer accept even a late request with this key.
                raise HTTPException(
                    409, {"code": "workflow_superseded", "message": message}
                )
            raise HTTPException(409, message)
    result = {
        **compiled,
        "id": uid("recipe_"),
        "revision": revision,
        "family": family,
        "digest": fingerprint(compiled),
        "created_at": now(),
    }
    db.execute(
        "INSERT INTO opt_workflows VALUES (?,?,?,?,?,?,?)",
        (
            tenant,
            result["id"],
            family,
            revision,
            dump(result),
            u["id"],
            result["created_at"],
        ),
    )
    if operation_id:
        db.execute(
            """INSERT INTO opt_workflow_saves
            (tenant,actor,operation_id,request_digest,workflow_id) VALUES (?,?,?,?,?)""",
            (tenant, u["id"], operation_id, request_digest, result["id"]),
        )
    audit(
        db,
        u,
        "optimization.workflow.save",
        result["id"],
        {"revision": revision, "digest": result["digest"]},
    )
    return result
