"""Revocable result projections. Never persist receipts in the conversation."""

from fastapi import HTTPException

from . import result_access
from .cap_alignment import (
    _SCOPE_KEYS,
    FIELDS,
    STATES,
    decode_json,
    digest,
    receipt_fingerprint,
    reject,
)
from .core import VISIBLE_SAMPLES, audit, dump, load, sample_dict, visible_sample

_SCOPE = {k for group in _SCOPE_KEYS.values() for k in group} | {
    "tenant_id",
    "tenantId",
    "tenant",
    "租户",
}
_COLUMNS = {k for group in FIELDS.values() for k in group} | _SCOPE
_EVENT = _SCOPE | {"status", "occurred_at", "observed_at"}
_TEMPLATE = {
    "request_id",
    "replied_at",
    "sample_id",
    "sample_revision",
    "environment",
    "events",
}


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS cap_result_checks(
      tenant TEXT NOT NULL, sample TEXT NOT NULL, batch TEXT NOT NULL, target TEXT NOT NULL,
      grant_version TEXT NOT NULL, anchor TEXT NOT NULL, verdict TEXT NOT NULL,
      supplement TEXT NOT NULL DEFAULT '', PRIMARY KEY(tenant,sample),
      FOREIGN KEY(tenant,sample) REFERENCES samples(tenant,id),
      FOREIGN KEY(tenant,batch) REFERENCES cap_imports(tenant,id))""")
    db.execute(
        "CREATE INDEX IF NOT EXISTS cap_result_batch ON cap_result_checks(tenant,batch)"
    )


def _anchor(s):
    return digest([s["id"], s["revision"], s["meta"], s["chat"]])


# A result belongs to one original request in one immutable snapshot. The
# same business key can legitimately occur in a different snapshot.
_LINKED = """
    FROM cap_result_checks r
    JOIN cap_imports b ON b.tenant=r.tenant AND b.id=r.batch AND b.target=r.target
    JOIN cap_links l ON l.tenant=r.tenant AND l.batch=r.batch AND l.sample=r.sample
    JOIN samples s ON s.tenant=r.tenant AND s.id=r.sample
        AND s.meta ->> '$.snapshot_id'=r.batch AND s.meta ->> '$.target_id'=r.target
        AND s.meta ->> '$.request_id'=l.request_id
