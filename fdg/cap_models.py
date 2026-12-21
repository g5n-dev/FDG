"""Tenant-scoped model routing. Network calls are disabled unless a local service is explicitly allowed."""

from __future__ import annotations

import http.client
import json
import os
import re
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

from anyio import to_thread
from fastapi import APIRouter, Depends, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from .cap_alignment import digest, infer_claim, redact, reject
from .model_media import MAX_MEDIA_LENGTH, media_payload
from .core import (
    actor,
    audit,
    dump,
    get_db,
    load,
    now,
    read_only,
    require,
    suspend_writer,
    uid,
)

router = APIRouter()
Db = sqlite3.Connection
ENDPOINT = re.compile(
    r"http://127\.0\.0\.1:([1-9][0-9]{0,4})(/v1/(?:chat/completions|audio/transcriptions))"
)
Capability = Literal["claim", "generate", "vision", "transcribe", "configure"]
CONFIG_INSTRUCTION = (
    "仅根据配置需求输出一个 JSON 对象。不要解释或执行操作。只填明确的字段。"
    "可用 name、model、revision、feature (claim/generate/vision/transcribe/configure)、"
    "unit (requests/tokens/slots/cents)、quota、context、purpose (interactive/batch/both)、"
    "max_cents_per_call。数字用正整数。不得输出地址、凭证、授权或状态。"
)
PRIVATE_SETTING = re.compile(
    r"(?i)密钥|令牌|凭证|密码|授权码|https?://|bearer\s|sk-[\w-]+|api[ _-]?key|password|secret|FDG_CRED_"
)


