"""Portfolio, scoped operations, point-in-time evaluation and customer follow-up."""

import asyncio
import re
import secrets
from datetime import datetime, timedelta, timezone
from itertools import islice
from typing import Literal

from anyio import to_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ConfigDict, field_validator

from .core import (
    actor,
    pooled_read,
    transaction_slot,
    request_transaction,
    get_db,
    require,
    rows,
    now,
    uid,
    dump,
    load,
    audit,
    hasher,
    ROLES,
    IO_REPORT,
    VISIBLE_SAMPLES,
    VISIBLE_RESOURCE,
    visible_family_sql,
    visible_sample,
    sample_dict,
    digest,
)
from . import result_access, target_binding
from .seed import make_target
from .measurement import totals, paired_reports
from .cap_alignment import redact, snapshot_quality_sql

router = APIRouter(prefix="/api")
U, DB = Depends(actor), Depends(get_db)
MISSING = "记录不存在或无权访问。"


class Body(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


class Tenant(Body):
    name: str = Field(min_length=2, max_length=60)
    industry: Literal["智能客服", "智能质检", "预约", "零售", "售后", "通用"]
    mode: Literal["full", "io"]


class Person(Body):
    username: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_.-]{1,49}$")
    name: str = Field("", max_length=40)
    role: str
    existing: bool = False


class FdeScope(Body):
    previous: Literal["fde", "fde_summary"]
    role: Literal["fde", "fde_summary"]


class TargetReceipt(Body):
    operation_id: target_binding.OperationId


class Target(Body):
    operation_id: target_binding.OperationId = ""
    name: str = Field(min_length=1, max_length=70)
    mode: Literal["full", "io"]
    kind: Literal["service", "business", "result"]

    @field_validator("name")
    @classmethod
    def check_name(cls, value, info):
        # Keyed submissions can be retried in either client. Keep the original
        # 2..70 character contract for callers that do not opt into receipts.
        low, high = (1, 60) if info.data.get("operation_id") else (2, 70)
        if not low <= len(value) <= high:
            raise ValueError(f"名称应为 {low} 至 {high} 个字符。")
        return value


@router.post("/tenants")
def new_workspace(body: Tenant, request: Request, u=U, db=DB):
    require(u, "admin")
    tid = "t" + secrets.token_hex(5)
    if db.execute(
        "SELECT 1 FROM tenants t JOIN memberships m ON m.tenant=t.id WHERE m.user_id=? AND t.name=?",
        (u["id"], body.name),
    ).fetchone():
        raise HTTPException(409, "已有同名工作区。")
    db.execute(
        "INSERT INTO tenants VALUES(?,?,?,?,?)",
        (tid, body.name, body.mode, body.industry, now()),
    )
    db.execute("INSERT INTO memberships VALUES(?,?,?)", (tid, u["id"], "admin"))
    make_target(db, tid, body.mode, body.industry)
    cap = request.app.state.modules.get("capabilities")
    if cap:
        cap.seed(db, tid)
    audit(
        db,
        {**u, "tenant": tid},
        "tenant.create",
        tid,
        {"mode": body.mode, "industry": body.industry},
    )
    return {"id": tid}


def _roster(db, tenant, person=None):
    # A removal followed by a grant may restore the exact same role. The
    # audit sequence is durable across restarts, including for seeded members.
    members = rows(
        db,
        """SELECT u.id,u.name,u.username,m.role,
          (SELECT max(e.id) FROM events e
           WHERE e.tenant=m.tenant AND e.resource=m.user_id
           AND e.action IN ('member.assign','member.revoke','member.fde_scope')) AS change_id
        FROM memberships m JOIN users u ON u.id=m.user_id
        WHERE m.tenant=? AND (? IS NULL OR m.user_id=?) ORDER BY m.role,u.username""",
        (tenant, person, person),
    )
    for entry in members:
        entry["version"] = digest(
            dump([tenant, entry["id"], entry["role"], entry.pop("change_id")])
        )
    return members


def _check_membership(db, tenant, person, request):
    # Older API clients can still request an unconditional change. Both
    # workbenches send the exact version from the confirmation dialog.
    expected = request.headers.get("if-match")
    if expected is None:
        return
    current = _roster(db, tenant, person)
    if not current or expected != '"' + current[0]["version"] + '"':
        raise HTTPException(412, "成员授权已变化，本次操作未执行。请核对最新成员。")


@router.get("/workspace")
def workspace(u=U, db=DB):
    require(u, "admin", "fde")
    users = _roster(db, u["tenant"]) if u["role"] == "admin" else []
    return dict(
        members=users,
        can_bind_result=u["role"] == "admin"
        and result_access.catalog(db, u)["granted"],
        targets=rows(
            db,
            "SELECT id,name,kind,mode,created_at FROM targets WHERE tenant=?",
            (u["tenant"],),
        ),
        roles=ROLES,
    )


@router.post("/targets")
def target(body: Target, u=U, db=DB):
    return target_binding.register(db, u, body, body.mode, catalog=False)


@router.post("/targets/receipt")
def target_receipt(body: TargetReceipt, u=U, db=DB):
    return target_binding.receipt(db, u, body.operation_id)


@router.post("/members")
def add_member(body: Person, u=U, db=DB):
    require(u, "admin")
    if body.role not in ROLES:
        raise HTTPException(422, "未知角色。")
    row = db.execute(
        "SELECT id FROM users WHERE username=? AND active=1", (body.username,)
    ).fetchone()
    pwd = None
    if body.existing:
        if not row:
            raise HTTPException(404, MISSING)
        person = row["id"]
        if person == u["id"]:
            raise HTTPException(403, "不能修改本人授权。")
    else:
        if row or not body.name:
            raise HTTPException(409, "请填写姓名并使用未注册的账号。")
        person = uid("u_")
        pwd = secrets.token_urlsafe(19)
        db.execute(
            "INSERT INTO users VALUES(?,?,?,?,1)",
            (person, body.username, body.name, hasher.hash(pwd)),
        )
    prior = db.execute(
        "SELECT role FROM member_history WHERE tenant=? AND user_id=?",
        (u["tenant"], person),
    ).fetchone()
    if (
        prior
        and prior["role"] != body.role
        and {prior["role"], body.role} != {"fde", "fde_summary"}
    ):
        raise HTTPException(409, "此账号已有历史职责，不能通过移除再加入绕过职责隔离。")
    db.execute(
        "INSERT INTO memberships VALUES(?,?,?)", (u["tenant"], person, body.role)
    )
    audit(db, u, "member.assign", person, {"role": body.role})
    return {"id": person, "initial_password": pwd}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS member_history(tenant TEXT,user_id TEXT,role TEXT,PRIMARY KEY(tenant,user_id));
    CREATE TABLE IF NOT EXISTS service_receipts(link TEXT PRIMARY KEY,feedback_id TEXT,operation TEXT,payload_hash TEXT,result TEXT);
    CREATE INDEX IF NOT EXISTS service_receipt_feedback ON service_receipts(feedback_id);
    CREATE TABLE IF NOT EXISTS service_followups(
        tenant TEXT NOT NULL, feedback_id TEXT NOT NULL, case_id TEXT NOT NULL,
        separate INTEGER NOT NULL CHECK(separate IN (0,1)),
        PRIMARY KEY(tenant,feedback_id),
        FOREIGN KEY(tenant,feedback_id) REFERENCES feedback(tenant,id),
        FOREIGN KEY(tenant,case_id) REFERENCES cases(tenant,id));
    CREATE INDEX IF NOT EXISTS service_followup_case ON service_followups(tenant,case_id);
    CREATE INDEX IF NOT EXISTS sample_case ON cases(tenant,sample_id,updated_at DESC);
    CREATE INDEX IF NOT EXISTS case_event_order ON events(tenant,resource,id);
    CREATE INDEX IF NOT EXISTS service_link_issuer ON events(tenant,resource) WHERE action='service.link';
    CREATE TABLE IF NOT EXISTS series(tenant TEXT,id TEXT,kind TEXT,author TEXT,revision INTEGER,body TEXT,created_at TEXT,PRIMARY KEY(tenant,id,revision));
    CREATE INDEX IF NOT EXISTS rubric_history ON series(tenant,created_at DESC) WHERE kind='rubric';
    """)

    # Cache only the tenant-wide sample totals. A committed write in any
    # process must invalidate the same snapshot that the next reader sees.
    db.executescript("""
    CREATE TABLE IF NOT EXISTS dashboard_sample_versions(
        tenant TEXT PRIMARY KEY, stamp BLOB NOT NULL) WITHOUT ROWID;
    INSERT OR IGNORE INTO dashboard_sample_versions
        SELECT id,randomblob(16) FROM tenants;
    CREATE TRIGGER IF NOT EXISTS dashboard_tenant_insert AFTER INSERT ON tenants
    BEGIN
        INSERT INTO dashboard_sample_versions VALUES(NEW.id, randomblob(16))
        ON CONFLICT(tenant) DO UPDATE SET stamp=excluded.stamp;
    END;
    """)
    # Dependencies of VISIBLE_SAMPLES, TRACE_ALLOWED and snapshot_quality_sql.
    # The current tenant mode itself is part of the lookup key below.
    installed = {
        row[0]
        for row in db.execute("SELECT name FROM sqlite_schema WHERE type='table'")
    }
    for table in (
        "samples",
        "targets",
        "cap_links",
        "cap_imports",
        "cap_source_events",
    ):
        if table not in installed:
            continue
        for event, keys in (
            ("insert", "NEW.tenant"),
            ("delete", "OLD.tenant"),
            ("update", "OLD.tenant, NEW.tenant"),
        ):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS dashboard_{table}_{event}
                AFTER {event} ON {table} BEGIN
                UPDATE dashboard_sample_versions SET stamp=randomblob(16)
                    WHERE tenant IN ({keys});
                END""")


def _revoke_sessions(db, tenant, person):
    db.execute("DELETE FROM sessions WHERE tenant=? AND user_id=?", (tenant, person))
    db.execute(
        "UPDATE delegates SET revoked=1 WHERE tenant=? AND user_id=?",
        (tenant, person),
    )


@router.post("/members/{person}/fde-scope")
def change_fde_scope(person: str, body: FdeScope, request: Request, u=U, db=DB):
    """Change FDE access in this tenant only. Never convert an independent reviewer."""
    require(u, "admin")
    if person == u["id"] or body.previous == body.role:
        raise HTTPException(403, "只能调整其他成员的 FDE 权限范围。")
    _check_membership(db, u["tenant"], person, request)
    current = db.execute(
        "UPDATE memberships SET role=? WHERE tenant=? AND user_id=? AND role=?",
        (body.role, u["tenant"], person, body.previous),
    )
    if not current.rowcount:
        raise HTTPException(409, "成员或授权范围已变化，请刷新后核对。")
    _revoke_sessions(db, u["tenant"], person)
    audit(db, u, "member.fde_scope", person, body.model_dump())
    return {"role": body.role}


