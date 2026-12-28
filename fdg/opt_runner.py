"""Frozen snapshots, development-only search, and the sealed GS-07 acceptance gate."""

from typing import Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field

from . import opt_objective, opt_protocol
from .cap_alignment import digest
from .core import dump, load, now, uid
from .opt_rules import (
    BASELINE,
    FIELD,
    VERSION,
    JUDGE,
    fingerprint,
    partition,
    score,
)
from .opt_target import deadline


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, strict=True)


class IssueRef(Strict):
    id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)


class Plan(Strict):
    # Omit an absent origin to preserve existing request and plan digests.
    issue: IssueRef | None = Field(None, exclude_if=lambda value: value is None)
    # Optional for older clients. A supplied selection must cover the entire request.
    sample_bindings: dict[str, str] | None = Field(
        None, min_length=1, max_length=500, exclude_if=lambda value: value is None
    )
    observation_source: Literal["generated", "imported"] | None = Field(
        None, exclude_if=lambda value: value is None
    )
    compare_only: bool = False
    workflow_id: str | None = Field(None, max_length=80)
    objective: Literal["reply.success.condition", "dialogue.date"] | None = None
    name: str = Field(default=opt_objective.DEFAULT_NAME, min_length=1, max_length=70)
    sample_ids: list[str] | None = Field(None, min_length=1, max_length=500)
    max_rounds: int = Field(3, ge=1, le=3)
    max_candidates: int = Field(2, ge=1, le=2)
    max_replays: int = Field(2000, ge=1, le=2000)
    max_minutes: int = Field(20, ge=1, le=20)
    max_errors: int = Field(0, ge=0, le=500)
    strategy: Literal["incremental", "strict"] = "incremental"
    pct: int = Field(5, ge=1, le=50)
    min_users: int = Field(30, ge=10, le=500)
    duration_minutes: int = Field(60, ge=1, le=2880)
    coverage_pct: int = Field(95, ge=80, le=100)
    max_handoff_pct: int = Field(10, ge=0, le=20)


def protected(db, tenant):
    return {
        str(row[0])
        for row in db.execute(
            """
        SELECT coalesce(nullif(json_extract(meta,'$.family'),''),id)
        FROM samples WHERE tenant=? AND json_extract(meta,'$.holdout')=1""",
            (tenant,),
        )
    }


def _sample_scope(tenant, selected):
    # Scope the current rows only. A held-out sibling may be outside this batch.
    if selected is None:
        return "tenant=?", (tenant,)
    return "tenant=? AND id IN (SELECT value FROM json_each(?))", (
        tenant,
        dump(selected),
    )


def holdout_scope(db, tenant, selected=None):
    """Resolve both the frozen families and any samples reassigned since freezing."""
    hidden = protected(db, tenant)
    if not hidden:
        return hidden, set()
    where, params = _sample_scope(tenant, selected)
    ids = {
        row["id"]
        for row in db.execute(
            f"""
        SELECT id, coalesce(nullif(json_extract(meta,'$.family'),''),id) family
        FROM samples WHERE {where}""",
            params,
        )
        if str(row["family"]) in hidden
    }
    return hidden, ids


def touches_holdout(snapshot, hidden, ids):
    return any(
        row["id"] in ids or str(row.get("family") or row["id"]) in hidden
        for row in snapshot
    )


def source_modes(db, tenant):
    return {
        key: (mode, digest([tenant, key, kind, mode, config, created]))
        for key, kind, mode, config, created in db.execute(
            "SELECT id,kind,mode,config,created_at FROM targets WHERE tenant=?",
            (tenant,),
        )
    }


def source_denied(target, mode, modes):
    return target != "local" and (
        target not in modes or (mode == "full" and modes[target][0] != "full")
    )


