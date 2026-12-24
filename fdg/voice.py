"""Immutable project agreements, call-level evidence and contract-period measurements."""

from base64 import b64encode
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import (
    voice_asr,
    voice_assessment_runs,
    voice_assessment_workflows,
    voice_assessments,
    voice_calls,
    voice_cycles,
    voice_evidence,
    voice_flows,
    voice_labels,
    voice_progress,
    voice_qa_demo,
    voice_quality,
    voice_work,
)
from .core import (
    VISIBLE_RESOURCE,
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    now,
    rows,
    uid,
)

router = APIRouter(tags=["语音客服与合同目标"])
U, DB = Depends(actor), Depends(get_db)
for module in (
    voice_calls,
    voice_cycles,
    voice_labels,
    voice_quality,
    voice_asr,
    voice_assessments,
    voice_assessment_runs,
    voice_assessment_workflows,
    voice_flows,
    voice_work,
    voice_progress,
):
    router.include_router(module.router)

BASE = "/api/voice/projects"
VERSION = BASE + "/{project_id}/contracts/{version}"
METRICS = {
    "autonomous_rate": (
        "自主解决率",
        "%",
        "gte",
        "有解决回执且有转接记录的通话中，已解决且未转人工的比例。",
    ),
    "resolution_rate": (
        "业务解决率",
        "%",
        "gte",
        "有业务回执的通话中，已确认解决的比例。",
    ),
    "transfer_rate": ("转人工率", "%", "lte", "有转接记录的通话中，转接至人工的比例。"),
    "response_p95_ms": (
        "首响时延 P95",
        "ms",
        "lte",
        "客户首次发言结束至随后首次坐席起声，重叠按零计。没有回复的通话单列缺证。",
    ),
    "silence_p95_ms": (
        "最长静默 P95",
        "ms",
        "lte",
        "每通电话内双方均未说话的最长区间，包含首尾。",
    ),
    "interruption_rate": (
        "抢话通话占比",
        "%",
        "lte",
        "坐席至少一次在客户发言期间开始说话的通话占比。",
    ),
}
EXPRESSIONS = {
    "autonomous_rate": "CASE WHEN resolved IS NOT NULL AND voice_valid_receipt(receipt) AND transferred IS NOT NULL THEN (resolved=1 AND transferred=0) END",
    "resolution_rate": "CASE WHEN voice_valid_receipt(receipt) THEN resolved END",
    "transfer_rate": "transferred",
    "response_p95_ms": "response_ms",
    "silence_p95_ms": "silence_ms",
    "interruption_rate": "(interruptions>0)",
}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS voice_contracts(
        tenant TEXT NOT NULL,project_id TEXT NOT NULL,version INTEGER NOT NULL,
        name TEXT NOT NULL,contract_no TEXT NOT NULL,created_at TEXT NOT NULL,
        payload TEXT NOT NULL,actor TEXT NOT NULL,operation TEXT NOT NULL,fingerprint TEXT NOT NULL,
        PRIMARY KEY(tenant,project_id,version),UNIQUE(tenant,actor,operation)
    );
    CREATE INDEX IF NOT EXISTS voice_contracts_no ON voice_contracts(tenant,contract_no);
    """)
    for module in (
        voice_calls,
        voice_cycles,
        voice_labels,
        voice_quality,
        voice_assessments,
        voice_assessment_runs,
        voice_assessment_workflows,
        voice_flows,
        voice_work,
    ):
        module.init(db)


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )


class Goal(Strict):
    key: Literal[
        "autonomous_rate",
        "resolution_rate",
        "transfer_rate",
        "response_p95_ms",
        "silence_p95_ms",
        "interruption_rate",
    ]
    threshold: float = Field(ge=0, le=7_200_000)

    @model_validator(mode="after")
    def validate_range(self):
        if METRICS[self.key][1] == "%" and self.threshold > 100:
            raise ValueError("比例不能超过 100%")
        if self.threshold != round(self.threshold, 2):
            raise ValueError("阈值最多两位小数")
        return self


class Agreement(Strict):
    name: str = Field(min_length=1, max_length=100)
    contract_no: str = Field(min_length=1, max_length=100)
    clause: str = Field(min_length=1, max_length=1500)
    start_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    end_date: str = Field(pattern=r"^\d{4}-\d{2}-\d{2}$")
    north_star: Goal
    guards: list[Goal] = Field(default_factory=list, max_length=5)
    min_calls: int = Field(default=1, ge=1, le=1_000_000)
    min_coverage: int = Field(default=100, ge=0, le=100)
    operation: str = Field(pattern=r"^[a-zA-Z0-9_-]{8,120}$")
    previous: int = Field(default=0, ge=0, le=2**31 - 1)
    response_limit_ms: int = Field(default=1500, ge=1, le=7_200_000)
    silence_limit_ms: int = Field(default=3000, ge=1, le=7_200_000)
    interruption_limit: int = Field(default=0, ge=0, le=1000)

    @model_validator(mode="after")
    def check(self):
        if date.fromisoformat(self.end_date) < date.fromisoformat(self.start_date):
            raise ValueError("考核期无效")
        if (
            len({g.key for g in [self.north_star, *self.guards]})
            != len(self.guards) + 1
        ):
            raise ValueError("北极星和护栏不得重复")
        return self


def _authorize(u):
    if u.get("role") != "fde" or u.get("is_agent"):
        raise HTTPException(403, "仅项目 FDE 可处理语音客服数据。")


def get_contract(db, tenant, project_id, contract_version):
    voice_evidence.register(db)
    if not 1 <= contract_version < 2**31:
        raise HTTPException(404, "找不到合同版本。")
    found = db.execute(
        "SELECT payload FROM voice_contracts WHERE tenant=? AND project_id=? AND version=?",
        (tenant, project_id, contract_version),
    ).fetchone()
    if not found:
        raise HTTPException(404, "找不到合同版本。")
    return load(found[0])


def _metric_allowed(u, key):
    return u["mode"] != "io" or key not in {"autonomous_rate", "resolution_rate"}


def _publish(
    db, u, body, project_id=None, *, demo_kind: Literal["service", "qa"] | None = None
):
    demo = bool(demo_kind)
    _authorize(u)
    if not all(_metric_allowed(u, g.key) for g in [body.north_star, *body.guards]):
        raise HTTPException(403, "仅会话接入不能将业务解决率或自主解决率设为合同指标。")
    t = u["tenant"]
    parameters = body.model_dump(exclude={"operation", "previous"})
    mark = digest(dump([parameters, project_id, body.previous, demo]))
    existing = db.execute(
        "SELECT fingerprint,payload FROM voice_contracts WHERE tenant=? AND actor=? AND operation=?",
        (t, u["id"], body.operation),
    ).fetchone()
    if existing:
        if mark != existing["fingerprint"]:
            raise HTTPException(409, "操作号已被不同合同内容使用。")
        return load(existing["payload"])
    if project_id:
        prev = get_contract(db, t, project_id, body.previous)
        demo = prev["demo"]
        demo_kind = prev.get("demo_kind")
        latest = db.execute(
            "SELECT max(version) FROM voice_contracts WHERE tenant=? AND project_id=?",
            (t, project_id),
        ).fetchone()[0]
        if latest != body.previous:
            raise HTTPException(409, "合同已更新，请从最新版本继续。")
    elif body.previous:
        raise HTTPException(422, "新项目没有前序版本。")
    else:
        project_id = uid("vp_")
    if db.execute(
        "SELECT 1 FROM voice_contracts WHERE tenant=? AND contract_no=? AND project_id<>?",
        (t, body.contract_no, project_id),
    ).fetchone():
        raise HTTPException(409, "该合同编号已关联其他项目，请从原项目新增版本。")
    doc = {
        **parameters,
        "project_id": project_id,
        "version": body.previous + 1,
        "demo": demo,
        "created_at": now(),
        "actor": u["id"],
    }
    if demo_kind:
        doc["demo_kind"] = demo_kind
        # Pin the demo vocabulary alongside the immutable agreement. No synthetic
        # rule publication is added to the user's tuning history.
        doc["initial_rules"] = voice_quality.SERVICE_RULES
    db.execute(
        "INSERT INTO voice_contracts VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            t,
            project_id,
            doc["version"],
            doc["name"],
            doc["contract_no"],
            doc["created_at"],
            dump(doc),
            u["id"],
            body.operation,
            mark,
        ),
    )
    audit(
        db,
        u,
        "voice.contract.publish",
        project_id,
        {"version": doc["version"], "metric": doc["north_star"]["key"], "demo": demo},
    )
    return doc


def _metric(goal, contract, total, known, numerator, quantile=None):
    key = goal["key"]
    label, unit, op, definition = METRICS[key]
    target = Decimal(str(goal["threshold"]))
    pct = unit == "%"
    value = (
        (Decimal(numerator) * 100 / known if pct else Decimal(quantile))
        if known
        else None
    )
    gap = None if value is None else (target - value if op == "gte" else value - target)
    sufficient = (
        known >= contract["min_calls"]
        and known * 100 >= total * contract["min_coverage"]
    )
    status = (
        "unknown"
        if not sufficient or value is None
        else ("pass" if gap <= 0 else "fail")
    )
    return {
        **goal,
        "label": label,
        "unit": unit,
        "op": op,
        "definition": definition,
        "total": total,
        "known": known,
        "numerator": numerator if pct else None,
        "value": None if value is None else float(value),
        "gap": None if gap is None else float(max(gap, Decimal(0))),
        "status": status,
    }


_CALL_SOURCE = (
    "voice_calls c LEFT JOIN voice_index i ON c.tenant=i.tenant AND c.id=i.call_id"
)
_CALL_SCOPE = f"c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version AND {VISIBLE_RESOURCE}"
_QUALITY_FILTERS = {
    "risk": "i.risks>0",
    **{
        name: f"(i.timing_flags & {bit})!=0"
        for name, bit in voice_quality.ISSUE_BITS.items()
    },
    "unlabeled": "coalesce(i.revision,0)=0",
}
_QUALITY_COUNTS = ", ".join(
    f"count(CASE WHEN {condition} THEN 1 END) AS {name}"
    for name, condition in _QUALITY_FILTERS.items()
)


def measure(db, tenant, contract, after_rowid=0, through_rowid=None):
    """Observation cycles only use immutable call metrics."""
    return _measure(
        db, tenant, contract, after_rowid, through_rowid, include_quality=False
    )[0]


def _measure(
    db,
    tenant,
    contract,
    after_rowid=0,
    through_rowid=None,
    *,
    include_quality,
    viewer=None,
):
    """One aggregate query plus at most two exact nearest-rank order statistics."""
    params = {
        "tenant": tenant,
        "project": contract["project_id"],
        "version": contract["version"],
        "after": after_rowid,
        "through": through_rowid if through_rowid is not None else 2**63 - 1,
    }
    voice_evidence.register(db)
    where = _CALL_SCOPE + " AND c.rowid>:after AND c.rowid<=:through"
    if not include_quality:
        where += " AND " + voice_evidence.independent("c")
    goals = [contract["north_star"], *contract["guards"]]
    fields = ["count(*) AS n"]
    # The overview shares its visibility scan with the contract aggregate.
    # voice_index has exactly one current row per indexed call.
    source = "voice_calls c"
    if include_quality:
        source = _CALL_SOURCE
        fields.append(_QUALITY_COUNTS)
    for g in goals:
        key = g["key"]
        expr = (
            EXPRESSIONS[key]
            if viewer is None or _metric_allowed(viewer, key)
            else "NULL"
        )
        fields.extend(
            [f"count({expr}) AS n_{key}", f"coalesce(sum({expr}),0) AS s_{key}"]
        )
    row = db.execute(
        f"SELECT {','.join(fields)} FROM {source} WHERE {where}", params
    ).fetchone()
    results = []
    for g in goals:
        key = g["key"]
        known = row[f"n_{key}"]
        q = None
        if known and METRICS[key][1] == "ms":
            expr = EXPRESSIONS[key]
            q = db.execute(
                f"SELECT {expr} FROM voice_calls c WHERE {where} AND {expr} IS NOT NULL ORDER BY {expr} LIMIT 1 OFFSET :idx",
                {**params, "idx": (95 * known - 1) // 100},
            ).fetchone()[0]
        results.append(_metric(g, contract, row["n"], known, row[f"s_{key}"], q))
    states = {m["status"] for m in results}
    report = {
        "total": row["n"],
        "north_star": results[0],
        "guards": results[1:],
        "verdict": "fail"
        if "fail" in states
        else "unknown"
        if "unknown" in states
        else "pass",
    }
    counts = None
    if include_quality:
        counts = {"all": row["n"], **{key: row[key] for key in _QUALITY_FILTERS}}
    return report, counts


@router.post(BASE)
def create(body: Agreement, u=U, db=DB):
    return _publish(db, u, body)


@router.post(BASE + "/{project_id}/contracts")
def revise(project_id: str, body: Agreement, u=U, db=DB):
    return _publish(db, u, body, project_id)


@router.get(BASE)
def projects(u=U, db=DB):
    _authorize(u)
    items = rows(
        db,
        """SELECT project_id,name,contract_no,version,json_extract(payload,'$.demo') AS demo,
               json_extract(payload,'$.demo_kind') AS demo_kind
        FROM voice_contracts c WHERE tenant=? AND NOT EXISTS (
        SELECT 1 FROM voice_contracts newer WHERE newer.tenant=c.tenant AND newer.project_id=c.project_id AND newer.version>c.version)
        ORDER BY created_at DESC""",
        (u["tenant"],),
    )
    return {
        "items": items,
        "metrics": [
            dict(key=k, label=v[0], unit=v[1], op=v[2], definition=v[3])
            for k, v in METRICS.items()
            if _metric_allowed(u, k)
        ],
    }


@router.get(VERSION)
def overview(project_id: str, version: int, u=U, db=DB):
    _authorize(u)
    t = u["tenant"]
    contract = get_contract(db, t, project_id, version)
    versions = rows(
        db,
        "SELECT version,contract_no,start_date,end_date FROM (SELECT version,contract_no,json_extract(payload,'$.start_date') start_date,json_extract(payload,'$.end_date') end_date FROM voice_contracts WHERE tenant=? AND project_id=?) ORDER BY version DESC",
        (t, project_id),
    )
    report, quality_counts = _measure(db, t, contract, include_quality=True, viewer=u)
    return {
        "contract": contract,
        "versions": versions,
        "report": report,
        "quality_counts": quality_counts,
        "measured_at": now(),
    }


def _signal(c, metric, viewer=None):
    targets = {g["key"]: g for g in [c["north_star"], *c["guards"]]}
    key = metric or c["north_star"]["key"]
    if key not in targets:
        raise HTTPException(422, "请选择本版合同约定的指标。")
    # Apply visibility before counting, ordering or filtering, so a
    # drill-down cannot disagree with the aggregate for the same caller.
    if viewer is not None and not _metric_allowed(viewer, key):
        return key, "NULL", "NULL", targets[key]["threshold"]
    expression = EXPRESSIONS[key]
    hit = (
        f"{expression} < 1"
        if METRICS[key][2] == "gte"
        else f"{expression} > 0"
        if METRICS[key][1] == "%"
        else f"{expression} > :threshold"
    )
    return key, expression, hit, targets[key]["threshold"]


@router.get(VERSION + "/intent-breakdown")
def intent_breakdown(project_id: str, version: int, metric: str = "", u=U, db=DB):
    """Each indexed intent is unique per call, even when repeated over many turns."""
    _authorize(u)
    contract = get_contract(db, u["tenant"], project_id, version)
    key, expression, hit, threshold = _signal(contract, metric, u)
    items = rows(
        db,
        f"""
        SELECT j.value AS intent, count(*) AS total, coalesce(sum({hit}),0) AS miss,
               sum(({expression}) IS NULL) AS unknown, coalesce(sum(i.risks>0),0) AS risk
        FROM voice_calls c LEFT JOIN voice_index i ON c.tenant=i.tenant AND c.id=i.call_id
        LEFT JOIN json_each(i.intents) j
        WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version
          AND {VISIBLE_RESOURCE}
        GROUP BY j.value ORDER BY miss DESC, unknown DESC, total DESC, j.value
        """,
        dict(
            tenant=u["tenant"], project=project_id, version=version, threshold=threshold
        ),
    )
    return {"metric": key, "items": items}


@router.get(VERSION + "/calls")
def calls(
    project_id: str,
    version: int,
    metric: str = "",
    scope: Literal[
        "all",
        "miss",
        "unknown",
        "risk",
        "unlabeled",
        "late",
        "silence",
        "overlap",
        "unanswered",
    ] = "all",
    intent: str = Query("", max_length=80),
    unmatched: bool = False,
    tag: str = Query("", max_length=40),
    q: str = Query("", max_length=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    limit: int = Query(25, ge=1, le=100),
    u=U,
    db=DB,
):
    _authorize(u)
    t = u["tenant"]
    c = get_contract(db, t, project_id, version)
    _, expression, hit, threshold = _signal(c, metric, u)
    params = {
        "tenant": t,
        "project": project_id,
        "version": version,
        "threshold": threshold,
        "intent": intent,
        "q": q.strip(),
        "tag": tag,
        "limit": limit,
        "offset": offset,
    }
    where = _CALL_SCOPE
    if unmatched:
        where += " AND coalesce(json_array_length(i.intents),0)=0"
    if intent:
        where += " AND EXISTS (SELECT 1 FROM json_each(i.intents) WHERE value=:intent)"
    if tag:
        where += " AND EXISTS (SELECT 1 FROM json_each(i.tags) WHERE value=:tag)"
    if q.strip():
        where += " AND (instr(lower(c.title),lower(:q)) OR instr(lower(c.external_id),lower(:q)))"
    if scope == "miss":
        where += f" AND ({hit})"
    elif scope == "unknown":
        where += f" AND ({expression}) IS NULL"
    elif scope != "all":
        where += " AND " + _QUALITY_FILTERS[scope]
    total = db.execute(
        f"SELECT count(*) FROM {_CALL_SOURCE} WHERE {where}", params
    ).fetchone()[0]
    resolution = (
        EXPRESSIONS["resolution_rate"]
        if _metric_allowed(u, "resolution_rate")
        else "NULL"
    )
    result = rows(
        db,
        f"""SELECT c.id,c.title,c.external_id,c.sample_id,c.duration_ms,c.started_at,c.audio_available,c.response_ms,c.silence_ms,c.interruptions,{resolution} AS resolved,c.transferred,
        i.revision,i.intents,i.tags,i.risks,i.timing_flags,CASE WHEN ({expression}) IS NULL THEN 'unknown' WHEN {hit} THEN 'miss' ELSE 'ok' END signal
        FROM {_CALL_SOURCE} WHERE {where} ORDER BY c.started_at DESC,c.id LIMIT :limit OFFSET :offset""",
        params,
    )
    for item in result:
        flags = item.pop("timing_flags") or 0
        item["issues"] = [
            name for name, bit in voice_quality.ISSUE_BITS.items() if flags & bit
        ]
        for field in ("intents", "tags"):
            item[field] = load(item[field], [])
    return {"items": result, "total": total}


def _find_demo(db, u, kind):
    _authorize(u)
    row = db.execute(
        """SELECT payload FROM voice_contracts
           WHERE tenant=? AND json_extract(payload,'$.demo_kind')=?
             AND json_extract(payload,'$.demo')=1
           ORDER BY version DESC LIMIT 1""",
        (u["tenant"], kind),
    ).fetchone()
    return load(row[0]) if row else None


@router.post(BASE + "/demo/qa")
def quality_example(u=U, db=DB):
    return _find_demo(db, u, "qa") or voice_qa_demo.create_qa_demo(db, u)


@router.post(BASE + "/demo")
def example(u=U, db=DB):
    existing = _find_demo(db, u, "service")
    if existing:
        return existing
    full = u["mode"] == "full"
    contract = _publish(
        db,
        u,
        Agreement(
            name="智能客服 · 综合服务热线",
            contract_no="DEMO-CS-2026",
            clause="模拟合同第 4.2 条 · 客服服务质量。按合同期汇总，自主解决率不低于 80%，转人工不高于 20%，首响 P95 不超过 1,500 毫秒。静默与抢话分别设限。"
            if full
            else "模拟合同第 4.2 条 · 首响 P95 不超过 1,500 毫秒，转人工率不高于 20%。",
            start_date="2026-01-01",
            end_date="2026-12-31",
            operation=uid("demo_"),
            min_calls=3,
            min_coverage=80,
            north_star=Goal(key="autonomous_rate", threshold=80)
            if full
            else Goal(key="response_p95_ms", threshold=1500),
            guards=[
                Goal(key="transfer_rate", threshold=20),
                Goal(key="silence_p95_ms", threshold=3000),
                Goal(key="interruption_rate", threshold=10),
            ]
            + ([Goal(key="response_p95_ms", threshold=1500)] if full else []),
        ),
        demo_kind="service",
    )
    examples = [
        (
            "服务申请进度查询",
            "帮我查一下服务申请的进度。",
            "申请已通过，今天下午会有专人回访。",
            True,
            False,
            680,
        ),
        (
            "回访预约改期",
            "预约的回访想改期。",
            "可以，您想调整到哪天？",
            True,
            False,
            900,
        ),
        (
            "会员费用咨询",
            "会员服务是怎么收费的？",
            "基础服务免费，升级前会提示费用。",
            True,
            False,
            810,
        ),
        (
            "退款未到账",
            "申请的退款一直没到账。",
            "我来核实退款记录，请稍等。",
            None,
            False,
            3400,
        ),
        (
            "服务投诉转接",
            "我要投诉，一直没收到回访。",
            "我帮您转接人工客服，请稍等。",
            False,
            True,
            -320,
        ),
        (
            "故障工单进度查询",
            "我报修的故障还没解决，能帮我查一下吗？",
            "工单还在处理中，我帮您转接人工客服，继续跟进。",
            False,
            True,
            2400,
        ),
    ]

    def part(who, start, end, text):
        return dict(speaker=who, start_ms=start, end_ms=end, text=text)

    for n, (title, request, reply, resolved, transfer, delay) in enumerate(examples, 1):
        segments = [
            part("customer", 200, 3111, request),
            part("agent", 3111 + delay, 6664 + delay, reply),
        ]
        if n == 2:
            segments.extend(
                [
                    part("customer", 8300, 9880, "改到周日下午。"),
                    part("agent", 10500, 12620, "已为您改到周日下午。"),
                ]
            )
        payload = dict(
            project_id=contract["project_id"],
            contract_version=1,
            external_id=f"DEMO-{n:02}",
            title=title,
            started_at=f"2026-12-{10 + n}T09:30:00+08:00",
            duration_ms=segments[-1]["end_ms"] + 300,
            segments=segments,
            resolved=resolved if full else None,
            transferred=transfer,
            receipt=f"模拟回执-CS-{n:02}" if full and resolved is not None else "",
        )
        filename = "voice-demo.wav" if n == 6 else f"service-{n:02}.wav"
        try:
            audio = (Path(__file__).parent / "assets" / filename).read_bytes()
        except OSError:
            raise HTTPException(
                503, "客服演示录音缺失或不可读，请检查安装包。"
            ) from None
        payload.update(
            audio_wav=b64encode(audio).decode("ascii"), audio_authorized=True
        )
        voice_calls.ingest(db, u, payload)
    voice_qa_demo.seed_tts_assessments(db, u, contract)
    voice_qa_demo.seed_service_assessments(db, u, contract, full=full)
    return contract