@router.delete("/members/{person}")
def remove_member(person: str, request: Request, u=U, db=DB):
    require(u, "admin")
    if person == u["id"]:
        raise HTTPException(403, "不能移除本人。")
    _check_membership(db, u["tenant"], person, request)
    row = db.execute(
        "SELECT * FROM memberships WHERE tenant=? AND user_id=?", (u["tenant"], person)
    ).fetchone()
    if not row:
        raise HTTPException(404, MISSING)
    db.execute(
        "INSERT OR IGNORE INTO member_history VALUES(?,?,?)",
        (u["tenant"], person, row["role"]),
    )
    db.execute(
        "DELETE FROM memberships WHERE tenant=? AND user_id=?", (u["tenant"], person)
    )
    _revoke_sessions(db, u["tenant"], person)
    audit(db, u, "member.revoke", person)
    return {"ok": True}


def _snapshot_marker(alias, *, tenant_scoped=False):
    # If an import loses metadata, its original link still rules out local
    # access. Legacy local samples may legitimately have just a target binding.
    assert alias in ("s", "samples")
    tenant = ":tenant" if tenant_scoped else f"{alias}.tenant"
    linked = f"""EXISTS (SELECT 1 FROM cap_links origin_link
                         WHERE origin_link.tenant={tenant} AND origin_link.sample={alias}.id)"""
    if tenant_scoped:
        # The tenant's link check is shared by every row in the summary scan.
        linked = f"""CASE WHEN EXISTS (SELECT 1 FROM cap_links WHERE tenant=:tenant)
                    THEN {linked} ELSE 0 END"""
    return f"""(json_type({alias}.meta,'$.snapshot_id') IS NOT NULL
        OR json_type({alias}.meta,'$.claim_source') IS NOT NULL
        OR json_type({alias}.meta,'$.target_instance_id') IS NOT NULL
        OR {linked})"""


def trace_allowed_sql(alias, *, tenant_scoped=False):
    """Apply the same current source and exact request link to every full read."""
    assert alias in ("s", "samples")
    tenant = ":tenant" if tenant_scoped else f"{alias}.tenant"
    return f"""EXISTS (SELECT 1 FROM tenants auth
        WHERE auth.id={tenant} AND auth.mode='full')
    AND CASE WHEN {_snapshot_marker(alias, tenant_scoped=tenant_scoped)} THEN
        {alias}.meta ->> '$.source_mode' IS 'full'
        AND fdg_snapshot_scope({alias}.meta, {alias}.trace) AND EXISTS (
            SELECT 1 FROM cap_imports batch
            JOIN targets target ON target.tenant=batch.tenant AND target.id=batch.target
            JOIN cap_links link ON link.tenant=batch.tenant AND link.batch=batch.id
                AND link.request_id={alias}.meta ->> '$.request_id' AND link.sample={alias}.id
            WHERE batch.tenant={tenant} AND batch.id={alias}.meta ->> '$.snapshot_id'
                AND batch.target={alias}.meta ->> '$.target_id'
                AND (json_type({alias}.meta,'$.target_instance_id') IS NULL
                     OR {alias}.meta ->> '$.target_instance_id' IS batch.target)
                AND target.mode='full' AND target.kind!='result'
                AND fdg_snapshot_matches(batch.mapping, target.tenant, target.id,
                    target.kind, target.mode, target.config, target.created_at))
    ELSE coalesce({alias}.meta ->> '$.source_mode','full')='full'
        AND ({alias}.meta ->> '$.target_id' IS NULL OR EXISTS (
            SELECT 1 FROM targets local_target WHERE local_target.tenant={tenant}
              AND local_target.id={alias}.meta ->> '$.target_id' AND local_target.mode='full'))
    END"""


TRACE_ALLOWED = trace_allowed_sql("samples")
# The same projection applies before dashboard counts, report limits and
# closure receipts. Changing a target can hide full reports without deleting them.
VISIBLE_EVALUATION = f"""(json_extract(evaluations.report,'$.mode')='io' OR EXISTS (
    SELECT 1 FROM samples WHERE samples.tenant=evaluations.tenant
    AND samples.id=evaluations.sample_id AND {TRACE_ALLOWED}))"""

# Aggregate report versions in the covering index before checking the current
# evidence once per sample. A downgrade still hides every non-IO revision.
EVALUATION_COUNT = f"""SELECT coalesce(sum(
    CASE WHEN e.total=e.io OR ({TRACE_ALLOWED}) THEN e.total ELSE e.io END),0)
    FROM (SELECT sample_id,count(*) AS total,
                 count(*) FILTER (WHERE {IO_REPORT}) AS io
          FROM evaluations WHERE tenant=:tenant GROUP BY sample_id) e
    CROSS JOIN samples
    WHERE samples.tenant=:tenant AND samples.id=e.sample_id AND {visible_family_sql("samples")}"""


def _known_sql(trace_allowed):
    return f"""({trace_allowed}) AND coalesce(json_extract(meta,'$.status'),'UNKNOWN') IN ('PENDING','CONFIRMED','REJECTED')
    AND coalesce(json_extract(meta,'$.complete'),1)
    AND CASE WHEN json_extract(meta,'$.snapshot_id') IS NULL THEN 1
             ELSE {snapshot_quality_sql("samples")}=2 END"""


KNOWN = _known_sql(TRACE_ALLOWED)
FILTERS = {
    "all": "1",
    "priority": "score>=80",
    "known": KNOWN,
    "missing": f"NOT ({KNOWN})",
    "long": "turns>=50",
}


def require_model_access(u):
    require(u, "fde")
    if u["mode"] != "full" or u.get("is_agent"):
        raise HTTPException(403, "仅完整接入的 FDE 可查看业务建模草稿及系统归属。")


def snapshot_binding_sql(alias):
    """Check the installation recorded at import. IO may originate on a full target."""
    assert alias in ("s", "samples")
    return f"""CASE {alias}.meta ->> '$.source_mode'
        WHEN 'full' THEN t.mode='full' AND fdg_snapshot_matches(b.mapping, t.tenant, t.id,
            t.kind, t.mode, t.config, t.created_at)
        WHEN 'io' THEN {alias}.trace='{{}}' AND (
            fdg_snapshot_matches(b.mapping, t.tenant, t.id, t.kind, 'io', t.config, t.created_at)
            OR fdg_snapshot_matches(b.mapping, t.tenant, t.id, t.kind, 'full', t.config, t.created_at))
        ELSE 0 END"""


def _target_bucket(tenant, ident, kind, config, created):
    # An opaque installation key. A rename leaves old links intact, a reinstall does not.
    return "t_" + digest(
        dump(["sample-target-v1", tenant, ident, kind, config, created])
    )


TARGET_KEY = "fdg_group_target(t.tenant,t.id,t.kind,t.config,t.created_at)"


def _target_binding_sql(projection):
    # Both projections are static. Keep installation and sample membership identical.
    return f"""SELECT {projection} FROM cap_imports b
    JOIN targets t ON t.tenant=b.tenant AND t.id=b.target AND t.kind!='result'
    JOIN cap_links l ON l.tenant=b.tenant AND l.batch=b.id
      AND l.request_id=samples.meta ->> '$.request_id' AND l.sample=samples.id
    WHERE b.tenant=samples.tenant AND b.id=samples.meta ->> '$.snapshot_id'
      AND b.target=samples.meta ->> '$.target_id'
      AND (json_type(samples.meta,'$.target_instance_id') IS NULL
           OR samples.meta ->> '$.target_instance_id' IS b.target)
      AND NOT EXISTS (SELECT 1 FROM cap_result_checks r
          WHERE r.tenant=samples.tenant AND r.sample=samples.id)
      AND ({snapshot_binding_sql("samples")})"""


TARGET_BINDING = _target_binding_sql(TARGET_KEY)
ENV_BINDING = _target_binding_sql(
    f"json_array({TARGET_KEY}, t.name, samples.meta ->> '$.environment')"
)


def _environment_bucket(context):
    if context is None:
        return "unknown"
    target, _, environment = load(context)
    return "e_" + digest(dump(["sample-environment-v1", target, environment]))


# One definition for the group, its numerator and its paginated detail.
# Origin remains anonymous. Only separately authorized system and environment axes resolve names.
SampleDimension = Literal[
    "origin", "month", "revision", "contract", "target", "environment"
]

# A version number is only meaningful inside its original project. Never infer
# either from a current project, a display name or a mutable sample revision.
VOICE_MARKER = """(json_extract(meta,'$.voice_call_id') IS NOT NULL
    OR json_extract(meta,'$.voice_project_id') IS NOT NULL
    OR json_extract(meta,'$.voice_contract_version') IS NOT NULL
    OR coalesce(json_extract(meta,'$.score_source'),'')='voice_import_default')"""
VOICE_BINDING = """SELECT c.project_id || ':' || c.contract_version
    FROM voice_calls c JOIN voice_contracts v
      ON v.tenant=c.tenant AND v.project_id=c.project_id AND v.version=c.contract_version
    WHERE c.tenant=samples.tenant AND c.sample_id=samples.id
      AND c.id=json_extract(samples.meta,'$.voice_call_id')
      AND c.project_id=json_extract(samples.meta,'$.voice_project_id')
      AND json_type(samples.meta,'$.voice_contract_version')='integer'
      AND c.contract_version=json_extract(samples.meta,'$.voice_contract_version')
      AND c.contract_version BETWEEN 1 AND 2147483647"""

# A missing declaration on a verified import is distinct from an unverified origin.
ENV_CONTEXT = f"""CASE WHEN NOT {VOICE_MARKER} AND fdg_snapshot_scope(samples.meta,samples.trace)
    THEN ({ENV_BINDING}) END"""

SAMPLE_GROUPS = {
    "environment": f"fdg_group_environment({ENV_CONTEXT})",
    "target": f"""CASE WHEN {VOICE_MARKER} THEN 'unknown'
        ELSE coalesce(({TARGET_BINDING}),'unknown') END""",
    "contract": f"""CASE WHEN {VOICE_MARKER}
        THEN coalesce(({VOICE_BINDING}),'unknown') ELSE 'nonvoice' END""",
    "origin": f"""CASE
        WHEN {VOICE_MARKER} THEN 'voice'
        WHEN json_extract(meta,'$.target_id') IS NOT NULL
          OR {_snapshot_marker("samples")} THEN 'import'
        ELSE 'local' END""",
    "month": "fdg_utc_month(created_at)",
    "revision": """CASE WHEN typeof(revision)='integer' AND revision>0
                     THEN cast(revision AS TEXT) ELSE 'unknown' END""",
}
BUCKET_PATTERNS = {
    "environment": r"e_[0-9a-f]{64}|unknown",
    "target": r"t_[0-9a-f]{64}|unknown",
    "origin": r"voice|import|local",
    "contract": r"nonvoice|unknown|vp_[A-Za-z0-9_-]{20}:[1-9][0-9]{0,9}",
    "month": r"[0-9]{4}-(?:0[1-9]|1[0-2])|unknown",
    "revision": r"[1-9][0-9]{0,18}|unknown",
}


def _sample_counts(known):
    return f"""count(*) AS samples, count(*) FILTER (WHERE {known}) AS known,
                   count(*) FILTER (WHERE {FILTERS["priority"]}) AS ready"""