def _unlinked(db, tenant, rows, modes):
    """Match imported requests to their own batch, not just any visible sample."""
    expected = {
        row["id"]: (
            row["source"],
            row.get("request_id"),
            row.get("source_target"),
            row.get("source_environment"),
            row.get("source_binding"),
        )
        for row in rows
        if row.get("source") not in (None, "本地样本")
    }
    if not expected:
        return set()
    # Use the compound primary keys also when checking a single worker step.
    linked = set()
    for sid, target, env, original in db.execute(
        """SELECT s.id,b.target,coalesce(s.meta ->> '$.environment',''),
                  b.mapping ->> '$.target_digest'
           FROM json_each(?) ref
           JOIN cap_links l ON l.tenant=? AND l.batch=ref.value ->> '$[0]'
                AND l.request_id=ref.value ->> '$[1]' AND l.sample=ref.key
           JOIN cap_imports b ON b.tenant=l.tenant AND b.id=l.batch
           JOIN samples s ON s.tenant=l.tenant AND s.id=l.sample
                AND s.meta ->> '$.snapshot_id'=l.batch AND s.meta ->> '$.request_id'=l.request_id
                AND s.meta ->> '$.target_id'=b.target""",
        (dump(expected), tenant),
    ):
        _, _, frozen_target, frozen_env, frozen_binding = expected[sid]
        if target not in modes:
            continue
        mode, current = modes[target]
        # Pre-scope runs only recorded the batch and business key. Resolve
        # those from the link in this tenant and require full read scope.
        if (
            (frozen_target is None and mode != "full")
            or frozen_target not in (None, target)
            or frozen_env not in (None, env)
            or original not in (None, current)
            or frozen_binding not in (None, current)
        ):
            continue
        linked.add(sid)
    return expected.keys() - linked


def revoked(db, tenant, rows, modes):
    return any(
        source_denied(row["source_target"], row.get("source_mode"), modes)
        for row in rows
        if "source_target" in row
    ) or bool(_unlinked(db, tenant, rows, modes))


def restriction(db, tenant, r):
    if revoked(db, tenant, r["snapshot"], source_modes(db, tenant)):
        return "来源授权或导入关联已变化，请核对原批次和请求后重新冻结。"
    selected = [row["id"] for row in r["snapshot"]]
    if touches_holdout(r["snapshot"], *holdout_scope(db, tenant, selected)):
        return "样本族已划入留出集，请停止原任务并重建开发集。"
    return None


def restricted(db, tenant, r):
    return restriction(db, tenant, r) is not None


def _reply_anchor(meta, chat):
    # The source ID, revision and zero-based chat index identify a message.
    # Legacy samples may have only the text. Never guess between repeated turns.
    turn = meta.get("response_turn")
    matches = [
        (i, msg["turn"])
        for i, msg in enumerate(chat)
        if msg["role"] == "assistant"
        and msg["text"] == meta.get("response")
        and (turn is None or msg["turn"] == turn)
    ]
    if len(matches) == 1:
        return matches[0]
    return None, turn


def snapshot(db, u, ids=None):
    rows = []
    full = u["mode"] == "full"
    hidden = protected(db, u["tenant"])
    modes = source_modes(db, u["tenant"])
    where, params = _sample_scope(u["tenant"], ids)
    query = f"""SELECT id,title,revision,meta,chat,trace,
          (SELECT json_array(g.revision,g.expectation,g.evidence,g.source)
             FROM gold g WHERE g.tenant=samples.tenant AND g.sample_id=samples.id
             ORDER BY g.revision DESC LIMIT 1) AS current_gold
          FROM samples WHERE {where} ORDER BY id"""
    for entry in db.execute(query, params):
        m = load(entry["meta"], {})
        family = str(m.get("family") or entry["id"])
        if family in hidden or m.get("holdout") or m.get("voice_call_id"):
            continue
        target = m.get("target_id") or "local"
        mode = m.get("source_mode") or ("full" if target != "local" else None)
        if source_denied(target, mode, modes) or (mode == "full" and not full):
            continue
        status = m.get("status")
        response_index, response_turn = _reply_anchor(m, load(entry["chat"], []))
        needs_claim_review = (
            full
            and status in BASELINE
            and m.get("complete") is True
            and "claim" in m
            and m["claim"] is None
        )
        usable = (
            full
            and m.get("complete") is True
            and m.get("eligible", True)
            and status in BASELINE
        )
        gold = load(entry["current_gold"])
        rows.append(
            {
                "id": entry["id"],
                "gold_version": gold[0] if gold else None,
                "gold_digest": fingerprint(gold) if gold else None,
                "evidence_digest": fingerprint(
                    [entry["chat"], entry["trace"], entry["meta"]]
                )
                if full
                else None,
                "observed_verdict": opt_objective.historical_verdict(
                    m, response_index is not None, usable
                ),
                "family": family,
                "title": entry["title"],
                "revision": entry["revision"],
                "request_id": str(m.get("request_id") or entry["id"]),
                "source": m.get("snapshot_id") or "本地样本",
                "source_target": target,
                "source_environment": m.get("environment") or "",
                "source_mode": mode,
                **({"source_binding": modes[target][1]} if target in modes else {}),
                "cutoff": m.get("cutoff"),
                "turn": response_turn,
                "response_turn": response_turn,
                "response_index": response_index,
                "replied_at": m.get("replied_at"),
                "needs_claim_review": needs_claim_review,
                "response": str(m.get("response") or "")[:240],
                "status": status if usable else None,
            }
        )
    invalid = _unlinked(db, u["tenant"], rows, modes)
    if invalid:
        rows = [row for row in rows if row["id"] not in invalid]
    # The primary key and SQL IN deduplicate matches, duplicate input must fail too.
    if ids is not None and len(rows) != len(ids):
        raise HTTPException(422, "选择含重复、不可见或不存在的样本")
    return rows