class Body(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


def _default_capabilities() -> list[Capability]:
    return ["claim"]


class Plan(Body):
    name: str = Field(min_length=1, max_length=70)
    model: str = Field(min_length=1, max_length=90, pattern=r"^[A-Za-z0-9_.:/-]+$")
    revision: str = Field(default="1", min_length=1, max_length=64)
    adapter: Literal["rule", "openai_local", "openai_transcription"] = "rule"
    endpoint: str = Field(default="", max_length=150)
    credential_ref: str = Field(default="", max_length=80)
    capabilities: list[Capability] = Field(
        default_factory=_default_capabilities, min_length=1, max_length=3
    )
    purpose: Literal["batch", "interactive", "both"] = "batch"
    unit: Literal["requests", "tokens", "slots", "cents"] = "requests"
    quota: int = Field(gt=0, le=1_000_000_000)
    context: int = Field(default=8192, ge=128, le=1_000_000)
    max_cents_per_call: int = Field(default=0, ge=0, le=1_000_000)
    expires_at: str = Field(default="", max_length=60)
    terms_confirmed: bool = False


class Estimate(Body):
    model_id: str = Field(default="", max_length=100)
    capability: Capability = "claim"
    purpose: Literal["batch", "interactive"] = "batch"
    samples: int = Field(default=1, ge=1, le=1_000_000)
    batch_size: int = Field(default=1, ge=1, le=512)
    candidates: int = Field(default=1, ge=1, le=100)
    rounds: int = Field(default=1, ge=1, le=20)
    retries: int = Field(default=0, ge=0, le=10)
    parallelism: int = Field(default=1, ge=1, le=512)
    input_tokens: int = Field(default=500, ge=1, le=1_000_000)
    output_tokens: int = Field(default=128, ge=1, le=1_000_000)


class Reserve(Estimate):
    operation_id: str = Field(min_length=1, max_length=128)


class Settle(Body):
    reservation: str = Field(min_length=1, max_length=100)
    actual: int = Field(ge=0, le=1_000_000_000)
    reported: int | None = Field(None, ge=0, le=1_000_000_000)


class Inference(Body):
    model_id: str = Field(min_length=1, max_length=100)
    operation_id: str = Field(min_length=1, max_length=128)
    text: str = Field(default="", max_length=4000)
    capability: Capability = "claim"
    media: str = Field(default="", max_length=MAX_MEDIA_LENGTH)
    purpose: Literal["batch", "interactive"] = "batch"


def _request_digest(body):
    # Preserve the identity of text-only operations created before media support.
    omitted = set()
    if isinstance(body, Inference):
        if not body.media:
            omitted.add("media")
        if body.purpose == "batch":
            omitted.add("purpose")
    return digest(body.model_dump(exclude=omitted))


class Suggestion(Body):
    """Only reversible form fields. No authority, destination, status or secrets."""

    name: str | None = Field(None, min_length=1, max_length=70)
    model: str | None = Field(
        None, min_length=1, max_length=90, pattern=r"^[A-Za-z0-9_.:/-]+$"
    )
    revision: str | None = Field(None, min_length=1, max_length=64)
    feature: Capability | None = None
    purpose: Literal["batch", "interactive", "both"] | None = None
    unit: Literal["requests", "tokens", "slots", "cents"] | None = None
    quota: int | None = Field(None, gt=0, le=1_000_000_000)
    context: int | None = Field(None, ge=128, le=1_000_000)
    max_cents_per_call: int | None = Field(None, ge=0, le=1_000_000)


def _suggestion(answer):
    def unique(pairs):
        obj = dict(pairs)
        if len(obj) != len(pairs):
            raise ValueError
        return obj

    try:
        obj = json.loads(answer, object_pairs_hook=unique)
        suggestion = Suggestion.model_validate(obj, strict=True)
        result = suggestion.model_dump(exclude_none=True)
        if (
            not result
            or len(result) != len(obj)
            or PRIVATE_SETTING.search(dump(result))
        ):
            raise ValueError
        if suggestion.unit == "cents" and not suggestion.max_cents_per_call:
            raise ValueError
        return {"output": dump(result)}
    except (TypeError, ValueError, RecursionError):
        # The model consumed quota even if it did not produce a usable draft.
        return {"proposal_invalid": True}


class ModelLookup(Body):
    operation_id: str = Field(min_length=1, max_length=128)
    kind: Literal["manual", "inference", "configuration"]


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS cap_models(
      tenant TEXT NOT NULL, id TEXT NOT NULL, spec TEXT NOT NULL,
      active INTEGER NOT NULL DEFAULT 1, created_at TEXT NOT NULL,
      PRIMARY KEY(tenant, id));
    CREATE TABLE IF NOT EXISTS cap_ledger(
      tenant TEXT NOT NULL, id TEXT NOT NULL, model_id TEXT NOT NULL,
      actor_id TEXT NOT NULL, operation_id TEXT NOT NULL, digest TEXT NOT NULL,
      reserved INTEGER NOT NULL, actual INTEGER, status TEXT NOT NULL,
      kind TEXT NOT NULL, created_at TEXT NOT NULL, completed_at TEXT, usage_source TEXT,
      PRIMARY KEY(tenant, id), UNIQUE(tenant, operation_id),
      FOREIGN KEY(tenant, model_id) REFERENCES cap_models(tenant,id));
    CREATE TABLE IF NOT EXISTS cap_usage_conflicts(
      tenant TEXT NOT NULL, reservation TEXT NOT NULL, reported TEXT NOT NULL,
      prior_actual INTEGER, received_at TEXT NOT NULL,
      PRIMARY KEY(tenant,reservation),
      FOREIGN KEY(tenant,reservation) REFERENCES cap_ledger(tenant,id));
    CREATE INDEX IF NOT EXISTS cap_usage_by_model ON cap_ledger(tenant,model_id,status);
    """)
    # A historical total cannot tell us whether an operator reconciled a call.
    # Leave its source unknown. Serialize this upgrade across startup workers.
    if "usage_source" not in {
        c[1] for c in db.execute("PRAGMA table_info(cap_ledger)")
    }:
        db.execute("BEGIN IMMEDIATE")
        if "usage_source" not in {
            c[1] for c in db.execute("PRAGMA table_info(cap_ledger)")
        }:
            db.execute("ALTER TABLE cap_ledger ADD COLUMN usage_source TEXT")
        db.commit()
    # Finish the WAL read before seeding. A concurrent worker may commit
    # between tenants, and SQLite cannot upgrade a stale reader to a writer.
    for tenant in db.execute("SELECT id FROM tenants").fetchall():
        seed(db, tenant["id"])


def seed(db, tenant):
    plan = Plan(
        name="内置文本判定器",
        model="claim-rules",
        quota=10000,
        purpose="both",
        terms_confirmed=True,
    ).model_dump()
    db.execute(
        "INSERT OR IGNORE INTO cap_models(tenant,id,spec,created_at) VALUES(?,?,?,?)",
        (tenant, "local-rules", dump(plan), now()),
    )


def _scope(tenant):
    # Environment variables supplied by the local operator, never by another tenant.
    safe = str(tenant).upper()
    if not re.fullmatch(r"[A-Z0-9_]{1,48}", safe):
        return "", set()
    return "FDG_CRED_" + safe + "_", {
        item.strip()
        for item in os.environ.get("FDG_MODEL_ENDPOINTS_" + safe, "").split(",")
        if item.strip()
    }


def endpoint_checks(spec, tenant):
    problems = []
    if spec["adapter"] == "rule":
        if (
            spec["model"] != "claim-rules"
            or spec["revision"] != "1"
            or set(spec["capabilities"]) != {"claim"}
        ):
            problems.append("内置适配器仅支持 claim-rules 修订 1 的承诺识别。")
        if spec["credential_ref"] or spec["endpoint"]:
            problems.append("内置规则不使用凭证或外部端点。")
    else:
        endpoint, ref = spec["endpoint"], spec["credential_ref"]
        match = ENDPOINT.fullmatch(endpoint)
        prefix, allowed = _scope(tenant)
        speech = spec["adapter"] == "openai_transcription"
        path = "/v1/audio/transcriptions" if speech else "/v1/chat/completions"
        caps = set(spec["capabilities"])
        if len(caps) != len(spec["capabilities"]):
            problems.append("模型能力不能重复。")
        if (
            (speech and caps != {"transcribe"})
            or (not speech and "transcribe" in caps)
            or (match and match.group(2) != path)
        ):
            problems.append("接口协议、路径与语音转写能力不匹配。")
        if "configure" in caps and (
            caps != {"configure"} or spec["purpose"] != "interactive"
        ):
            problems.append("配置助手仅限独立的交互方案。")
        if not match or int(match.group(1)) > 65535 or endpoint not in allowed:
            problems.append("未获本机端点白名单授权。")
        if ref:
            if (
                not prefix
                or not ref.startswith(prefix)
                or not re.fullmatch(r"[A-Z0-9_]+", ref[len(prefix) :])
            ):
                problems.append("仅接受本租户已配置的环境变量引用。")
            elif not os.environ.get(ref):
                problems.append("凭证引用未配置。")
    return problems


def _plans(db, tenant):
    sql = """
    SELECT m.*,
      COALESCE(SUM(CASE WHEN l.status='settled' THEN l.actual ELSE 0 END),0) spent,
      COALESCE(SUM(CASE WHEN l.status!='settled' THEN l.reserved ELSE 0 END),0) held,
      COALESCE(SUM(CASE WHEN l.status='settled' AND l.usage_source IN ('ceiling','rule_bytes')
               THEN l.actual ELSE 0 END),0) estimated_spent,
      count(CASE WHEN l.status='settled' AND l.usage_source IS NULL THEN 1 END) unknown_count,
      count(CASE WHEN l.status!='settled' THEN c.reservation END) disputed
    FROM cap_models m LEFT JOIN cap_ledger l ON m.tenant=l.tenant AND m.id=l.model_id
    LEFT JOIN cap_usage_conflicts c ON c.tenant=l.tenant AND c.reservation=l.id
    WHERE m.tenant=? GROUP BY m.id ORDER BY m.created_at DESC,m.id
    """
    results = []
    for row in db.execute(sql, (tenant,)):
        item = load(row["spec"])
        consumed = 0 if item["unit"] == "slots" else row["spent"]
        item.update(
            id=row["id"],
            active=bool(row["active"]),
            spent=consumed,
            estimated_spent=row["estimated_spent"],
            unknown_count=row["unknown_count"],
            held=row["held"],
            available=0
            if row["disputed"]
            else max(0, item["quota"] - row["held"] - consumed),
            disputed=row["disputed"],
            created_at=row["created_at"],
        )
        results.append(item)
    return results


def _public(row):
    return {k: v for k, v in row.items() if k not in {"credential_ref", "endpoint"}}


def _quote(plan, q, tenant):
    reasons = endpoint_checks(plan, tenant)
    if plan.get("disputed"):
        reasons.append("存在用量争议，请管理员在额度台账核对回执。")
    if not plan["active"]:
        reasons.append("资源已停用。")
    if not plan["terms_confirmed"]:
        reasons.append("用途授权未确认。")
    if plan["expires_at"] and datetime.fromisoformat(
        plan["expires_at"]
    ) <= datetime.now(timezone.utc):
        reasons.append("方案已到期。")
    if plan["purpose"] not in {q.purpose, "both"}:
        reasons.append("当前套餐不允许所选用途。")
    if q.capability not in plan["capabilities"]:
        reasons.append("模型缺少该能力。")
    if q.input_tokens + q.output_tokens > plan["context"]:
        reasons.append("单次输入与输出上限超过可用上下文。")
    calls = (
        ((q.samples + q.batch_size - 1) // q.batch_size)
        * q.candidates
        * q.rounds
        * (1 + q.retries)
    )
    cost = {
        "requests": calls,
        "tokens": calls * (q.input_tokens + q.output_tokens),
        "slots": min(q.parallelism, calls),
        "cents": calls * plan["max_cents_per_call"],
    }[plan["unit"]]
    if cost > plan["available"]:
        reasons.append("可用额度不足，请调整样本数量或计划。")
    return {
        **_public(plan),
        "calls": calls,
        "required": cost,
        "eligible": not reasons,
        "reasons": reasons,
    }


def _find(db, tenant, model_id):
    for plan in _plans(db, tenant):
        if plan["id"] == model_id:
            return plan
    reject("资源不存在或无权访问。", 404)


# A lost response never releases the hold. After a grace period an administrator
# can reconcile it, without having to restart a worker or contact the provider.
def _status(row):
    if row["status"] == "pending":
        age = datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"])
        if age.total_seconds() >= 60:
            return "unconfirmed"
    return row["status"]


def _usage(row):
    # Keep very large reported values as exact decimal text. They must not be
    # truncated to SQLite or browser numbers, or silently fit the local limit.
    if row["reported"] is None:
        return {}
    number = int(row["reported"])
    return {
        "reported": number if number <= 1_000_000_000 else row["reported"],
        "prior_actual": row["prior_actual"],
        "received_at": row["received_at"],
    }


def _basis(source, status="settled"):
    """Only the settlement itself establishes how this particular amount was obtained."""
    if status != "settled":
        return {"usage_source": None, "estimated": None}
    if source is None:
        return {"usage_source": "unknown", "estimated": None}
    return {"usage_source": source, "estimated": source in ("ceiling", "rule_bytes")}


def _entry(row, u):
    item = {
        k: row[k]
        for k in row.keys()
        if k not in ("reported", "prior_actual", "received_at")
    }
    item.update(_usage(row))
    owner = item.pop("actor_id")
    status = item["status"] = _status(row)
    item.update(_basis(row["usage_source"], status))
    item["can_settle"] = (
        not isinstance(item.get("reported"), str)
        and status in {"reserved", "unconfirmed"}
        and (u["role"] == "admin" or (item["kind"] == "manual" and owner == u["id"]))
    )
    return item


# The FDE dashboard and paginated ledger must use exactly the same scope.
# A reconciled receipt remains in the conflict history, but is no longer open.
_USAGE_FILTERS = {
    "disputes": "l.status!='settled' AND c.reservation IS NOT NULL",
    "estimated": "l.status='settled' AND l.usage_source IN ('ceiling','rule_bytes')",
}
_LEDGER_FROM = """FROM cap_ledger l LEFT JOIN cap_usage_conflicts c
    ON c.tenant=l.tenant AND c.reservation=l.id"""


def dashboard_usage(db, tenant):
    # Counts only: prices, tokens and concurrency never share a unit.
    return dict(
        db.execute(
            f"""SELECT count(*) FILTER (WHERE {_USAGE_FILTERS["disputes"]}) AS model_disputes,
                   count(*) FILTER (WHERE {_USAGE_FILTERS["estimated"]}) AS model_estimated
            {_LEDGER_FROM} WHERE l.tenant=?""",
            (tenant,),
        ).fetchone()
    )


@router.get("/models")
def models(
    open_only: bool = False,
    usage: Literal["disputes", "estimated"] | None = None,
    offset: int = Query(0, ge=0, le=2**31 - 1),
    before: str | None = Query(None, min_length=1, max_length=128),
    after: str | None = Query(None, min_length=1, max_length=128),
    reservation: str | None = Query(None, min_length=1, max_length=128),
    u=Depends(actor),
    db: Db = Depends(get_db),
):
    require(u, "fde", "admin")
    tenant = u["tenant"]
    if usage and (reservation or open_only):
        reject("按用量分类时不能同时指定单笔或待处理筛选。")
    if reservation and (offset or before or after or open_only):
        reject("查询单笔台账时不能指定分页或待处理筛选。")
    if sum((bool(offset), bool(before), bool(after))) > 1:
        reject("请只指定一个额度台账翻页位置。")
    # Resolve the displayed boundary even if it has just left the open queue.
    # Reservation IDs survive restarts. Internal rowids never leave this read.
    boundary = before or after
    predicate = ""
    scope = "l.tenant=?"
    if usage:
        scope += " AND " + _USAGE_FILTERS[usage]
    elif open_only:
        scope += " AND l.status!='settled'"
    args = [tenant]
    if reservation:
        predicate = "AND l.id = ?"
        args.append(reservation)
    if boundary:
        anchor = db.execute(
            "SELECT rowid FROM cap_ledger WHERE tenant=? AND id=?", (tenant, boundary)
        ).fetchone()
        if not anchor:
            reject("找不到当前租户的台账位置，请重新打开额度台账。", 404)
        predicate = "AND l.rowid > ?" if after else "AND l.rowid < ?"
        args.append(anchor[0])
    # In either direction take the closest 60, then display newest first.
    order = "ASC" if after else "DESC"
    logs = db.execute(
        f"""SELECT l.id,l.model_id,l.kind,l.reserved,l.actual,l.status,l.created_at,l.completed_at,l.actor_id,l.usage_source,
                   c.reported,c.prior_actual,c.received_at
             {_LEDGER_FROM} WHERE {scope} {predicate}
             ORDER BY l.rowid {order} LIMIT 61 OFFSET ?""",
        (*args, offset),
    ).fetchall()
    page = logs[:60]
    if reservation and not page:
        reject("找不到当前租户的额度记录。", 404)
    older, newer = len(logs) > 60, bool(offset)
    if boundary and page:
        # The page we just left may have been fully settled by another desk.
        opposite = "<=" if after else ">="
        newer = (
            db.execute(
                f"""SELECT 1 {_LEDGER_FROM} WHERE {scope}
                 AND l.rowid {opposite} ? LIMIT 1""",
                (tenant, anchor[0]),
            ).fetchone()
            is not None
        )
    if after:
        page.reverse()
        newer, older = older, newer
    return {
        "items": [
            dict(_public(p), problems=endpoint_checks(p, tenant))
            for p in _plans(db, tenant)
        ],
        "ledger": [_entry(r, u) for r in page],
        "has_more": older,
        "next_before": page[-1]["id"] if older else None,
        "previous_after": page[0]["id"] if newer and page else None,
    }


@router.post("/models")
def register(body: Plan, u=Depends(actor), db: Db = Depends(get_db)):
    require(u, "admin", "fde")
    if body.adapter != "rule":
        require(u, "admin")
    if body.expires_at:
        try:
            date = datetime.fromisoformat(body.expires_at)
            if date.tzinfo is None or date <= datetime.now(timezone.utc):
                raise ValueError
        except ValueError:
            reject("有效期应为含时区的未来时间。")
    if body.unit == "cents" and not body.max_cents_per_call:
        reject("按金额计量必须提供每次调用的费用上限。")
    spec = body.model_dump()
    guards = endpoint_checks(spec, u["tenant"])
    if guards:
        reject(" ".join(guards))
    ident = uid("model")
    db.execute(
        "INSERT INTO cap_models(tenant,id,spec,created_at) VALUES(?,?,?,?)",
        (u["tenant"], ident, dump(spec), now()),
    )
    audit(db, u, "model.register", ident, {"adapter": body.adapter, "unit": body.unit})
    return {"id": ident}


class ChangeState(Body):
    active: bool


@router.post("/models/{model_id}/status")
def state(model_id: str, body: ChangeState, u=Depends(actor), db: Db = Depends(get_db)):
    require(u, "admin")
    _find(db, u["tenant"], model_id)
    db.execute(
        "UPDATE cap_models SET active=? WHERE tenant=? AND id=?",
        (body.active, u["tenant"], model_id),
    )
    audit(db, u, "model.status", model_id, body.model_dump())
    return body.model_dump()


@router.post("/models/check", dependencies=[Depends(read_only)])
def preflight(q: Estimate, u=Depends(actor), db: Db = Depends(get_db)):
    require(u, "fde", "admin")
    plans = (
        [_find(db, u["tenant"], q.model_id)] if q.model_id else _plans(db, u["tenant"])
    )
    quotes = [_quote(p, q, u["tenant"]) for p in plans]
    return {"items": quotes, "available": [p["id"] for p in quotes if p["eligible"]]}


def _operation(db, tenant, operation_id):
    return db.execute(
        """SELECT l.*,c.reported,c.prior_actual,c.received_at FROM cap_ledger l
        LEFT JOIN cap_usage_conflicts c ON c.tenant=l.tenant AND c.reservation=l.id
        WHERE l.tenant=? AND l.operation_id=?""",
        (tenant, operation_id),
    ).fetchone()


def _existing(db, u, q, kind, req_hash):
    duplicate = _operation(db, u["tenant"], q.operation_id)
    if duplicate:
        if (
            duplicate["actor_id"] != u["id"]
            or duplicate["digest"] != req_hash
            or duplicate["kind"] != kind
        ):
            reject("操作号已被另一申请使用。", 409)
        return dict(duplicate)
    return None


def _receipt(row, plan):
    return {
        "reservation": row["id"],
        "operation_id": row["operation_id"],
        "kind": row["kind"],
        "model_id": row["model_id"],
        "reserved": row["reserved"],
        "actual": row["actual"],
        "unit": plan["unit"],
        **_basis(row["usage_source"], row["status"]),
        "status": _status(row),
        "duplicate": True,
        **_usage(row),
    }


@router.post("/models/receipt", dependencies=[Depends(read_only)])
def receipt(
    # A minimal reservation and an empty inference share the same two IDs.
    # Only the reservation is valid without either text or media.
    body: Reserve | Inference | ModelLookup,
    u=Depends(actor),
    db: Db = Depends(get_db),
):
    """Check the original application without persisting its text or dispatching it."""
    if isinstance(body, Inference) and body.capability == "configure":
        require(u, "admin")
    elif isinstance(body, ModelLookup) and body.kind == "configuration":
        require(u, "admin")
    else:
        require(u, "fde")
    if isinstance(body, ModelLookup):
        # A closed tab retained no prompt. Only the original actor may resolve
        # the opaque operation. Writes still require a matching full digest.
        stored = _operation(db, u["tenant"], body.operation_id)
        configuring = body.kind == "configuration"
        kind = "inference" if configuring else body.kind
        if not stored or stored["actor_id"] != u["id"] or stored["kind"] != kind:
            return {**body.model_dump(), "status": "missing"}
        plan = _find(db, u["tenant"], stored["model_id"])
        if ("configure" in plan["capabilities"]) != configuring:
            return {**body.model_dump(), "status": "missing"}
        return _receipt(stored, plan)
    kind = "inference" if isinstance(body, Inference) else "manual"
    row = _existing(db, u, body, kind, _request_digest(body))
    if not row:
        return {"status": "missing"}
    return _receipt(row, _find(db, u["tenant"], row["model_id"]))


def _reserve(db, u, q, kind, req_hash):
    tenant = u["tenant"]
    duplicate = _existing(db, u, q, kind, req_hash)
    if duplicate:
        return duplicate, True
    plan = _find(db, tenant, q.model_id)
    quote = _quote(plan, q, tenant)
    if not quote["eligible"]:
        reject(" ".join(quote["reasons"]), 409)
    rid = uid("quota")
    db.execute(
        """INSERT INTO cap_ledger
        (tenant,id,model_id,actor_id,operation_id,digest,reserved,status,kind,created_at)
        VALUES(?,?,?,?,?,?,?,'reserved',?,?)""",
        (
            tenant,
            rid,
            plan["id"],
            u["id"],
            q.operation_id,
            req_hash,
            quote["required"],
            kind,
            now(),
        ),
    )
    audit(
        db,
        u,
        "model.reserve",
        rid,
        {"model": plan["id"], "reserved": quote["required"]},
    )
    return {"id": rid, "status": "reserved", "reserved": quote["required"]}, False


@router.post("/models/reserve")
def reserve(q: Reserve, u=Depends(actor), db: Db = Depends(get_db)):
    require(u, "fde")
    if q.capability == "configure":
        reject("配置助手仅供管理员交互使用。", 403)
    if not q.model_id:
        reject("请选择一个已核准的资源。")
    row, old = _reserve(db, u, q, "manual", digest(q.model_dump()))
    return {
        "reservation": row["id"],
        "operation_id": q.operation_id,
        "model_id": q.model_id,
        "kind": "manual",
        "status": row["status"],
        "reserved": row["reserved"],
        "duplicate": old,
    }


def _settle(db, u, rid, actual, *, source, reported=None):
    manual = source == "manual"
    row = db.execute(
        "SELECT * FROM cap_ledger WHERE tenant=? AND id=?", (u["tenant"], rid)
    ).fetchone()
    if not row:
        reject("找不到当前租户的额度记录。", 404)
    if row["actor_id"] != u["id"] and u["role"] != "admin":
        reject("无权结算此记录。", 403)
    if manual and row["kind"] != "manual" and u["role"] != "admin":
        reject("推理回执未确认，需管理员对账。", 403)
    if manual and _status(row) == "pending":
        reject("试判仍在等待回执，请稍后核对。", 409)
    conflict = db.execute(
        "SELECT reported FROM cap_usage_conflicts WHERE tenant=? AND reservation=?",
        (u["tenant"], rid),
    ).fetchone()
    if conflict:
        if (
            not manual
            or u["role"] != "admin"
            or reported != actual
            or str(actual) != conflict["reported"]
        ):
            reject("回执与原申请有差异。请刷新并核实回执用量，不能按旧记录结算。", 409)
    elif reported is not None:
        reject("没有对应的争议回执，请刷新台账。", 409)
    if row["status"] == "settled":
        if actual != row["actual"]:
            reject("重复结算的金额不一致。", 409)
        return True, row["usage_source"]
    if actual > row["reserved"] and not conflict:
        reject("超过原预留上限，请对账。", 409)
    if conflict:
        source = "reconciled"
    db.execute(
        """UPDATE cap_ledger SET actual=?,status='settled',completed_at=?,usage_source=?
           WHERE tenant=? AND id=?""",
        (actual, now(), source, u["tenant"], rid),
    )
    audit(db, u, "model.settle", rid, {"actual": actual, "usage_source": source})
    return False, source


@router.post("/models/settle")
def settle(body: Settle, u=Depends(actor), db: Db = Depends(get_db)):
    require(u, "fde", "admin")
    duplicate, _ = _settle(
        db, u, body.reservation, body.actual, source="manual", reported=body.reported
    )
    return {"status": "settled", "duplicate": duplicate}


def _local_completion(plan, prompt, payload=None):
    """Explicit numeric loopback endpoint. No ambient proxy, DNS, file URL, redirects or credentials in errors."""
    endpoint = ENDPOINT.fullmatch(plan["endpoint"])
    port = int(endpoint.group(1))
    headers = {"Content-Type": "application/json"}
    if plan["credential_ref"]:
        headers["Authorization"] = "Bearer " + os.environ[plan["credential_ref"]]
    if payload is not None:
        body, headers["Content-Type"], _ = payload
    else:
        messages = [{"role": "user", "content": prompt}]
        if "configure" in plan["capabilities"]:
            messages.insert(0, {"role": "system", "content": CONFIG_INSTRUCTION})
        body = dump(
            {
                "model": plan["model"],
                "messages": messages,
                "max_tokens": 128,
                "temperature": 0,
            }
        ).encode()
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=4)
    try:
        conn.request("POST", endpoint.group(2), body=body, headers=headers)
        r = conn.getresponse()
        if r.status != 200:
            raise ValueError
        # A bounded HTTPResponse.read() may return a parseable prefix on
        # premature EOF. No part of that receipt is reliable, including usage.
        expected = r.length
        raw = r.read(64 * 1024 + 1)
        if len(raw) > 64 * 1024 or (expected is not None and len(raw) != expected):
            raise ValueError
        data = json.loads(raw)
        tokens = data.get("usage", {}).get("total_tokens")
        if plan["unit"] == "tokens" and (type(tokens) is not int or tokens <= 0):
            raise ValueError
        # A provider can report billable tokens even when no usable text was
        # produced. Keep that evidence separate from the answer, never the text.
        try:
            # A stopped choice (even valid proposal JSON) cannot override an
            # incomplete request. Legacy gateways may omit the outer status.
            # Keep credible token usage for reconciliation, never the fragment.
            status = data.get("status", "completed")
            if (
                data.get("error")
                or data.get("incomplete_details") is not None
                or not isinstance(status, str)
                or status.strip().lower() not in {"completed", "success", "succeeded"}
            ):
                raise ValueError
            # Transcription returns text directly, never a chat choice.
            if plan["adapter"] == "openai_transcription":
                choice = {"message": {"content": data["text"]}}
            else:
                choice = data["choices"][0]
            message = choice["message"]
            answer = message["content"]
            # Older adapters can omit role and finish_reason. An echoed
            # user message or tool result is never an assistant's answer,
            # even if the adapter says it stopped normally.
            # Slicing a long answer could remove a qualification or negation.
            if (
                choice.get("finish_reason", "stop") != "stop"
                or message.get("role", "assistant") != "assistant"
                or message.get("refusal")
                or message.get("tool_calls")
                or message.get("function_call")
                or not isinstance(answer, str)
                or not answer.strip()
                or len(answer) > 4000
            ):
                raise ValueError
            if plan["credential_ref"] and os.environ[plan["credential_ref"]] in answer:
                raise ValueError
        except (KeyError, IndexError, TypeError, ValueError):
            if plan["unit"] == "tokens":
                return None, tokens
            raise
        return redact(answer), tokens
    finally:
        conn.close()


def _finish_dispatch(request, db):
    # Usage belongs to the original tenant even if a session expired in flight.
    # Commit it before checking whether the caller may still see the receipt.
    # actor() refreshes request.state.actor. Keep the identity that dispatched.
    original = request.state.actor
    db.commit()
    current = actor(request, db)
    require(current, original["role"])
    if (current["tenant"], current["id"]) != (original["tenant"], original["id"]):
        reject("工作区已变更，请在原工作区核对用量。", 403)


@dataclass(frozen=True, repr=False)
class _Dispatch:
    plan: dict
    record: dict
    prompt: str
    payload: tuple[bytes, str, int] | None


async def _inference_slot(request: Request):
    # Queue before reserving quota or taking the sole database writer.
    async with request.app.state.model_limit():
        yield


@router.post("/models/infer", dependencies=[Depends(_inference_slot, scope="function")])
async def infer(
    body: Inference, request: Request, u=Depends(actor), db: Db = Depends(get_db)
):
    dispatch = await to_thread.run_sync(_prepare_inference, body, u, db)
    if not isinstance(dispatch, _Dispatch):
        return dispatch  # Existing receipt. Never contact the provider again.
    result = None
    if dispatch.plan["adapter"] != "rule":
        async with suspend_writer(request, db):
            result = await to_thread.run_sync(_call_provider, dispatch)
    return await to_thread.run_sync(
        _complete_inference, request, body, u, db, dispatch, result
    )


def _prepare_inference(body, u, db):
    configuring = body.capability == "configure"
    require(u, "admin" if configuring else "fde")
    tenant = u["tenant"]
    plan = _find(db, tenant, body.model_id)
    if configuring and PRIVATE_SETTING.search(body.text):
        reject("请勿在配置需求中填写地址、凭证或密钥。")
    prompt = redact(body.text)
    payload = None
    overhead = len(CONFIG_INSTRUCTION.encode()) if configuring else 0
    if body.capability in {"vision", "transcribe"}:
        try:
            payload = media_payload(body.capability, plan["model"], prompt, body.media)
        except ValueError:
            reject(
                "请检查输入。图文需要提示和 PNG/JPEG，转写需要 60 秒内的 PCM WAV，文件上限 2 MiB。"
            )
        overhead = payload[2]
    elif body.media or not prompt:
        reject("当前能力仅支持非空文本。")
    q = Reserve(
        purpose="interactive" if configuring else body.purpose,
        model_id=body.model_id,
        operation_id=body.operation_id,
        capability=body.capability,
        input_tokens=len(prompt.encode()) + 64 + overhead,
        output_tokens=128,
    )
    record, old = _reserve(db, u, q, "inference", _request_digest(body))
    rid = record["id"]
    if old:
        return _receipt(record, plan)
    if plan["adapter"] != "rule":
        # Commit the operation ID and hold before crossing the process boundary.
        # The second transaction may fail independently of provider acceptance.
        db.execute(
            "UPDATE cap_ledger SET status='pending' WHERE tenant=? AND id=?",
            (tenant, rid),
        )
        db.commit()
    return _Dispatch(plan, record, prompt, payload)


def _call_provider(dispatch):
    try:
        if dispatch.payload is None:
            return _local_completion(dispatch.plan, dispatch.prompt)
        return _local_completion(dispatch.plan, dispatch.prompt, dispatch.payload)
    except (
        OSError,
        http.client.HTTPException,
        ValueError,
        TypeError,
        KeyError,
        IndexError,
        RecursionError,
        AttributeError,
    ):
        return None


def _complete_inference(request, body, u, db, dispatch, result):
    plan, record = dispatch.plan, dispatch.record
    rid, tenant = record["id"], u["tenant"]
    configuring = body.capability == "configure"
    identity = {
        "reservation": rid,
        "operation_id": body.operation_id,
        "model_id": body.model_id,
        "kind": "inference",
    }
    if plan["adapter"] == "rule":
        prompt = dispatch.prompt
        flag = infer_claim(prompt, "")
        answer = {True: "有成功表述", False: "未宣称成功", None: "表述不确定，需复核"}[
            flag
        ]
        token_count = len(prompt.encode())
    else:
        db.execute("BEGIN IMMEDIATE")
        if result is None:
            changed = db.execute(
                """UPDATE cap_ledger SET status='unconfirmed'
                   WHERE tenant=? AND id=? AND status='pending'""",
                (tenant, rid),
            )
            if changed.rowcount:
                audit(db, u, "model.reconcile", rid, {"model": plan["id"]})
            _finish_dispatch(request, db)
            if not changed.rowcount:
                return receipt(body, u, db)
            return {
                **identity,
                "status": "unconfirmed",
                "reason": "未取得有效回执，保留额度并暂停重试。",
            }
        answer, token_count = result
    actual, source = {
        "requests": (1, "request"),
        "tokens": (
            token_count,
            "rule_bytes" if plan["adapter"] == "rule" else "provider_tokens",
        ),
        "slots": (0, "release"),
        "cents": (plan["max_cents_per_call"], "ceiling"),
    }[plan["unit"]]
    if plan["adapter"] != "rule":
        # BEGIN IMMEDIATE above serializes this comparison against a manual
        # settlement from another process while the adapter was outstanding.
        current = db.execute(
            "SELECT actual FROM cap_ledger WHERE tenant=? AND id=?",
            (tenant, rid),
        ).fetchone()
        prior = current["actual"]
        # A configured ceiling is not a provider price. It cannot disprove
        # an operator's amount (including zero) recorded during the call.
        if prior is not None and source == "ceiling":
            actual = prior
        if answer is None and prior == actual:
            _finish_dispatch(request, db)
            return {**receipt(body, u, db), "output_unavailable": True}
        if (
            answer is None
            or actual > record["reserved"]
            or (prior is not None and prior != actual)
        ):
            db.execute(
                "INSERT INTO cap_usage_conflicts VALUES(?,?,?,?,?)",
                (tenant, rid, str(actual), prior, now()),
            )
            db.execute(
                """UPDATE cap_ledger SET status='unconfirmed',actual=NULL,completed_at=NULL,usage_source=NULL
                   WHERE tenant=? AND id=?""",
                (tenant, rid),
            )
            audit(
                db,
                u,
                "model.reconcile",
                rid,
                {
                    "model": plan["id"],
                    "reported": str(actual),
                    "prior_actual": prior,
                    "output_unavailable": answer is None,
                },
            )
            _finish_dispatch(request, db)
            return receipt(body, u, db)
    # Preserve the first settlement's source even when the numbers coincide.
    _, source = _settle(db, u, rid, actual, source=source)
    if plan["adapter"] != "rule":
        _finish_dispatch(request, db)
    return {
        **identity,
        "status": "settled",
        **(_suggestion(answer) if configuring else {"output": answer}),
        "actual": actual,
        "unit": plan["unit"],
        **_basis(source),
    }