SAMPLE_COUNTS = _sample_counts(KNOWN)
# VISIBLE_SAMPLES binds the same tenant for the entire summary scan.
SUMMARY_COUNTS = _sample_counts(
    _known_sql(trace_allowed_sql("samples", tenant_scoped=True))
)


def _voice_tables(db):
    return (
        db.execute(
            """SELECT count(*) FROM sqlite_master
           WHERE type='table' AND name IN ('voice_calls','voice_contracts')"""
        ).fetchone()[0]
        == 2
    )


# SQLite also accepts Julian days, time-only values and "now", normalizes
# invalid days, and rounds sub-millisecond values across month boundaries.
_INGESTED_AT = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(?:[T ][0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]+)?)?"
    r"(?:Z|[+-](?:[01][0-9]|2[0-3]):?[0-5][0-9])?)?"
)


def _utc_month(value):
    if not isinstance(value, str) or not _INGESTED_AT.fullmatch(value):
        return "unknown"
    try:
        moment = datetime.fromisoformat(value)
        # Preserve the UTC convention of historical dates without a zone.
        if moment.tzinfo is not None:
            moment = moment.astimezone(timezone.utc)
        return moment.date().isoformat()[:7]
    except (ValueError, OverflowError):
        return "unknown"


def _group_expression(db, dimension):
    if dimension == "month":
        db.create_function("fdg_utc_month", 1, _utc_month, deterministic=True)
    if dimension == "environment":
        db.create_function(
            "fdg_group_environment", 1, _environment_bucket, deterministic=True
        )
    if dimension in ("target", "environment"):
        db.create_function("fdg_group_target", 5, _target_bucket, deterministic=True)
    if dimension == "contract" and not _voice_tables(db):
        raise HTTPException(503, "语音合同暂不可用，请检查语音模块。")
    return SAMPLE_GROUPS[dimension]


@router.get("/dashboard/sample-groups")
def sample_groups(dimension: SampleDimension, u=U, db=DB):
    require(u, "fde")
    if dimension in ("target", "environment"):
        require_model_access(u)
    expression = _group_expression(db, dimension)
    if dimension == "environment":
        # Aggregate the validated context in one read, emit only its opaque key and labels.
        expression = ENV_CONTEXT
    grouped = f"""SELECT {expression} AS bucket, {SAMPLE_COUNTS}
            FROM samples WHERE {VISIBLE_SAMPLES} GROUP BY bucket"""
    params = {"tenant": u["tenant"]}
    if dimension == "environment":
        records = rows(
            db, f"{grouped} ORDER BY bucket IS NULL, samples DESC, bucket", params
        )
        for row in records:
            context = row["bucket"]
            row["bucket"] = _environment_bucket(context)
            if context is not None:
                _, name, environment = load(context)
                row.update(target_name=redact(name), environment=environment)
        return records
    if dimension == "target":
        records = rows(
            db,
            f"""WITH grouped AS ({grouped})
            SELECT grouped.*, t.name AS target_name FROM grouped
            LEFT JOIN targets t ON t.tenant=:tenant AND {TARGET_KEY}=grouped.bucket
            ORDER BY grouped.bucket='unknown', grouped.samples DESC, grouped.bucket""",
            params,
        )
        for row in records:
            name = row.pop("target_name")
            if name is not None:
                row["target_name"] = redact(name)
        return records
    if dimension == "contract":
        # Only fetch the name and number for exact versions in the visible groups.
        records = rows(
            db,
            f"""WITH grouped AS ({grouped})
            SELECT grouped.*, v.name AS project_name, v.contract_no
            FROM grouped LEFT JOIN voice_contracts v
              ON v.tenant=:tenant AND v.project_id=substr(bucket,1,instr(bucket,':')-1)
              AND v.version=substr(bucket,instr(bucket,':')+1)
            ORDER BY v.project_id IS NULL,v.name,v.project_id,v.version DESC,bucket""",
            params,
        )
        return [{k: v for k, v in item.items() if v is not None} for item in records]
    order = "CAST(bucket AS INTEGER) DESC" if dimension == "revision" else "bucket DESC"
    return rows(db, f"{grouped} ORDER BY bucket='unknown', {order}", params)


def literal_pattern(q: str) -> str:
    phrase = q.strip().replace("!", "!!").replace("%", "!%").replace("_", "!_")
    return f"%{phrase}%"


def _trace_allowed(db, tenant, sid):
    return (
        db.execute(
            f"SELECT 1 FROM samples WHERE tenant=? AND id=? AND {TRACE_ALLOWED}",
            (tenant, sid),
        ).fetchone()
        is not None
    )


def _project_visible_sample(db, u, data):
    allowed, known = db.execute(
        f"SELECT ({TRACE_ALLOWED}), ({KNOWN}) FROM samples WHERE tenant=? AND id=?",
        (u["tenant"], data["id"]),
    ).fetchone()
    full = u["mode"] == "full" and bool(allowed)
    _project_sample(data, full, known)
    return full


def _project_sample(data, full, known):
    if full:
        meta = data["meta"]
        if (
            meta.get("snapshot_id")
            and not known
            and meta.get("status") in ("PENDING", "CONFIRMED", "REJECTED")
        ):
            meta.update(
                status="UNKNOWN",
                eligible=False,
                evidence_quality="unknown",
                false_claim=None,
                reason="目标回复、上下文或来源回执未通过核对",
            )
        return data
    # Flat imports store a generated verdict tag. A hidden receipt must not
    # leave that verdict visible in the list, detail or tag search.
    if data.get("tags", [])[:1] == ["文件导入"]:
        data["tags"] = [tag for tag in data["tags"] if tag not in ("误报", "可核验")]
    meta = data["meta"]
    for key in (
        "reason",
        "outcome",
        "observed",
        "false_claim",
        "evidence_quality",
        "target_instance_id",
        "targetInstanceId",
        "目标实例编号",
        "environment",
        "env",
        "环境",
    ):
        meta.pop(key, None)
    meta.update(source_mode="io", status="UNKNOWN", eligible=False)
    if "chat" in data:
        data["chat"] = [
            item for item in data["chat"] if item["role"] in ("user", "assistant")
        ]
        data["trace"] = {}
    return data


def scope_rows(
    db,
    t,
    *,
    limit=None,
    offset=0,
    q="",
    kind="all",
    dimension=None,
    bucket=None,
    total_response=None,
):
    where = f"{VISIBLE_SAMPLES} AND {FILTERS[kind]}"
    params = {
        "tenant": t,
        "limit": limit if limit is not None else -1,
        "offset": offset,
    }
    if dimension is not None or bucket is not None:
        if (
            dimension is None
            or not bucket
            or not re.fullmatch(BUCKET_PATTERNS[dimension], bucket)
            or (
                dimension == "contract"
                and ":" in bucket
                and int(bucket.split(":")[1]) >= 2**31
            )
        ):
            raise HTTPException(422, "请选择有效的样本分组。")
        where += f" AND ({_group_expression(db, dimension)})=:bucket"
        params["bucket"] = bucket
    if q.strip():
        params["text"] = literal_pattern(q)
        where += f""" AND (id LIKE :text ESCAPE '!' OR title LIKE :text ESCAPE '!'
                       OR EXISTS (SELECT 1 FROM json_each(tags) WHERE value LIKE :text ESCAPE '!'
                           AND (value NOT IN ('误报','可核验') OR tags ->> 0 IS NOT '文件导入'
                                OR ({TRACE_ALLOWED}))))"""
    if total_response is not None:
        total = db.execute(
            f"SELECT count(*) FROM samples WHERE {where}", params
        ).fetchone()[0]
        total_response.headers["X-Total-Count"] = str(total)
    records = db.execute(
        f"""SELECT id,title,turns,score,uncertainty,tags,revision,meta,created_at,
            ({TRACE_ALLOWED}) AS trace_allowed, ({KNOWN}) AS reply_known FROM samples
            WHERE {where} ORDER BY score DESC,id LIMIT :limit OFFSET :offset""",
        params,
    )
    items = []
    for row in records:
        data = sample_dict(row)
        full = data.pop("trace_allowed")
        items.append(_project_sample(data, full, data.pop("reply_known")))
    return items


# Keep the optional histograms in the same visible-row scan as the headline
# counts. The six dashboard previews are sorted by priority and are not a sample.
DISTRIBUTION_COUNTS = """
    , json_array(
        count(*) FILTER (WHERE score<50),
        count(*) FILTER (WHERE score>=50 AND score<80),
        count(*) FILTER (WHERE score>=80),
        count(*) FILTER (WHERE score IS NULL)
    ) AS priority_bins
    , json_array(
        count(*) FILTER (WHERE turns=1),
        count(*) FILTER (WHERE turns BETWEEN 2 AND 3),
        count(*) FILTER (WHERE turns BETWEEN 4 AND 6),
        count(*) FILTER (WHERE turns>=7),
        count(*) FILTER (WHERE turns IS NULL OR turns<=0)
    ) AS turn_bins
"""


def _sample_totals(db, t, with_distributions):
    return db.execute(
        f"""SELECT {SUMMARY_COUNTS}
                   {DISTRIBUTION_COUNTS if with_distributions else ""}
            FROM samples WHERE {VISIBLE_SAMPLES}""",
        {"tenant": t},
    ).fetchone()


def _dashboard_totals(db, state, tenant, mode, stamp):
    # The version comes from the authorized tenant query in this same read
    # transaction. Never reuse a result across database snapshots with different
    # evidence. sqlite3.Row contains only counts and immutable JSON strings.
    if stamp is None:
        return _sample_totals(db, tenant, True)
    cache = state.dashboard_totals
    version = (mode, stamp)
    with state.dashboard_totals_lock:
        entry = cache.get(tenant)
        if entry and entry[0] == version:
            cache.move_to_end(tenant)
            return entry[1]
    # Never lock across SQL. A racing miss can cause a rescan, but cannot
    # publish its counts under the version of a different snapshot.
    totals = _sample_totals(db, tenant, True)
    with state.dashboard_totals_lock:
        cache[tenant] = (version, totals)
        cache.move_to_end(tenant)
        if len(cache) > 256:
            cache.popitem(last=False)
    return totals


def stats(db, t, modules, *, with_distributions=False, totals=None):
    def count(sql):
        scoped = sql.replace("tenant=?", "tenant=:tenant") + " AND " + VISIBLE_RESOURCE
        return db.execute(scoped, {"tenant": t}).fetchone()[0]

    if totals is None:
        totals = _sample_totals(db, t, with_distributions)
    case_counts = db.execute(
        f"""SELECT count(*) AS cases_total, count(*) FILTER (WHERE state!='closed') AS open
            FROM cases WHERE tenant=:tenant AND {VISIBLE_RESOURCE}""",
        {"tenant": t},
    ).fetchone()
    res = {
        **dict(totals),
        "open": case_counts["open"],
        "gold": count("SELECT count(DISTINCT sample_id) FROM gold WHERE tenant=?"),
        "evaluations": db.execute(EVALUATION_COUNT, {"tenant": t}).fetchone()[0],
        "feedback": count("SELECT count(*) FROM feedback WHERE tenant=?"),
    }
    # The delegated summary.read tool retains its original field set.
    if with_distributions:
        res["cases_total"] = case_counts["cases_total"]
        res["distributions"] = {
            "priority": load(res.pop("priority_bins")),
            "turns": load(res.pop("turn_bins")),
        }
    for mod in modules.values():
        if with_distributions and hasattr(mod, "dashboard_summary"):
            res.update(mod.dashboard_summary(db, t))
        elif hasattr(mod, "summary"):
            res.update(mod.summary(db, t))
    return res