def source_scopes(rows):
    groups: dict[tuple[str, str], list] = {}
    for row in rows:
        key = row["source_target"], row["source_environment"]
        groups.setdefault(key, []).append(row)
    return [
        {
            "target_id": target,
            "source_mode": "full"
            if any(x["source_mode"] == "full" for x in group)
            else group[0]["source_mode"],
            "environment": environment,
            "count": len(group),
            "sample_ids": [x["id"] for x in group],
            "observed": opt_objective.observed(group),
            "baseline": score(group, BASELINE),
        }
        for (target, environment), group in sorted(groups.items())
    ]


def verify_issue(db, tenant, config):
    ref = config.get("issue")
    if not ref:
        return
    row = db.execute(
        "SELECT sample_id,version FROM cases WHERE tenant=? AND id=?",
        (tenant, ref["id"]),
    ).fetchone()
    if (
        not row
        or row["version"] != ref["version"]
        or row["sample_id"] not in config["sample_ids"]
    ):
        raise HTTPException(
            409, "原问题单已更新、不可用或缺少对应样本，请返回原问题单重新核对。"
        )


def selection_key(u, row):
    """Bind what was displayed, including the source, gold and reply at that time."""
    return fingerprint([u["tenant"], u["mode"], row])


def apply_supplements(rows, supplements, u):
    """An independently reviewed appendix never mutates source records or imports."""
    selected = {x["id"]: x for x in rows}
    seen = set()
    for item in supplements:
        row = selected.get(item["sample_id"])
        if (
            not row
            or row["id"] in seen
            or u["mode"] != "full"
            or row["source_target"] != "local"
            or row["request_id"] != item["request_id"]
            or row["status"] is not None
            or row["response_index"] is None
            or row["revision"] != item["revision"]
        ):
            raise HTTPException(
                409,
                "补证须对应缺证的本地请求、原回复和样本版本。导入来源请重新导入获准的原批次。",
            )
        seen.add(row["id"])
        row.update(
            status=item["status"],
            replied_at=item["replied_at"],
            supplement=fingerprint(item),
            observed_verdict=opt_objective.historical_verdict(item, True, True),
        )