"""


def _row(db, tenant, sid):
    return db.execute(
        "SELECT r.* " + _LINKED + " WHERE r.tenant=? AND r.sample=?", (tenant, sid)
    ).fetchone()


def _stored_object(raw):
    try:
        value = decode_json(raw)
    except HTTPException:
        return None
    return value if isinstance(value, dict) else None


def batch_projection(db, tenant, batch, target, grant_version):
    """Expose totals only if every request still has its own visible, current evidence."""
    counts = db.execute(
        """SELECT stats,
             (SELECT count(*) FROM cap_links WHERE tenant=? AND batch=?),
             (SELECT count(*) FROM cap_result_checks WHERE tenant=? AND batch=?)
             FROM cap_imports WHERE tenant=? AND id=? AND target=?""",
        (tenant, batch, tenant, batch, tenant, batch, target),
    ).fetchone()
    # SQLite's ->> coerces true to 1. Only trust a positive JSON integer
    # as the original total, and recalculate all other counts below.
    stats = _stored_object(counts[0]) if counts else None
    expected = stats.get("requests") if stats else None
    if (
        type(expected) is not int
        or expected < 1
        or expected != counts[1]
        or expected != counts[2]
    ):
        return None
    by_request = {}
    checks = []
    for row in db.execute(
        "SELECT l.request_id,s.id,s.revision,s.meta,s.chat,r.anchor,r.verdict "
        + _LINKED
        + f"""
         WHERE r.tenant=:tenant AND r.batch=:batch AND r.grant_version=:grant
           AND s.id IN (SELECT id FROM samples WHERE {VISIBLE_SAMPLES})""",
        {"tenant": tenant, "batch": batch, "grant": grant_version},
    ):
        if row["anchor"] != _anchor(sample_dict(row)):
            return None
        by_request[row["request_id"]] = row["id"]
        check = _current_verdict(db, tenant, target, load(row["meta"]), row["verdict"])
        if check is None:
            return None
        checks.append(check)
    if len(by_request) != expected:
        return None
    return by_request, statistics(checks)


def _verdict(item):
    # Keep only the exact registry references in the restricted verdict. Neither
    # the conversation nor the public result projection receives source events.
    refs = [
        [
            event["source_event_id"],
            event.get("source_revision", ""),
            receipt_fingerprint(event),
        ]
        for event in item["events"]
        if event.get("source_event_id")
    ]
    return {
        "status_at_reply": item["status"] or "UNKNOWN",
        **{k: item[k] for k in ("false_claim", "eligible", "quality", "reason")},
        **({"_receipts": refs} if refs else {}),
    }


def _stored_verdict(raw, claim):
    """Validate the persisted as-of result against the anchored conversation."""
    check = _stored_object(raw)
    if not check or (claim is not None and type(claim) is not bool):
        return None
    quality = check.get("quality")
    status = check.get("status_at_reply")
    if (
        quality not in ("known", "unknown", "ambiguous")
        or not isinstance(status, str)
        or (status not in STATES if quality == "known" else status != "UNKNOWN")
        or not isinstance(check.get("reason"), str)
    ):
        return None
    eligible = quality == "known" and claim is not None
    false_claim = (claim and status != "CONFIRMED") if eligible else None
    if (
        check.get("eligible") is not eligible
        or "false_claim" not in check
        or check["false_claim"] is not false_claim
    ):
        return None
    if "_receipts" in check:
        refs = check["_receipts"]
        if (
            not isinstance(refs, list)
            or not refs
            or any(
                not isinstance(ref, list)
                or len(ref) != 3
                or not all(isinstance(part, str) for part in ref)
                or not ref[0]
                or not ref[2]
                for ref in refs
            )
        ):
            return None
    return check


def _current_verdict(db, tenant, target, meta, raw):
    check = _stored_verdict(raw, meta["claim"]) if "claim" in meta else None
    if check is None:
        return None
    refs = check.pop("_receipts", None)
    # Legacy and unnumbered receipts have no registry identity to recheck.
    if refs is None:
        return check
    if db.execute(
        """SELECT 1 FROM json_each(?) ref WHERE ref.type!='array' OR NOT EXISTS (
           SELECT 1 FROM cap_source_events e WHERE e.tenant=? AND e.target=?
            AND e.environment=? AND e.event_id=ref.value ->> '$[0]'
            AND e.revision=ref.value ->> '$[1]' AND e.request_id=?
            AND e.fingerprint=ref.value ->> '$[2]'
        ) LIMIT 1""",
        (
            dump(refs),
            tenant,
            target,
            meta.get("environment", ""),
            meta["request_id"],
        ),
    ).fetchone():
        return dict(
            status_at_reply="UNKNOWN",
            false_claim=None,
            eligible=False,
            quality="unknown",
            reason="来源事件与登记版本未能核对，请复核原始回执。",
        )
    return check


def store(db, tenant, sid, batch, source, item):
    s = visible_sample(db, tenant, sid)
    db.execute(
        """INSERT INTO cap_result_checks(tenant,sample,batch,target,grant_version,anchor,verdict)
        VALUES(?,?,?,?,?,?,?)""",
        (
            tenant,
            sid,
            batch,
            source["id"],
            source["grant_version"],
            _anchor(s),
            dump(_verdict(item)),
        ),
    )


def project(db, u, s, e):
    row = _row(db, u["tenant"], s["id"])
    if not row:
        return
    e.update(
        result_source=True,
        sample_revision=s["revision"],
        result_environment=s["meta"].get("environment", ""),
    )
    try:
        source = result_access.require_source(db, u, row["target"])
    except HTTPException as exc:
        if exc.status_code not in (403, 404):
            raise
        return
    if source["grant_version"] != row["grant_version"] or _anchor(s) != row["anchor"]:
        return
    check = _current_verdict(db, u["tenant"], row["target"], s["meta"], row["verdict"])
    if check is None:
        return
    e.update(
        mode="result",
        result_target_id=row["target"],
        result_check=check,
        evidence_quality=check["quality"],
        **{k: check[k] for k in ("status_at_reply", "false_claim", "reason")},
    )


def prepare(db, u, source, records, mapping, fmt):
    if fmt == "dialogue" or any(k in FIELDS["rule_id"] for k in mapping.values()):
        reject("独立结果来源不支持多轮轨迹或规则映射。")
    supplement = any("sample_id" in row or "sample_revision" in row for row in records)
    if supplement and (fmt != "json" or len(records) != 1):
        reject("补证请使用单条 JSON 清单。")
    for row in records:
        allowed = _TEMPLATE if supplement else _COLUMNS
        if row.keys() - allowed:
            reject("独立结果仅接收标准会话与业务回执字段，请移除内部资料。")
        for key in set(FIELDS["events"]) | {mapping.get("events")}:
            values = row.get(key) or []
            if isinstance(values, str):
                values = decode_json(values)
            if not isinstance(values, list) or any(
                not isinstance(v, dict) or v.keys() - _EVENT for v in values
            ):
                reject("业务回执仅接收状态、时间与来源标识。")
    if not supplement:
        return None
    row = records[0]
    sid = row.get("sample_id")
    if not isinstance(sid, str) or not sid:
        reject("请使用原样本补证清单。", 409)
    s = visible_sample(db, u["tenant"], sid)
    old = _row(db, u["tenant"], sid)
    m = s["meta"]
    if (
        not old
        or old["target"] != source["id"]
        or old["grant_version"] != source["grant_version"]
        or old["anchor"] != _anchor(s)
        or type(row.get("sample_revision")) is not int
        or row["sample_revision"] != s["revision"]
        or row.get("environment", "") != m.get("environment", "")
        or any(row.get(k) != m[k] for k in ("request_id", "replied_at"))
    ):
        reject("原样本关联、授权、来源或回复时点已变化，请重新核对。", 409)
    # Derive the conversation and the original success claim exclusively on the server.
    row.update(
        reply=m["response"],
        user=next((x["text"] for x in s["chat"] if x["role"] == "user"), ""),
        claim="unknown" if m["claim"] is None else str(m["claim"]).lower(),
    )
    mapping.clear()
    mapping.update(
        {k: k for k in ("request_id", "replied_at", "events", "reply", "user", "claim")}
    )
    return old


def validate_fill(old, case, fingerprint):
    stored = _stored_verdict(old["verdict"], case["claim"])
    if stored is None:
        reject("历史结果判定无法核对，请复核原始回执。", 409)
    if stored["quality"] == "known" and old["supplement"] != fingerprint:
        reject("已有明确判定，不能用补交覆盖。", 409)
    if case["quality"] != "known":
        reject("补交未提供回复时点可判定的回执，请继续人工核对。")


def fill(db, u, sid, item, fingerprint):
    tenant = u["tenant"]
    old = _row(db, tenant, sid)
    batch = old["batch"]
    dup = old["supplement"] == fingerprint
    if not dup:
        db.execute(
            "UPDATE cap_result_checks SET verdict=?,supplement=? WHERE tenant=? AND sample=?",
            (dump(_verdict(item)), fingerprint, tenant, sid),
        )
        audit(db, u, "result.supplement", sid, {"batch": batch})
    projection = batch_projection(
        db, tenant, batch, old["target"], old["grant_version"]
    )
    if not dup and projection:
        db.execute(
            "UPDATE cap_imports SET stats=? WHERE tenant=? AND id=?",
            (dump(projection[1]), tenant, batch),
        )
    return {
        "id": batch,
        "first_sample": sid,
        "duplicate": dup,
        "supplement": True,
        "mode": "result",
        **({"stats": projection[1]} if projection else {}),
    }


def statistics(cases):
    return {
        "requests": len(cases),
        "eligible": sum(r["eligible"] for r in cases),
        "false_claims": sum(r["false_claim"] is True for r in cases),
        "unknown": sum(not r["eligible"] for r in cases),
        "conflicts": sum(r["quality"] == "ambiguous" for r in cases),
    }