def event_list(db, t, limit=100):
    return rows(
        db,
        "SELECT id,action,role,resource,created_at FROM events WHERE tenant=? ORDER BY id DESC LIMIT ?",
        (t, limit),
    )


def _read_dashboard(batch):
    """Authenticate each caller in a single WAL snapshot. Never mutate a waiter."""
    output = []
    users = {}
    tenants = {}
    with request_transaction(batch[0], False) as db:
        for original in batch:
            # The caller may be cancelled while the worker is still finishing.
            request = Request(dict(original.scope, state={}))
            try:
                user = actor(request, db)
                require(user, "fde")
                identity = user["tenant"], user["id"]
                if identity not in users:
                    data = _dashboard_data(request, user, db, tenants)
                    users[identity] = JSONResponse(data).body
                payload = users[identity]
            except Exception as exc:
                # A bad personal projection must not fail another reader. If
                # SQLite itself ended the transaction, stop using the snapshot.
                if not db.in_transaction:
                    raise
                payload = exc.with_traceback(None)
            output.append((payload, getattr(request.state, "view_key", None)))
    return output


@router.get("/dashboard", dependencies=[Depends(pooled_read)])
async def dashboard(request: Request):
    state = request.app.state
    # The header only schedules reads. Every lookup uses the authenticated user.
    key = asyncio.get_running_loop(), request.headers.get("x-tenant")
    groups = state.dashboard_requests
    if key not in groups:
        groups[key] = (asyncio.Lock(), {})
    lock, pending = groups[key]
    pending[request] = None
    try:
        async with lock:
            if pending[request] is None:
                async with state.read_limit():
                    # Seal the batch BEFORE authentication and the WAL read.
                    # Later arrivals take their own snapshot, even if a previous
                    # response has not been sent yet. No timed response cache.
                    waiting = (r for r, value in pending.items() if value is None)
                    # Under sustained writes a large wave of completed reads
                    # can refill the single-writer queue faster than it drains.
                    # Keep reads independent of the writer, but use smaller
                    # batches while it has a backlog.
                    backlog = state.write_limit().statistics().tasks_waiting
                    batch = tuple(islice(waiting, 4 if backlog >= 8 else 32))
                    results = await to_thread.run_sync(_read_dashboard, batch)
                    for item, result in zip(batch, results, strict=True):
                        if item in pending:
                            pending[item] = result
            payload, request.state.view_key = pending[request]
            if isinstance(payload, Exception):
                raise payload
            return Response(payload, media_type="application/json")
    finally:
        del pending[request]
        if not pending:
            del groups[key]


def _dashboard_data(request, u, db, shared):
    t = u["tenant"]
    tenants = rows(
        db,
        """SELECT t.id,t.name,t.mode,t.industry,v.stamp FROM tenants t
           JOIN memberships m ON t.id=m.tenant
           LEFT JOIN dashboard_sample_versions v ON v.tenant=t.id
           WHERE m.user_id=? AND m.role='fde' ORDER BY t.created_at""",
        (u["id"],),
    )
    for item in tenants:
        tenant = item["id"]
        stamp = item.pop("stamp")
        if tenant not in shared:
            totals = _dashboard_totals(
                db, request.app.state, tenant, item["mode"], stamp
            )
            shared[tenant] = jsonable_encoder(
                stats(
                    db,
                    tenant,
                    request.app.state.modules,
                    with_distributions=True,
                    totals=totals,
                )
            )
        item.update(shared[tenant])
    if ("preview", t) not in shared:
        shared["preview", t] = jsonable_encoder(_dashboard_preview(db, t))
    reviews = request.app.state.modules.get("reviews")
    return dict(
        portfolio=tenants,
        review_work=jsonable_encoder(reviews.creator_work(db, t, u["id"]))
        if reviews
        else None,
        **shared["preview", t],
        guides=jsonable_encoder(
            rows(
                db, "SELECT step FROM guides WHERE tenant=? AND user_id=?", (t, u["id"])
            )
        ),
    )


def _dashboard_preview(db, t):
    by_day = rows(
        db,
        "SELECT substr(created_at,1,10) AS day,count(*) AS total FROM events WHERE tenant=? AND created_at>=? GROUP BY day ORDER BY day",
        (t, (datetime.now(timezone.utc) - timedelta(days=7)).isoformat()),
    )
    cases = rows(
        db,
        f"SELECT * FROM cases WHERE tenant=:tenant AND state<>'closed' AND {VISIBLE_RESOURCE} ORDER BY updated_at DESC LIMIT 6",
        {"tenant": t},
    )
    return dict(
        events=event_list(db, t, 7),
        trend=by_day,
        cases=cases,
        samples=scope_rows(db, t, limit=6),
    )


@router.get("/audit")
def audit_log(
    q: str = Query("", max_length=100),
    before: int | None = Query(None, ge=0, le=2**63 - 1),
    through: int | None = Query(None, ge=0, le=2**63 - 1),
    with_cursor: bool = False,
    u=U,
    db=DB,
):
    require(u, "auditor", "fde", "admin")
    # IDs are append-only. Keep the first result as a ceiling even when the
    # operator returns to page one after other users have added more events.
    ceiling = through if through is not None else 2**63 - 1
    if before is not None:
        ceiling = min(ceiling, before - 1)
    match = q.strip()
    records = rows(
        db,
        """SELECT id,actor,role,action,resource,created_at FROM events
            WHERE tenant=? AND id<=?
              AND (instr(lower(action),lower(?)) OR instr(lower(resource),lower(?))
                   OR instr(lower(role),lower(?)) OR instr(lower(actor),lower(?)))
            ORDER BY id DESC LIMIT ?""",
        (u["tenant"], ceiling, match, match, match, match, 101 if with_cursor else 100),
    )
    if not with_cursor:
        return records
    items = records[:100]
    # Keep the audit facts, but only offer a shortcut when the current operator
    # can still open that exact case. Never include its title, note or sample.
    case_ids = [e["resource"] for e in items if (e["action"] or "").startswith("case.")]
    if case_ids and u["role"] == "fde":
        visible = {
            r[0]
            for r in db.execute(
                f"""SELECT id FROM cases WHERE tenant=:tenant AND {VISIBLE_RESOURCE}
                    AND id IN (SELECT value FROM json_each(:ids))""",
                {"tenant": u["tenant"], "ids": dump(case_ids)},
            )
        }
        for event in items:
            if (event["action"] or "").startswith("case.") and event[
                "resource"
            ] in visible:
                event["case_id"] = event["resource"]
    # Use decimal strings for cursors so browser numbers cannot round 64-bit IDs.
    if through is None:
        through = records[0]["id"] if records else 0
    return {
        "items": items,
        "through": str(through),
        "next_before": str(records[99]["id"]) if len(records) > 100 else None,
    }


@router.get("/samples")
def samples(
    response: Response,
    q: str = Query("", max_length=100),
    kind: Literal["all", "priority", "missing", "known", "long"] = Query(
        "all", alias="filter"
    ),
    dimension: SampleDimension | None = None,
    bucket: str | None = Query(None, min_length=1, max_length=66),
    limit: int | None = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0, le=2**63 - 1),
    include_total: bool = False,
    u=U,
    db=DB,
):
    require(u, "fde")
    if dimension in ("target", "environment"):
        require_model_access(u)
    return scope_rows(
        db,
        u["tenant"],
        limit=limit,
        offset=offset,
        q=q,
        kind=kind,
        dimension=dimension,
        bucket=bucket,
        total_response=response if include_total else None,
    )


@router.get("/samples/{sid}")
def details(sid: str, u=U, db=DB):
    require(u, "fde")
    t = u["tenant"]
    data = visible_sample(db, t, sid)
    full = _project_visible_sample(db, u, data)
    meta = data["meta"]
    if (
        any(
            k in meta
            for k in ("voice_call_id", "voice_project_id", "voice_contract_version")
        )
        or meta.get("score_source") == "voice_import_default"
    ):
        if (
            not _voice_tables(db)
            or not db.execute(
                f"""SELECT 1 FROM samples WHERE tenant=? AND id=? AND EXISTS ({VOICE_BINDING})""",
                (t, sid),
            ).fetchone()
        ):
            for field in (
                "voice_call_id",
                "voice_project_id",
                "voice_contract_version",
            ):
                meta.pop(field, None)
            meta["voice_binding_missing"] = True
    gs = rows(
        db,
        "SELECT * FROM gold WHERE tenant=? AND sample_id=? ORDER BY revision DESC",
        (t, sid),
    )
    for g in gs:
        g["expectation"] = load(g["expectation"], {})
        g["evidence"] = load(g["evidence"], [])
    past = rows(
        db,
        "SELECT id,revision,gold_version,report,created_at FROM evaluations WHERE tenant=? AND sample_id=? AND (? OR json_extract(report,'$.mode')='io') ORDER BY rowid DESC LIMIT 25",
        (t, sid, full),
    )
    for run in past:
        run["report"] = load(run["report"])
    return {"sample": data, "gold": gs, "history": past}


class Judge(Body):
    gold_version: int = Field(ge=1)
    sample_revision: int = Field(ge=1)
    mode: Literal["full", "io"] = "full"
    fields: list[str] | None = Field(None, min_length=1, max_length=64)
    operation_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,120}$")


class IssueRef(Body):
    id: str = Field(min_length=1, max_length=100)
    version: int = Field(ge=1)


class EvaluationRequest(Judge):
    # Case work is a staff action. Delegated evaluation keeps the Judge contract.
    issue: IssueRef | None = None
    preview_digest: str | None = Field(None, pattern=r"^[0-9a-f]{64}$")


def require_evaluation_access(db, u, sid, mode):
    """Always validate live access before reading a stored operation result."""
    if mode == "full" and (
        u["mode"] != "full" or not _trace_allowed(db, u["tenant"], sid)
    ):
        raise HTTPException(403, "无权使用内部轨迹。")