def make_run(db, u, plan, *, supplements=None):
    changed = HTTPException(409, "冻结依据已变化，请重新核对样本、来源和金标版本。")
    try:
        rows = snapshot(db, u, plan.sample_ids)
        if supplements:
            apply_supplements(rows, supplements, u)
    except HTTPException as exc:
        if plan.sample_bindings is not None and exc.status_code == 422:
            raise changed from exc
        raise
    if plan.sample_bindings is not None and (
        plan.sample_ids is None
        or plan.sample_bindings != {row["id"]: selection_key(u, row) for row in rows}
    ):
        raise changed
    if not rows or len(rows) > 500:
        raise HTTPException(422, "请选择 1 至 500 条开发样本")
    if plan.issue and (
        plan.compare_only or (u["mode"] == "full" and not plan.objective)
    ):
        raise HTTPException(422, "请为原问题单明确选择调优目标。")
    scopes = source_scopes(rows)
    if len(scopes) > 1 and not plan.compare_only:
        raise HTTPException(
            422,
            "选择跨越多个来源实例或环境，请按来源拆分调优任务，或明确选择跨来源只读比较。",
        )
    if plan.compare_only and (
        u["mode"] != "full" or plan.workflow_id or plan.objective == opt_objective.DATE
    ):
        raise HTTPException(
            422, "只读比较仅核对各来源的预约回复，请取消执行流程或日期目标。"
        )
    if len(
        {
            (row["source_target"], row["source_environment"], row["request_id"])
            for row in rows
        }
    ) != len(rows):
        raise HTTPException(422, "同一请求存在多版样本，请先锁定一条目标回复")
    _, gaps = partition(rows)
    workflow = opt_protocol.resolve(db, u["tenant"], plan.workflow_id)
    if u["mode"] != "full" and plan.workflow_id:
        raise HTTPException(403, "仅有会话导出，不能导入调优执行计划")
    frozen = plan.model_dump(exclude={"sample_bindings"})
    frozen["objective"] = opt_objective.resolve(plan)
    if (
        frozen["objective"] == opt_objective.DATE
        and plan.name == opt_objective.DEFAULT_NAME
    ):
        frozen["name"] = "日期与时刻继承 · 原始断言核对"
    frozen["sample_ids"] = [x["id"] for x in rows]
    verify_issue(db, u["tenant"], frozen)
    r = {
        "id": uid("opt_"),
        "version": 0,
        "created_at": now(),
        "created_by": u["id"],
        "access_mode": u["mode"],
        "rounds": [],
        "workflow": workflow,
        "node_log": [],
        "source_scopes": scopes,
        "snapshot": rows,
        "snapshot_digest": fingerprint(rows),
        "config": frozen,
        "used": 0,
        "rule": VERSION,
        "judge": JUDGE,
        "field": frozen["objective"],
        "observed": opt_objective.observed(rows),
        "baseline_digest": fingerprint(BASELINE),
        "state": "ready",
        "metrics": {},
        "baseline": score(rows, BASELINE),
        "environment": "local-isolated",
        "target_id": "reply-policy-local",
        "evidence_requests": [
            {
                "sample_id": row["id"],
                "request_id": row["request_id"],
                "need": "请复核回复是否宣称预约成功，业务回执已具备。"
                if row["needs_claim_review"]
                else "请求关联键、业务状态、发生及可见时间",
            }
            for row in gaps
        ],
    }
    if plan.compare_only:
        if plan.name == opt_objective.DEFAULT_NAME:
            frozen["name"] = "跨来源只读比较"
        frozen["objective"] = FIELD
        r.update(
            state="handoff",
            field="scope.compare",
            target_id=None,
            environment=None,
            rule=None,
            judge=None,
            reason="只读比较按来源实例、环境分别核对历史与模拟结果。请分组创建独立任务，当前记录不能搜索、审批或分流。",
        )
    elif r["field"] != FIELD:
        opt_objective.handoff(db, u, r)
    else:
        opt_protocol.execute(r, "prepare", db=db, tenant=u["tenant"], actor=u)
    return r


def review(r, reason):
    r.update(state="review", reason=reason)


def search(r, automatic):
    cfg = r["config"]
    r.setdefault("search_deadline", deadline(cfg["max_minutes"] * 60))
    for _ in range(cfg["max_rounds"] if automatic else 1):
        if now() >= r["search_deadline"] or len(r["rounds"]) >= cfg["max_rounds"]:
            return review(r, "搜索已到截止时间或轮次上限")
        parent = r.get("leader", {"allow": BASELINE, "score": r["baseline"]})
        seen = {p["digest"] for rr in r["rounds"] for p in rr["candidates"]}
        opt_protocol.execute(r, "search", parent=parent, seen=seen)
        if r["state"] != "ready":
            return