def evaluate(db, u, sid: str, body: Judge):
    t = u["tenant"]
    s = visible_sample(db, t, sid)
    if s["revision"] != body.sample_revision:
        raise HTTPException(409, "样本已更新，请重新核对。")
    require_evaluation_access(db, u, sid, body.mode)
    if isinstance(body, EvaluationRequest) and body.issue:
        current = db.execute(
            """SELECT 1 FROM cases WHERE tenant=? AND id=? AND version=?
               AND sample_id=? AND state!='closed'""",
            (t, body.issue.id, body.issue.version, sid),
        ).fetchone()
        if not current:
            raise HTTPException(409, "原问题单已变化，请返回原问题单核对后重新复验。")
        latest = db.execute(
            "SELECT max(revision) FROM gold WHERE tenant=? AND sample_id=?", (t, sid)
        ).fetchone()[0]
        if latest != body.gold_version:
            raise HTTPException(409, "复验须使用最新冻结金标，请刷新后核对。")
    g = db.execute(
        "SELECT * FROM gold WHERE tenant=? AND sample_id=? AND revision=?",
        (t, sid, body.gold_version),
    ).fetchone()
    if not g:
        raise HTTPException(404, "找不到该版本的冻结金标。")
    from .reviews import require_current_gold

    require_current_gold(db, s, g)
    exp = load(g["expectation"], {})
    if not exp or not isinstance(exp, dict):
        raise HTTPException(409, "本题没有可执行的期望字段。")
    original_fields = list(exp)
    if body.fields is not None:
        if (
            len(set(body.fields)) != len(body.fields)
            or not set(body.fields) <= exp.keys()
        ):
            raise HTTPException(
                422, "请选择当前冻结金标中的字段，同一字段只能计入一次。"
            )
        exp = {k: v for k, v in exp.items() if k in body.fields}
    checkpoints = s["trace"].get("checkpoints", []) + s["meta"].get("observations", [])
    groups: dict[tuple[int, str], dict] = {}
    for checkpoint in s["meta"].get("planned", []):
        groups[(checkpoint["turn"], checkpoint["stage"])] = {}
    for point in checkpoints:
        key = (point["turn"], point.get("stage", "对外回复"))
        fields = groups.setdefault(key, {})
        if (point.get("visible") or body.mode == "full") and point["field"] in exp:
            fields[point["field"]] = point.get("actual")
    if not groups:
        observed = s["meta"].get("observed", {})
        if "预期回复" in exp and s["meta"].get("response"):
            observed = {"预期回复": s["meta"]["response"]}
        if (
            "业务状态" in exp
            and s["meta"].get("status") in ("PENDING", "REJECTED", "CONFIRMED")
            and body.mode == "full"
        ):
            observed = {
                "业务状态": {
                    "PENDING": "待确认",
                    "REJECTED": "已拒绝",
                    "CONFIRMED": "已确认",
                }[s["meta"]["status"]]
            }
        groups[(s["meta"].get("cutoff", 1), "目标回复")] = (
            observed if isinstance(observed, dict) else {}
        )
    from .trajectory import matches
    from .quality import current_rules

    checks = []
    rules = current_rules(db, t, exp.keys())
    selected = {
        k: {
            "method": rules.get(k, {}).get("method", "exact"),
            "revision": rules.get(k, {}).get("revision", 0),
        }
        for k in exp
    }
    for (turn, stage), observed in sorted(groups.items()):
        actual = {k: observed.get(k) for k in exp}
        unknown = any(v is None for v in actual.values()) or not s["meta"].get(
            "complete", True
        )
        try:
            mismatch = any(
                v is not None and not matches(v, exp[k], selected[k]["method"])
                for k, v in actual.items()
            )
            result = (
                "fail"
                if mismatch and s["meta"].get("complete", True)
                else "unknown"
                if unknown
                else "pass"
            )
        except (ValueError, TypeError, RuntimeError, ArithmeticError):
            # The frozen population stays intact when an individual comparator fails.
            result = "error"
        checks.append(
            dict(turn=turn, stage=stage, expected=exp, actual=actual, result=result)
        )
    report = dict(
        checks=checks,
        **totals(checks),
        partial=len(exp) != len(original_fields),
        fields=list(exp),
        mode=body.mode,
        comparator="field-rules@1",
        rules=selected,
        gold=g["revision"],
    )
    return report, g


@router.post("/samples/{sid}/evaluations/{eid}/recompute")
def recompute_evaluation(sid: str, eid: str, u=U, db=DB):
    """Recheck the original basis without adding a run, receipt or case evidence."""
    require(u, "fde")
    sample = visible_sample(db, u["tenant"], sid)
    row = db.execute(
        """SELECT revision,gold_id,gold_version,report FROM evaluations
           WHERE tenant=? AND sample_id=? AND id=?""",
        (u["tenant"], sid, eid),
    ).fetchone()
    if not row:
        raise HTTPException(404, "未找到该样本的历史评测。")
    old = load(row["report"])
    if not isinstance(old, dict):
        raise HTTPException(409, "历史报告不完整，无法按原条件复算。")
    require_evaluation_access(db, u, sid, old.get("mode", "full"))
    mismatch = HTTPException(
        409, "样本、金标、判定规则或证据已变化，无法按原条件复算。请核对后另行评测。"
    )
    if row["revision"] != sample["revision"] or old.get("gold") != row["gold_version"]:
        raise mismatch
    try:
        request = Judge(
            sample_revision=row["revision"],
            gold_version=row["gold_version"],
            mode=old["mode"],
            operation_id=None,
            fields=old["fields"] if old["partial"] else None,
        )
    except (KeyError, ValueError):
        raise mismatch from None
    current, gold = evaluate(db, u, sid, request)

    # An unchanged revision alone is insufficient after a legacy data repair.
    # Only the comparison outcomes can change on a like-for-like retry.
    def basis(report):
        return [
            {k: v for k, v in check.items() if k != "result"}
            for check in report["checks"]
        ]

    if (
        gold["id"] != row["gold_id"]
        or any(
            old.get(k) != current[k]
            for k in ("fields", "partial", "rules", "comparator")
        )
        or not isinstance(old.get("checks"), list)
        or not all(isinstance(check, dict) for check in old["checks"])
        or basis(old) != basis(current)
    ):
        raise mismatch
    return {"source_id": eid, "draft": True, "same": old == current, "report": current}


@router.get("/evaluations/compare")
def compare_evaluations(left: str, right: str, u=U, db=DB):
    require(u, "fde")
    for hit in db.execute(
        """SELECT sample_id FROM evaluations WHERE tenant=? AND id IN (?,?)
           AND coalesce(json_extract(report,'$.mode'),'full')<>'io'""",
        (u["tenant"], left, right),
    ):
        visible_sample(db, u["tenant"], hit["sample_id"])
        require_evaluation_access(db, u, hit["sample_id"], "full")
    return paired_reports(db, u["tenant"], left, right)


def _evaluation_preview(u, sid, body, report, gold):
    # Include the effective field rules and evidence, even when scores coincide.
    return digest(
        dump(
            [
                u["tenant"],
                u["id"],
                sid,
                body.sample_revision,
                gold["id"],
                body.issue.model_dump() if body.issue else None,
                report,
            ]
        )
    )


@router.post("/samples/{sid}/evaluate/preview", dependencies=[Depends(pooled_read)])
def preview_evaluation(sid: str, body: EvaluationRequest, u=U, db=DB):
    require(u, "fde")
    report, gold = evaluate(db, u, sid, body)
    return {
        "report": report,
        "draft": True,
        "preview_digest": _evaluation_preview(u, sid, body, report, gold),
    }


def _check_invalid_submission(request, write):
    with request_transaction(request, write) as db:
        actor(request, db)


async def _evaluation_slot(
    request: Request, write=Depends(transaction_slot, scope="function")
):
    # Body validation normally runs after the actor dependency. Preserve the
    # authentication/CSRF error precedence even for malformed submissions.
    try:
        yield write
    except RequestValidationError:
        await to_thread.run_sync(_check_invalid_submission, request, write)
        raise


@router.post("/samples/{sid}/evaluate", name="run_eval")
def submit_evaluation(
    request: Request,
    sid: str,
    body: EvaluationRequest,
    write=Depends(_evaluation_slot, scope="function"),
):
    # Acquire the writer asynchronously, then authenticate, evaluate and commit
    # in a single worker dispatch. Encode before commit to preserve rollback.
    with request_transaction(request, write) as db:
        result = run_eval(sid, body, actor(request, db), db)
        return JSONResponse(jsonable_encoder(result))


def run_eval(sid: str, body: EvaluationRequest, u=U, db=DB):
    require(u, "fde")
    origin = body.issue if isinstance(body, EvaluationRequest) else None
    preview = body.preview_digest if isinstance(body, EvaluationRequest) else None
    if body.operation_id:
        from .assistant_api import once

        visible_sample(db, u["tenant"], sid)
        require_evaluation_access(db, u, sid, body.mode)
        caller = "evaluation:" + u.get("delegate_id", u["id"])
        # Keep the stored operation identity of direct and delegated runs.
        omit = set() if origin else {"issue"}
        if not preview:
            omit.add("preview_digest")
        result = once(
            db,
            {**u, "delegate_id": caller},
            body.operation_id,
            [sid, body.model_dump(exclude=omit)],
            lambda: run_eval(
                sid, body.model_copy(update={"operation_id": None}), u, db
            ),
        )
        return {**result, "operation_id": body.operation_id}
    report, g = evaluate(db, u, sid, body)
    if preview and preview != _evaluation_preview(u, sid, body, report, g):
        raise HTTPException(
            409,
            "判定规则、证据或评测结果已变化，未保存。请重新预览并核对后再运行评测。",
        )
    eid = uid("eval_")
    created_at = now()
    db.execute(
        "INSERT INTO evaluations VALUES(?,?,?,?,?,?,?,?,?)",
        (
            eid,
            u["tenant"],
            sid,
            body.sample_revision,
            g["id"],
            g["revision"],
            dump(report),
            created_at,
            u["id"],
        ),
    )
    proof = {"sample": sid, "gold": g["revision"]}
    if origin:
        proof["issue"] = origin.model_dump()
    audit(db, u, "evaluation.run", eid, proof)
    return dict(id=eid, report=report, created_at=created_at)


class Issue(Body):
    sample_id: str = Field(max_length=90, min_length=1)
    title: str = Field(max_length=90, min_length=2)
    reason: str = Field(max_length=2000, min_length=2)


def create_case(db, u, body, *, owner=None):
    visible_sample(db, u["tenant"], body.sample_id)
    cid = uid("BC_")
    db.execute(
        "INSERT INTO cases VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            u["tenant"],
            cid,
            body.sample_id,
            body.title,
            body.reason,
            "new",
            owner or u["id"],
            1,
            now(),
            now(),
        ),
    )
    db.execute(
        "INSERT INTO case_updates VALUES(?,?,?,?,?,?,?)",
        (u["tenant"], cid, 1, u["id"], body.reason, "new", now()),
    )
    audit(db, u, "case.create", cid, {"sample": body.sample_id})
    return {"id": cid}


class ManualIssue(Issue):
    # Older clients have no operation or revision. Delegates use a separate
    # contract and must not be able to supply a manual operation identifier.
    sample_revision: int | None = Field(None, ge=1)
    operation_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,120}$")


class ReenteredIssue(Issue):
    sample_revision: int = Field(ge=1)


class ManualIssueLookup(Body):
    sample_id: str = Field(min_length=1, max_length=90)
    operation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")
    draft: ReenteredIssue | None = None


def _manual_case_actor(u):
    return {**u, "delegate_id": "case-create:" + u["id"]}


@router.post("/cases")
def issue(body: ManualIssue, u=U, db=DB):
    from .assistant_api import once

    require(u, "fde")
    source = visible_sample(db, u["tenant"], body.sample_id)
    if body.operation_id and body.sample_revision is None:
        raise HTTPException(422, "请指定建单时核对的样本修订。")

    def create():
        if (
            body.sample_revision is not None
            and source["revision"] != body.sample_revision
        ):
            raise HTTPException(409, "样本已更新，请刷新并重新核对后再建单。")
        result = create_case(db, u, body)
        if not body.operation_id:
            return result
        return {
            **result,
            "operation_id": body.operation_id,
            "sample_id": body.sample_id,
            "sample_revision": source["revision"],
        }

    if not body.operation_id:
        return create()
    # A committed operation keeps its original receipt after the source
    # changes. Only a new write must compare against the current revision.
    return once(
        db,
        _manual_case_actor(u),
        body.operation_id,
        body.model_dump(exclude={"operation_id"}),
        create,
    )


@router.post("/cases/creation-receipt")
def manual_case_receipt(body: ManualIssueLookup, u=U, db=DB):
    require(u, "fde")
    visible_sample(db, u["tenant"], body.sample_id)
    saved = db.execute(
        "SELECT result,payload FROM agent_ops WHERE tenant=? AND caller=? AND op=?",
        (u["tenant"], _manual_case_actor(u)["delegate_id"], body.operation_id),
    ).fetchone()
    if not saved:
        return {**body.model_dump(exclude={"draft"}), "id": None}
    result = load(saved["result"])
    if (
        result["sample_id"] != body.sample_id
        or not db.execute(
            "SELECT 1 FROM cases WHERE tenant=? AND id=? AND sample_id=?",
            (u["tenant"], result["id"], body.sample_id),
        ).fetchone()
    ):
        raise HTTPException(404, MISSING)
    # A late completion may belong to the original form, not the text typed
    # after reopening it. Compare the same payload as once(), never echo it.
    if body.draft is not None:
        result["draft_matches"] = saved["payload"] == digest(
            dump(body.draft.model_dump())
        )
    return result


def _case_reports(db, tenant, ids):
    """Order by committed actions, even when clocks collide or run backwards.

    The audit rows are committed with their business writes. A report for a
    different issue on the same sample cannot replace this issue's evidence.
    """
    if not ids:
        return {}
    records = db.execute(
        f"""WITH lifecycle AS (
            SELECT id, resource, action,
                   lag(action) OVER (PARTITION BY resource ORDER BY id) AS prior
            FROM events WHERE tenant=:tenant AND resource IN (SELECT value FROM json_each(:ids))
              AND action IN ('case.create','case.followup','case.diagnosis',
                             'case.verification','case.evidence','case.closed')
        ), boundary AS (
            SELECT resource, max(id) AS seq FROM lifecycle
            WHERE action IN ('case.create','case.followup') OR prior='case.closed'
            GROUP BY resource
        )
        SELECT c.id AS case_id, evaluations.id, evaluations.gold_version,
               evaluations.revision, evaluations.report, evaluations.created_at
        FROM cases c JOIN boundary b ON b.resource=c.id
        JOIN events proof ON proof.id=(
            SELECT a.id FROM evaluations e
            JOIN events a ON a.tenant=e.tenant AND a.resource=e.id AND a.action='evaluation.run'
            JOIN samples s ON s.tenant=e.tenant AND s.id=e.sample_id AND s.revision=e.revision
            WHERE e.tenant=c.tenant AND e.sample_id=c.sample_id AND a.id>b.seq
              AND coalesce(json_extract(a.detail,'$.issue.id'),c.id)=c.id
              AND e.gold_id=(SELECT g.id FROM gold g WHERE g.tenant=c.tenant
                             AND g.sample_id=c.sample_id ORDER BY g.revision DESC LIMIT 1)
            ORDER BY a.id DESC LIMIT 1)
        JOIN evaluations ON evaluations.tenant=c.tenant AND evaluations.id=proof.resource
        WHERE c.tenant=:tenant AND {VISIBLE_EVALUATION}
          -- A generic sample report is ambiguous when multiple cases were
          -- open at the moment of the run. Closing a sibling later cannot
          -- retroactively assign the old report to the remaining case.
          AND (json_extract(proof.detail,'$.issue.id')=c.id OR NOT EXISTS (
              SELECT 1 FROM cases sibling
              WHERE sibling.tenant=c.tenant AND sibling.sample_id=c.sample_id
                AND sibling.id!=c.id AND (
                    SELECT a.action FROM events a
                    WHERE a.tenant=c.tenant AND a.resource=sibling.id AND a.id<proof.id
                      AND a.action IN ('case.create','case.diagnosis','case.closed','case.followup')
                    ORDER BY a.id DESC LIMIT 1
                )!='case.closed'
          ))""",
        {"tenant": tenant, "ids": dump(ids)},
    )
    return {row["case_id"]: dict(row) for row in records}


# History and drill-down must agree on the exact event, issue, source and
# visibility. The latest report may belong to another version or another case.
_CLOSED_REPORT = f"""FROM events a
    JOIN cases c ON c.tenant=a.tenant AND c.id=a.resource
    JOIN case_updates h ON h.tenant=c.tenant AND h.case_id=c.id
      AND h.version=json_extract(a.detail,'$.version') AND h.state='closed' AND h.actor=a.actor
    JOIN evaluations ON evaluations.tenant=c.tenant AND evaluations.sample_id=c.sample_id
      AND evaluations.id=json_extract(a.detail,'$.evaluation_id')
    WHERE a.tenant=:tenant AND a.action='case.closed' AND {VISIBLE_EVALUATION}
      AND EXISTS (SELECT 1 FROM events e WHERE e.tenant=a.tenant
        AND e.action='evaluation.run' AND e.resource=evaluations.id AND e.id<a.id
        AND json_extract(e.detail,'$.sample')=c.sample_id
        AND coalesce(json_extract(e.detail,'$.issue.id'),c.id)=c.id)"""


def _case_receipts(db, tenant, result, histories):
    waiting = [item["id"] for item in result if item["state"] == "verification"]
    reports = _case_reports(db, tenant, waiting)
    for item in result:
        record = reports.get(item["id"])
        item["verification"] = None
        if record:
            report = load(record["report"], {})
            item["verification"] = {
                "id": record["id"],
                "revision": record["revision"],
                "gold_version": record["gold_version"],
                "created_at": record["created_at"],
                "passed": report.get("passed"),
                "total": report.get("total"),
                "partial": report.get("partial", False),
                "mode": report.get("mode"),
            }
    closed = {
        (cid, h["version"]): h
        for cid, history in histories.items()
        for h in history
        if h["state"] == "closed"
    }
    if not closed:
        return
    for row in db.execute(
        f"""SELECT a.resource,h.version,evaluations.id {_CLOSED_REPORT}
            AND a.resource IN (SELECT value FROM json_each(:ids))""",
        {"tenant": tenant, "ids": dump(list(histories))},
    ):
        entry = closed.get((row["resource"], row["version"]))
        if entry:
            entry["evaluation_id"] = row["id"]


# Only an issued receipt, its feedback and the explicit follow-up relation can
# identify a customer case. Link expiry ends customer access, not staff history.
# Older versions audited the customer case change immediately before
# service.feedback inside one BEGIN IMMEDIATE transaction. Use that exact pair
# only for empty legacy event details. Never infer a case from a sample or note.
_SERVICE_RECEIPTS = """
    FROM service_followups f
    JOIN feedback b ON b.tenant=f.tenant AND b.id=f.feedback_id AND b.followup=1
    JOIN cases c ON c.tenant=f.tenant AND c.id=f.case_id AND c.sample_id=b.sample_id
    JOIN service_receipts r ON r.feedback_id=f.feedback_id
    JOIN service_links l ON l.id=r.link AND l.tenant=f.tenant AND l.sample_id=b.sample_id
    JOIN events a ON a.tenant=f.tenant AND a.resource=f.feedback_id
        AND a.actor='visitor' AND a.role='customer' AND a.action='service.feedback'
    LEFT JOIN events old ON a.detail='{}' AND old.id=a.id-1 AND old.tenant=f.tenant
        AND old.resource=f.case_id AND old.actor=a.actor AND old.role=a.role
        AND old.action IN ('case.create','case.followup')
    JOIN case_updates h ON h.tenant=f.tenant AND h.case_id=f.case_id AND h.actor='visitor'
        AND h.version<=c.version AND h.version=CASE
            WHEN old.action='case.create' THEN 1
            WHEN old.action='case.followup' AND json_valid(old.detail)
                THEN json_extract(old.detail,'$.version')
            WHEN json_valid(a.detail) THEN json_extract(a.detail,'$.version') END
    WHERE f.tenant=:tenant AND CASE WHEN json_valid(r.result) THEN
      json_extract(r.result,'$.receipt')=f.feedback_id AND json_type(r.result,'$.followup')='true'
    END AND CASE
        WHEN a.detail='{}' THEN old.id IS NOT NULL
            AND service_legacy_kind(b.effort,b.comment,r.operation,f.separate,r.payload_hash)
        WHEN json_valid(a.detail) THEN json_extract(a.detail,'$.case_id')=f.case_id
            AND json_type(a.detail,'$.separate') IN ('true','false')
            AND json_extract(a.detail,'$.separate')=f.separate
            AND json_type(a.detail,'$.version')='integer'
        END"""


# Staff may still use a verified receipt to investigate a broken history.
# Customers can only be told (or continue) the latest recorded case state.
_CURRENT_SERVICE_CASE = """
    AND EXISTS (SELECT 1 FROM case_updates first WHERE first.tenant=c.tenant
        AND first.case_id=c.id AND first.version=1 AND first.actor='visitor')
    AND (c.version,c.state)=(SELECT latest.version,latest.state FROM case_updates latest
        WHERE latest.tenant=c.tenant AND latest.case_id=c.id ORDER BY latest.version DESC LIMIT 1)"""


def _legacy_kind(effort, comment, operation, separate, fingerprint):
    # The old request digest includes the optional separate flag. If a
    # redaction prevents reconstructing the request, do not guess its kind.
    payload = {"effort": effort, "comment": comment, "followup": True}
    if separate:
        payload["separate"] = True
    payload["operation"] = operation
    return digest(dump(payload)) == fingerprint


def _service_source(db):
    db.create_function("service_legacy_kind", 5, _legacy_kind, deterministic=True)
    return _SERVICE_RECEIPTS


# The stored owner is the last handler, even after a departure. Regranting
# access to the same account does not restore the old assignment or link.
_HANDLER_GRANT = """FROM memberships m JOIN users u ON u.id=m.user_id
    WHERE m.role='fde' AND u.active=1 AND NOT EXISTS (
        SELECT 1 FROM events e WHERE e.tenant=m.tenant AND e.resource=m.user_id
        AND e.action IN ('member.revoke','member.fde_scope','member.assign')
        AND e.id > coalesce({assigned_at},0))"""
_CASE_OWNER_CURRENT = (
    "EXISTS (SELECT 1 "
    + _HANDLER_GRANT.format(
        assigned_at="""(SELECT max(a.id) FROM events a WHERE a.tenant=cases.tenant
            AND a.resource=cases.id AND a.action IN ('case.create','case.followup',
            'case.diagnosis','case.evidence','case.verification','case.closed'))"""
    )
    + " AND m.tenant=cases.tenant AND m.user_id=cases.owner)"
)