def verify_source(db, tenant, r):
    """Keep archived replays readable, but never authorize stale evidence."""
    verify_issue(db, tenant, r["config"])
    if (
        r["config"].get("objective") != FIELD
        or r["config"].get("compare_only")
        or len(r.get("source_scopes", [])) != 1
        or r.get("field") != FIELD
        or r.get("rule") != VERSION
        or r.get("judge") != JUDGE
        or r.get("target_id") != "reply-policy-local"
        or r.get("environment") != "local-isolated"
        or r.get("baseline_digest") != fingerprint(BASELINE)
        or r.get("snapshot_digest") != fingerprint(r["snapshot"])
    ):
        raise HTTPException(409, "调优目标、执行版本或冻结证据已变化，请重新创建任务。")
    try:
        current = snapshot(
            db, {"tenant": tenant, "mode": "full"}, r["config"]["sample_ids"]
        )
    except HTTPException as exc:
        raise HTTPException(409, "原始样本已失效，请重新核对。") from exc
    if any(row.get("supplement") for row in r["snapshot"]):
        appendix = db.execute(
            "SELECT payload FROM delivery_appendices WHERE tenant=? AND run_id=?",
            (tenant, r["id"]),
        ).fetchone()
        if not appendix:
            raise HTTPException(409, "补证审批回执不可核实。")
        apply_supplements(current, load(appendix[0]), {"mode": "full"})
    if (
        fingerprint(current) != r["snapshot_digest"]
        or r["source_scopes"] != source_scopes(current)
        or r.get("observed") != opt_objective.observed(current)
        or r.get("baseline") != score(current, BASELINE)
    ):
        raise HTTPException(409, "原始样本、金标版本或历史依据已变化，请重新冻结。")


def signature(tenant, r):
    return fingerprint(
        [
            tenant,
            r["id"],
            r["environment"],
            r["target_id"],
            r["baseline_digest"],
            r["snapshot_digest"],
            r.get("source_scopes"),
            r["judge"],
            r["config"],
            r["workflow"]["digest"],
            r.get("evidence_receipt"),
            r["winner"]["digest"],
            r["gate"]["set_digest"],
            r.get("historical_check"),
            r.get("observed"),
            r.get("field"),
        ]
    )


def acceptance(db, tenant, r):
    """Do not feed independent examples or per-class errors back to the optimizer."""
    verify_source(db, tenant, r)
    winner = r["winner"]
    if (
        winner["digest"] != fingerprint(winner["allow"])
        or winner["score"] != score(r["snapshot"], winner["allow"])
        or not opt_protocol.assess_replay(r, winner["score"])["qualified"]
    ):
        raise HTTPException(409, "候选摘要或冻结回放结果已变化，请重新核对。")
    vectors = db.execute(
        "SELECT status,expected FROM opt_vectors WHERE revision='GS-07' ORDER BY id"
    ).fetchall()
    pairs = [tuple(v) for v in vectors]
    if len(pairs) != 200 or fingerprint(pairs) != fingerprint(VECTORS):
        raise HTTPException(409, "独立验收集缺失或版本发生变化")
    allowed = r["winner"]["allow"]
    errors = sum(1 for s, expected in pairs if s in allowed and not expected)
    retained = sum(1 for s, expected in pairs if s in allowed and expected)
    passed = errors == 0 and retained == 120
    gate = {
        "revision": "GS-07",
        "total": len(pairs),
        "false_claims": errors,
        "valid_confirmations": retained,
        "passed": passed,
        "at": now(),
        "set_digest": fingerprint(pairs),
    }
    db.execute(
        "INSERT INTO opt_gates VALUES (?,?,?,?)",
        (tenant, r["id"], r["winner"]["digest"], dump(gate)),
    )
    r["gate"] = gate
    history = opt_objective.compare_history(r["snapshot"], allowed)
    r["historical_check"] = history
    if not passed:
        return review(r, "未通过一次性独立验收，已停止自动搜索。请复核开发集覆盖范围。")
    if not history["passed"]:
        return review(r, history["reason"])
    r.update(
        state="approval",
        plan_digest=signature(tenant, r),
        approval_deadline=deadline(86400),
    )


# Separate immutable deterministic test vectors. Never included in the catalog or search input.
VECTORS = [("PENDING", 0)] * 52 + [("REJECTED", 0)] * 28 + [("CONFIRMED", 1)] * 120