@router.get("/cases")
def issues(
    state: Literal["new", "diagnosis", "evidence", "verification", "closed"]
    | None = None,
    q: str = Query("", max_length=100),
    case_id: str | None = Query(None, alias="id", min_length=1, max_length=100),
    handoff: bool = False,
    limit: int | None = Query(None, ge=1, le=500),
    offset: int = Query(0, ge=0, le=2**63 - 1),
    u=U,
    db=DB,
):
    require(u, "fde")
    where = "tenant=:tenant AND " + VISIBLE_RESOURCE
    params = {
        "tenant": u["tenant"],
        "limit": limit if limit is not None else -1,
        "offset": offset,
    }
    if state:
        where += " AND state=:state"
        params["state"] = state
    if case_id:
        where += " AND id=:case_id"
        params["case_id"] = case_id
    # A customer may quote a receipt in another ticket's title. Do not offer
    # that ticket instead of the one registered for this exact receipt.
    source = _service_source(db)
    if q.strip().lower().startswith("fb_"):
        where += f""" AND id IN (SELECT f.case_id {source}
                                    AND f.feedback_id=:receipt)"""
        params["receipt"] = q.strip()
    elif q.strip():
        where += """ AND (id LIKE :text ESCAPE '!' OR title LIKE :text ESCAPE '!'
                            OR sample_id LIKE :text ESCAPE '!')"""
        params["text"] = literal_pattern(q)
    result = rows(
        db,
        f"""SELECT * FROM (
             SELECT cases.*, (state!='closed' AND NOT {_CASE_OWNER_CURRENT}) AS needs_handoff
             FROM cases WHERE {where})
             {"WHERE needs_handoff" if handoff else ""}
             ORDER BY updated_at DESC,id LIMIT :limit OFFSET :offset""",
        params,
    )
    if not result:
        return []
    histories: dict[str, list[dict]] = {item["id"]: [] for item in result}
    # Fetch the verified customer origin and its history together. Grouping by
    # version keeps one history entry even if a legacy receipt is duplicated.
    by_id = {item["id"]: item for item in result}
    for row in db.execute(
        f"""WITH selected AS (SELECT value FROM json_each(:ids)),
            origins AS (
                SELECT f.case_id,h.version,
                    json_group_array(json_array(f.feedback_id,f.separate)) AS receipts
                {source}
                AND f.case_id IN selected GROUP BY f.case_id,h.version)
            SELECT u.*,o.receipts FROM case_updates u
            LEFT JOIN origins o ON o.case_id=u.case_id AND o.version=u.version
            WHERE u.tenant=:tenant AND u.case_id IN selected
            ORDER BY u.case_id DESC,u.version DESC""",
        {"tenant": u["tenant"], "ids": dump(list(by_id))},
    ):
        entry = dict(row)
        cid = entry["case_id"]
        receipts = entry.pop("receipts")
        histories[cid].append(entry)
        if receipts:
            by_id[cid].setdefault("service_receipts", []).extend(
                {"receipt": fid, "separate": bool(separate)}
                for fid, separate in load(receipts)
            )
    _case_receipts(db, u["tenant"], result, histories)
    from .delivery_work import case_requests

    case_requests(db, u, by_id)
    # A sample can have multiple unrelated cases. Only explicit, versioned
    # handoffs link back to a run, and a run never advances the case state.
    linked: dict[str, list[dict]] = {item["id"]: [] for item in result}
    for row in db.execute(
        """SELECT id, json_extract(data,'$.config.issue.id') origin,
            json_extract(data,'$.config.issue.version') issue_version
           FROM opt_runs WHERE tenant=? AND json_extract(data,'$.config.issue.id')
             IN (SELECT value FROM json_each(?)) ORDER BY created_at DESC,id DESC""",
        (u["tenant"], dump(list(linked))),
    ):
        linked[row["origin"]].append(
            {"id": row["id"], "issue_version": row["issue_version"]}
        )
    for item in result:
        item["needs_handoff"] = bool(item["needs_handoff"])
        item["optimization_runs"] = linked[item["id"]]
        item["history"] = histories[item["id"]]
        # Older customer submissions may predate masking at write time.
        item["reason"] = redact(item["reason"])
        for entry in item["history"]:
            entry["note"] = redact(entry["note"])
    return result


def _visible_case(db, u, cid):
    require(u, "fde")
    case = db.execute(
        "SELECT * FROM cases WHERE tenant=? AND id=?", (u["tenant"], cid)
    ).fetchone()
    if not case:
        raise HTTPException(404, MISSING)
    visible_sample(db, u["tenant"], case["sample_id"])
    return case


@router.get("/cases/{cid}/history/{version}/evaluation")
def closure_report(cid: str, version: int, u=U, db=DB):
    _visible_case(db, u, cid)
    row = db.execute(
        f"""SELECT evaluations.id,evaluations.sample_id,evaluations.revision,evaluations.gold_version,
            evaluations.created_at,evaluations.report {_CLOSED_REPORT}
            AND a.resource=:cid AND h.version=:version""",
        {"tenant": u["tenant"], "cid": cid, "version": version},
    ).fetchone()
    if not row:
        raise HTTPException(404, MISSING)
    return {**dict(row), "report": load(row["report"])}


class Progress(Body):
    operation_id: str | None = Field(None, pattern=r"^[A-Za-z0-9_-]{8,120}$")
    evaluation_id: str | None = Field(default=None, min_length=1, max_length=100)
    version: int = Field(ge=1)
    state: Literal["diagnosis", "evidence", "verification", "closed"]
    note: str = Field(min_length=2, max_length=1000)


def _progress_operation(u, cid, body):
    # Match the original payload, including omission vs explicit null of the
    # report. Keep the note out of the receipt and the audit log.
    caller = {**u, "delegate_id": "case-progress:" + u["id"]}
    return caller, body.operation_id, [cid, body.model_dump(exclude_unset=True)]


@router.post("/cases/{cid}/receipt")
def progress_receipt(cid: str, body: Progress, u=U, db=DB):
    from .assistant_api import _operation

    c = _visible_case(db, u, cid)
    if not body.operation_id:
        raise HTTPException(422, "核对提交结果需要原操作号。")
    _, _, old = _operation(db, *_progress_operation(u, cid, body))
    return {
        "recorded": old is not None,
        "current_version": c["version"],
        "current_state": c["state"],
        **(load(old["result"]) if old else {}),
    }


@router.post("/cases/{cid}")
def change_issue(cid: str, body: Progress, u=U, db=DB):
    c = _visible_case(db, u, cid)
    if body.operation_id:
        from .assistant_api import once

        def apply():
            return {
                **_apply_progress(db, u, cid, c, body),
                "operation_id": body.operation_id,
            }

        caller, operation, payload = _progress_operation(u, cid, body)
        return once(db, caller, operation, payload, apply)
    return _apply_progress(db, u, cid, c, body)


def _apply_progress(db, u, cid, c, body):
    moves = {
        "new": ["diagnosis", "evidence"],
        "diagnosis": ["evidence", "verification"],
        "evidence": ["diagnosis"],
        "verification": ["closed", "diagnosis"],
        "closed": ["diagnosis"],
    }
    if c["version"] != body.version or body.state not in moves[c["state"]]:
        raise HTTPException(409, "状态转换不允许或版本已变化，请刷新确认。")
    detail = {"version": body.version + 1}
    if body.state == "closed":
        confirmed = _case_reports(db, u["tenant"], [cid]).get(cid)
        if (
            confirmed
            and (body.operation_id or "evaluation_id" in body.model_fields_set)
            and body.evaluation_id != confirmed["id"]
        ):
            raise HTTPException(
                409, "评测依据已变化，请刷新问题单并核对最新报告后再关闭。"
            )
        report = load(confirmed["report"], {}) if confirmed else {}
        if (
            not report.get("known")
            or report.get("partial")
            or report["known"] != report["total"]
            or report["passed"] != report["known"]
        ):
            raise HTTPException(
                409,
                "关闭前须有建单后全部可判且通过的最新评测。重新打开或客户追加跟进后需再次评测。",
            )
        detail["evaluation_id"] = confirmed["id"]
        # Compare a read-only recomputation with the saved, complete assessment.
        # Preview alone never creates the formal record required to close.
        current, _ = evaluate(
            db,
            u,
            c["sample_id"],
            Judge(
                gold_version=confirmed["gold_version"],
                sample_revision=confirmed["revision"],
                mode=report.get("mode", "full"),
                fields=None,
                operation_id=None,
            ),
        )
        if current != report:
            raise HTTPException(
                409, "判定规则或评测依据已变化，请按当前版本重新执行完整评测后再关闭。"
            )
    db.execute(
        "UPDATE cases SET state=?,version=version+1,owner=?,updated_at=? WHERE tenant=? AND id=?",
        (body.state, u["id"], now(), u["tenant"], cid),
    )
    db.execute(
        "INSERT INTO case_updates VALUES(?,?,?,?,?,?,?)",
        (u["tenant"], cid, body.version + 1, u["id"], body.note, body.state, now()),
    )
    audit(db, u, "case." + body.state, cid, detail)
    from .delivery_work import case_result

    case_result(db, u, cid, body.version, body.state, detail)
    return {"version": body.version + 1}


def _report_case(db, tenant, run):
    # Only the original run or a verified closing receipt establishes a durable
    # link. A shared sample alone cannot identify which issue was evaluated.
    match = db.execute(
        f"""SELECT c.id FROM events e JOIN cases c ON c.tenant=e.tenant
              AND c.id=json_extract(e.detail,'$.issue.id') AND c.sample_id=:sample
            WHERE e.tenant=:tenant AND e.resource=:report AND e.action='evaluation.run'
              AND json_extract(e.detail,'$.sample')=:sample
            UNION SELECT a.resource {_CLOSED_REPORT} AND evaluations.id=:report""",
        {"tenant": tenant, "report": run["id"], "sample": run["sample_id"]},
    ).fetchall()
    if match:
        return match[0][0] if len(match) == 1 else None
    # Older unassigned runs can be the current proof of a single open case.
    waiting = [
        row[0]
        for row in db.execute(
            "SELECT id FROM cases WHERE tenant=? AND sample_id=? AND state='verification'",
            (tenant, run["sample_id"]),
        )
    ]
    current = [
        cid
        for cid, proof in _case_reports(db, tenant, waiting).items()
        if proof["id"] == run["id"]
    ]
    return current[0] if len(current) == 1 else None


@router.get("/insights")
def insights(
    mode: Literal["io", "full"] | None = None,
    report_id: str | None = Query(None, min_length=1, max_length=100),
    before: str | None = Query(None, min_length=1, max_length=100),
    after: str | None = Query(None, min_length=1, max_length=100),
    u=U,
    db=DB,
):
    require(u, "fde")
    t = u["tenant"]
    if sum(bool(x) for x in (before, after, report_id)) > 1:
        raise HTTPException(422, "报告编号和翻页位置只能指定一项。")
    scope = f"tenant=:tenant AND {VISIBLE_RESOURCE} AND {VISIBLE_EVALUATION}"
    params = {"tenant": t}
    if mode:
        scope += " AND json_extract(report,'$.mode')=:mode"
        params["mode"] = mode
    if report_id:
        scope += " AND id=:report"
        params["report"] = report_id
    # Counts, anchor and rows share a read transaction. Cursor IDs are resolved
    # against the current scope on every request, including after a revocation.
    bound = ""
    if before or after:
        anchor = db.execute(
            f"SELECT rowid FROM evaluations WHERE id=:id AND {scope}",
            {**params, "id": before or after},
        ).fetchone()
        if not anchor:
            raise HTTPException(404, "翻页位置已不可用，请查看最新报告。")
        params["anchor"] = anchor[0]
        bound = " AND rowid>:anchor" if after else " AND rowid<:anchor"
    total, oldest, newest = db.execute(
        f"SELECT count(*),min(rowid),max(rowid) FROM evaluations WHERE {scope}",
        params,
    ).fetchone()
    direction = "ASC" if after else "DESC"
    results = rows(
        db,
        f"""SELECT rowid AS seq,id,sample_id,revision,gold_version,report,created_at
            FROM evaluations WHERE {scope}{bound} ORDER BY rowid {direction} LIMIT 200""",
        params,
    )
    if after:
        results.reverse()
    older = results[-1]["id"] if results and results[-1]["seq"] > oldest else None
    newer = results[0]["id"] if results and results[0]["seq"] < newest else None
    for run in results:
        del run["seq"]
        run["report"] = load(run["report"])
    feedback = rows(
        db,
        f"SELECT sample_id,effort,comment,followup,created_at FROM feedback WHERE tenant=:tenant AND {VISIBLE_RESOURCE} ORDER BY created_at DESC LIMIT 100",
        {"tenant": t},
    )
    for entry in feedback:
        entry["comment"] = redact(entry["comment"])
    return {
        "total": total,
        "before": older,
        "after": newer,
        "case_id": _report_case(db, t, results[0]) if report_id and results else None,
        "runs": results,
        "inference": {
            "scope": "observed_only",
            "population_rate": None,
            "reason": "未登记完整抽样概率与总体权重。仅报告当前样本，不能推断全量服务表现。",
        },
        "feedback": feedback,
        "gold": rows(
            db,
            f"SELECT id,sample_id,revision,source,created_at FROM gold WHERE tenant=:tenant AND {VISIBLE_RESOURCE} ORDER BY created_at DESC LIMIT 100",
            {"tenant": t},
        ),
        "states": rows(
            db,
            f"SELECT state,count(*) AS n FROM cases WHERE tenant=:tenant AND {VISIBLE_RESOURCE} GROUP BY state",
            {"tenant": t},
        ),
    }


@router.post("/samples/{sid}/service-link")
def make_feedback_link(sid: str, u=U, db=DB):
    require(u, "fde")
    visible_sample(db, u["tenant"], sid)
    nonce = secrets.token_urlsafe(32)
    lid = uid("link_")
    deadline = (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()
    db.execute(
        "UPDATE service_links SET revoked=1 WHERE tenant=? AND sample_id=?",
        (u["tenant"], sid),
    )
    db.execute(
        "INSERT INTO service_links VALUES(?,?,?,?,?,0)",
        (u["tenant"], lid, digest(nonce), sid, deadline),
    )
    audit(db, u, "service.link", lid)
    return {"token": nonce, "expires": deadline}


def service(db, token):
    link = db.execute(
        "SELECT * FROM service_links WHERE hash=? AND expires>? AND revoked=0",
        (digest(token), now()),
    ).fetchone()
    if not link:
        raise HTTPException(404, "链接不可用，请从原服务渠道重新获取。")
    return link, visible_sample(db, link["tenant"], link["sample_id"])


def _service_receipt(db, link):
    """Check the original feedback before showing or replaying its receipt."""
    prior = db.execute(
        f"""SELECT r.*, b.followup AS requested,
              (SELECT c.state {_service_source(db)} {_CURRENT_SERVICE_CASE}
                 AND r.link=:link) AS state
           FROM service_receipts r
           LEFT JOIN feedback b ON b.tenant=:tenant AND b.id=r.feedback_id AND b.sample_id=:sample
           WHERE r.link=:link""",
        {"tenant": link["tenant"], "sample": link["sample_id"], "link": link["id"]},
    ).fetchone()
    if not prior:
        return None, None
    saved = load(prior["result"])
    if (
        not isinstance(saved, dict)
        or not prior["feedback_id"]
        or saved.get("receipt") != prior["feedback_id"]
        or not isinstance(saved.get("followup"), bool)
        or saved["followup"] != prior["requested"]
    ):
        raise HTTPException(
            409, "反馈回执与原记录无法核对。请向原服务渠道核实，勿重复提交。"
        )
    receipt = {"receipt": prior["feedback_id"], "followup": saved["followup"]}
    if (
        saved["followup"]
        and saved.get("initial_progress") in FOLLOWUP_PROGRESS.values()
    ):
        receipt["initial_progress"] = saved["initial_progress"]
    return prior, receipt


@router.get("/service/{token}")
def outcome(token: str, request: Request, db=DB):
    link, s = service(db, token)
    prior, receipt = _service_receipt(db, link)
    response = {
        "outcome": s["meta"].get(
            "outcome", "暂时无法核实最终结果，请从原服务渠道查询。"
        ),
        "receipt": receipt,
    }
    if receipt and receipt["followup"]:
        response["progress"] = FOLLOWUP_PROGRESS.get(
            prior["state"], "暂时无法核实，请向原服务渠道查询，勿重复提交。"
        )
    # A receipt belongs to the link, not necessarily to the current tab.
    # Correlate privately without returning comments or the stored operation.
    operation = request.headers.get("X-FDG-Feedback-Operation")
    if operation:
        response["submission"] = (
            "missing"
            if not prior
            else "matched"
            if prior["operation"] == operation
            else "other"
        )
    return response


FOLLOWUP_PROGRESS = {
    "new": "待核实",
    "diagnosis": "核实中",
    "evidence": "待补充证据",
    "verification": "复核中",
    "closed": "本次核查已结束，办理结果请以业务回执为准",
}


def _followup(db, u, link, fid, comment, separate):
    """Only the primary customer request for this sample may be continued implicitly."""
    t, sid = link["tenant"], link["sample_id"]
    previous = None
    if not separate:
        # A missing "separate" marker is not proof that a request was
        # primary. Never append to an unrelated ticket just because it was
        # updated most recently. Use the same verified origin as staff lookup.
        candidates = db.execute(
            f"""SELECT cases.*, {_CASE_OWNER_CURRENT} AS current_owner,
                       origin.first_kind, origin.last_kind
                FROM cases LEFT JOIN case_updates h ON h.tenant=cases.tenant
                 AND h.case_id=cases.id AND h.version=1
                LEFT JOIN (
                    SELECT f.case_id,min(f.separate) AS first_kind,max(f.separate) AS last_kind
                    {_service_source(db)} {_CURRENT_SERVICE_CASE}
                    AND b.sample_id=:sample GROUP BY f.case_id
                ) origin ON origin.case_id=cases.id
                WHERE cases.tenant=:tenant AND cases.sample_id=:sample
                 AND (h.actor='visitor' OR EXISTS (
                    SELECT 1 FROM events e WHERE e.tenant=cases.tenant AND e.resource=cases.id
                    AND e.action='case.create' AND e.actor='visitor' AND e.role='customer'))
                 AND (origin.first_kind IS NULL OR origin.first_kind=0)
                ORDER BY origin.first_kind IS NULL LIMIT 2""",
            {"tenant": t, "sample": sid},
        ).fetchall()
        if candidates:
            previous = candidates[0]
            if (
                previous["last_kind"] != 0
                or previous["state"] not in FOLLOWUP_PROGRESS
                or (len(candidates) > 1 and candidates[1]["first_kind"] == 0)
            ):
                raise HTTPException(
                    422,
                    "原跟进事项暂时无法核实，本次内容未登记。请先向原服务渠道核实。",
                )
    # Keep the current operator if still authorized, then prefer the issuing FDE.
    if previous and previous["current_owner"]:
        owner = previous["owner"]
    else:
        issuer = db.execute(
            f"""SELECT a.actor FROM events a WHERE a.tenant=? AND a.resource=?
                AND a.action='service.link' AND EXISTS (
                    SELECT 1 {_HANDLER_GRANT.format(assigned_at="a.id")}
                    AND m.tenant=a.tenant AND m.user_id=a.actor)""",
            (t, link["id"]),
        ).fetchone()
        owner = issuer[0] if issuer else "服务跟进队列"
    note = comment if len(comment) >= 2 else "请核实当前办理结果。"
    if previous is None:
        state = "new"
        version = 1
        cid = create_case(
            db,
            u,
            Issue(sample_id=sid, title="服务对象请求继续跟进", reason=note),
            owner=owner,
        )["id"]
    else:
        cid = previous["id"]
        version = previous["version"] + 1
        state = previous["state"]
        if state in ("closed", "verification"):
            state = "diagnosis"
        stamp = now()
        db.execute(
            "UPDATE cases SET state=?,version=?,owner=?,updated_at=? WHERE tenant=? AND id=?",
            (state, version, owner, stamp, t, cid),
        )
        db.execute(
            "INSERT INTO case_updates VALUES(?,?,?,?,?,?,?)",
            (t, cid, version, u["id"], note, state, stamp),
        )
        audit(db, u, "case.followup", cid, {"version": version, "state": state})
    db.execute(
        "INSERT INTO service_followups VALUES(?,?,?,?)", (t, fid, cid, int(separate))
    )
    return FOLLOWUP_PROGRESS[state], {
        "case_id": cid,
        "version": version,
        "separate": separate,
    }


class Feedback(Body):
    effort: Literal["轻松", "一般", "费劲", "跳过"]
    comment: str = Field("", max_length=500)
    followup: bool = False
    separate: bool = False
    operation: str = Field(min_length=8, max_length=100)


@router.post("/service/{token}")
def respond(token: str, body: Feedback, db=DB):
    link, _ = service(db, token)
    if body.separate and not body.followup:
        raise HTTPException(422, "请先选择需要继续跟进。")
    # Keep retries of receipts issued before the optional separate flag valid.
    fp = digest(dump(body.model_dump(exclude=set() if body.separate else {"separate"})))
    prior, receipt = _service_receipt(db, link)
    if prior:
        if prior["operation"] == body.operation and fp == prior["payload_hash"]:
            return receipt
        raise HTTPException(
            409, "此链接已有一份反馈，本次内容未登记。请从原服务渠道获取新链接。"
        )
    t, sid, fid = link["tenant"], link["sample_id"], uid("fb_")
    comment = redact(body.comment)
    db.execute(
        "INSERT INTO feedback VALUES(?,?,?,?,?,?,?)",
        (t, fid, sid, body.effort, comment, int(body.followup), now()),
    )
    u = {"id": "visitor", "tenant": t, "role": "customer"}
    receipt = {"receipt": fid, "followup": body.followup}
    origin = None
    if body.followup:
        receipt["initial_progress"], origin = _followup(
            db, u, link, fid, comment, body.separate
        )
    audit(db, u, "service.feedback", fid, origin)
    db.execute(
        "INSERT INTO service_receipts VALUES(?,?,?,?,?)",
        (link["id"], fid, body.operation, fp, dump(receipt)),
    )
    return receipt
