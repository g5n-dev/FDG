"""Scoped automation, with a deliberately small A2UI catalog and no executable payloads."""

from datetime import datetime, timedelta, timezone
import re
import secrets
from typing import Literal, NamedTuple

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import ConfigDict, Field, SkipValidation, ValidationError
from .core import (
    actor,
    get_db,
    require,
    dump,
    load,
    digest,
    now,
    uid,
    audit,
    visible_sample,
    VISIBLE_RESOURCE,
    rows,
)
from .workbench import (
    Body,
    Issue,
    Judge,
    KNOWN,
    TRACE_ALLOWED,
    create_case,
    scope_rows,
    stats,
    run_eval,
    require_evaluation_access,
)

router = APIRouter(prefix="/api")
U, DB = Depends(actor), Depends(get_db)
CATALOG = "https://a2ui.org/specification/v1_0/catalogs/basic/catalog.json"
SCOPES = {
    "summary.read": "汇总指标",
    "sample.list": "样本编号与优先分",
    "case.create": "新建问题单",
    "evaluation.run": "按冻结金标评测",
    "surface.propose": "提交 A2UI 界面草稿",
}
DATA_PATHS = ["/sample/title", "/sample/score", "/sample/turns", "/sample/evidence"]
LIVE_QUERIES = frozenset({"summary.read", "sample.list"})


class Delegation(Body):
    name: str = Field(min_length=2, max_length=60)
    scopes: list[str] = Field(min_length=1, max_length=5)
    hours: int = Field(ge=1, le=168)


class Proposal(Body):
    sample_id: str = Field(min_length=1, max_length=80)
    instruction: str = Field(
        default="请复核样本证据，并记录要跟进的问题。", min_length=1, max_length=240
    )
    layout: Literal["compact", "evidence"] = "evidence"
    # An external model may select and order approved evidence fields, never arbitrary scripts.
    fields: list[str] = Field(
        default_factory=lambda: list(DATA_PATHS), min_length=1, max_length=4
    )


class Invoke(Body):
    operation_id: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")
    tool: str = Field(max_length=64)
    arguments: dict = Field(default_factory=dict)


class Action(Body):
    version: Literal["1.0"]
    action: dict


class Batch(Body):
    # Validate individual envelopes inside the authenticated route. FastAPI's
    # global validation handler would disclose the failing index and bypass the journal.
    operations: list[SkipValidation[Invoke]] = Field(min_length=1, max_length=20)


def permission(u, scope):
    require(u, "fde")
    if u["is_agent"] and scope not in u["scopes"]:
        raise HTTPException(403, "当前委托未授权此工具。")


def _surface_history(db, tenant, before, after, card_id=None):
    if before and after:
        raise HTTPException(422, "请只指定一个草稿翻页位置。")
    scope = f"tenant=:tenant AND {VISIBLE_RESOURCE}"
    args = {"tenant": tenant}
    if card_id:
        if before or after:
            raise HTTPException(422, "按卡号查找时不能同时翻页。")
        scope += " AND id=:card_id"
        args["card_id"] = card_id
    if boundary := before or after:
        # Resolve the visible card in this transaction. Tied timestamps use
        # insertion order, but SQLite row IDs never leave the database.
        anchor = db.execute(
            f"SELECT created_at,rowid FROM surfaces WHERE id=:id AND {scope}",
            {**args, "id": boundary},
        ).fetchone()
        if not anchor:
            raise HTTPException(404, "草稿翻页位置已失效，请查看最新记录。")
        args.update(stamp=anchor[0], position=anchor[1])
        comparison = ">" if after else "<"
        scope += f" AND (created_at,rowid) {comparison} (:stamp,:position)"
    order = "ASC" if after else "DESC"
    cards = rows(
        db,
        f"""SELECT id,sample_id,source_revision,created_at,actor FROM surfaces
            WHERE {scope} ORDER BY created_at {order},rowid {order} LIMIT 41""",
        args,
    )
    page = cards[:40]
    older, newer = len(cards) > 40, bool(boundary and page)
    if after:
        page.reverse()
        older, newer = newer, older
    return page, {
        "before": page[-1]["id"] if older else None,
        "after": page[0]["id"] if newer else None,
    }


@router.get("/delegates")
def delegates(
    surface_before: str | None = Query(None, min_length=1, max_length=128),
    surface_after: str | None = Query(None, min_length=1, max_length=128),
    surface_id: str | None = Query(None, min_length=1, max_length=128),
    u=U,
    db=DB,
):
    require(u, "fde")
    cards, position = _surface_history(
        db, u["tenant"], surface_before, surface_after, surface_id
    )
    items = rows(
        db,
        "SELECT id,name,scopes,expires,revoked FROM delegates WHERE tenant=? AND user_id=? ORDER BY created_at DESC",
        (u["tenant"], u["id"]),
    )
    for item in items:
        item["scopes"] = load(item["scopes"])
    return {
        "catalog": SCOPES,
        "items": items,
        "surfaces": cards,
        "surface_page": position,
    }


@router.post("/delegates")
def grant(body: Delegation, u=U, db=DB):
    require(u, "fde")
    if not set(body.scopes) <= SCOPES.keys() or len(set(body.scopes)) != len(
        body.scopes
    ):
        raise HTTPException(422, "授权项不在工具目录中或存在重复。")
    key = secrets.token_urlsafe(32)
    expires = (datetime.now(timezone.utc) + timedelta(hours=body.hours)).isoformat()
    ident = uid("deleg_")
    db.execute(
        "INSERT INTO delegates VALUES(?,?,?,?,?,?,?,0,?)",
        (
            ident,
            u["tenant"],
            u["id"],
            body.name,
            digest(key),
            dump(body.scopes),
            expires,
            now(),
        ),
    )
    audit(db, u, "delegate.issue", ident, {"scopes": body.scopes, "expires": expires})
    return {"key": key, "id": ident, "expires": expires}


@router.delete("/delegates/{ident}")
def revoke(ident: str, u=U, db=DB):
    require(u, "fde")
    found = db.execute(
        "UPDATE delegates SET revoked=1 WHERE id=? AND tenant=? AND user_id=?",
        (ident, u["tenant"], u["id"]),
    )
    if not found.rowcount:
        raise HTTPException(404, "委托不存在或无权访问。")
    audit(db, u, "delegate.revoke", ident)
    return {"revoked": True}


@router.get("/agent/tools")
def tools(u=U):
    require(u, "fde")
    return {
        "tenant": u["tenant"],
        "tools": [
            {"id": t, "name": name}
            for t, name in SCOPES.items()
            if not u["is_agent"] or t in u["scopes"]
        ],
        "surface_fields": DATA_PATHS
        if (not u["is_agent"] or "surface.propose" in u["scopes"])
        else [],
    }


def _surface_evidence(db, tenant, sample):
    """Use the workbench's current evidence scope, including per-source downgrades."""
    if not sample["meta"].get("complete"):
        return "证据 · 原始材料有缺口"
    full, known = db.execute(
        f"SELECT ({TRACE_ALLOWED}), ({KNOWN}) FROM samples WHERE tenant=? AND id=?",
        (tenant, sample["id"]),
    ).fetchone()
    if not full:
        return "证据 · 仅可核对输入输出"
    if not known:
        return "证据 · 缺少可核验的业务回执"
    return "证据 · 已提供对话及业务资料"


def create_surface(db, u, proposal):
    s = visible_sample(db, u["tenant"], proposal.sample_id)
    surface_id = "surface_" + secrets.token_hex(10)
    op = uid("op_")
    data = {
        "sample": {
            "title": s["title"],
            "score": "优先分 · "
            + ("待补录" if s["score"] is None else str(s["score"])),
            "turns": "轮次 · " + str(s["turns"]),
            "evidence": _surface_evidence(db, u["tenant"], s),
        },
        "draft": {"reason": ""},
    }
    data["sample"] = {
        key: value
        for key, value in data["sample"].items()
        if "/sample/" + key in proposal.fields
    }
    refs = ["value" + str(i) for i in range(len(proposal.fields))]
    components = [
        {
            "id": "root",
            "component": "Column",
            "children": ["intro", "facts", "reason", "create"],
        },
        {"id": "intro", "component": "Text", "text": proposal.instruction},
        {
            "id": "facts",
            "component": "Row" if proposal.layout == "compact" else "Column",
            "children": refs,
        },
        *[
            {"id": key, "component": "Text", "text": {"@path": path}}
            for key, path in zip(refs, proposal.fields)
        ],
        {
            "id": "reason",
            "component": "TextField",
            "label": "问题依据",
            "variant": "longText",
            "value": {"@path": "/draft/reason"},
        },
        {
            "id": "create",
            "component": "Button",
            "child": "caption",
            "variant": "primary",
            "action": {
                "event": {
                    "name": "createCase",
                    "context": {
                        "operationId": op,
                        "reason": {"@path": "/draft/reason"},
                    },
                }
            },
        },
        {"id": "caption", "component": "Text", "text": "确认创建问题单"},
    ]
    result = {
        "version": "1.0",
        "createSurface": {
            "surfaceId": surface_id,
            "catalogId": CATALOG,
            "sendDataModel": False,
            "dataModel": data,
            "components": components,
        },
    }
    db.execute(
        "INSERT INTO surfaces VALUES(?,?,?,?,?,?,?)",
        (
            u["tenant"],
            surface_id,
            s["id"],
            s["revision"],
            dump(result),
            u.get("delegate_id", u["id"]),
            now(),
        ),
    )
    audit(db, u, "agent.surface", surface_id, {"sample": s["id"]})
    return {"id": surface_id, "state": "pending_confirmation"}


def _operation(db, u, op, payload):
    """Check the operation binding without writing a reservation or a receipt."""
    key = (u["tenant"], u.get("delegate_id", u["id"]), op)
    fp = digest(dump(payload))
    old = db.execute(
        "SELECT payload,result FROM agent_ops WHERE tenant=? AND caller=? AND op=?", key
    ).fetchone()
    if old and old["payload"] != fp:
        raise HTTPException(409, "操作号已绑定其他内容。")
    return key, fp, old


def once(db, u, op, payload, run):
    key, fp, old = _operation(db, u, op, payload)
    if old:
        return load(old["result"])
    result = run()
    db.execute("INSERT INTO agent_ops VALUES(?,?,?,?,?)", (*key, fp, dump(result)))
    return result


def _check_judge(db, u, sid, judge, pending):
    """Validate only the frozen input contract. No scoring or comparator calls."""
    sample = visible_sample(db, u["tenant"], sid)
    if sample["revision"] != judge.sample_revision:
        raise HTTPException(409, "样本已更新，请重新核对。")
    require_evaluation_access(db, u, sid, judge.mode)
    row = db.execute(
        "SELECT * FROM gold WHERE tenant=? AND sample_id=? AND revision=?",
        (u["tenant"], sid, judge.gold_version),
    ).fetchone()
    if not row:
        raise HTTPException(404, "找不到该版本的冻结金标。")
    from .reviews import require_current_gold

    require_current_gold(db, sample, row)
    expectation = load(row["expectation"])
    if not isinstance(expectation, dict) or not expectation:
        raise HTTPException(409, "本题没有可执行的期望字段。")
    if judge.fields is not None and (
        len(set(judge.fields)) != len(judge.fields)
        or not set(judge.fields) <= expectation.keys()
    ):
        raise HTTPException(422, "请选择当前冻结金标中的不重复字段。")
    if judge.operation_id:
        caller = "evaluation:" + u.get("delegate_id", u["id"])
        key, fp, _ = _operation(
            db,
            {**u, "delegate_id": caller},
            judge.operation_id,
            [sid, judge.model_dump()],
        )
        if pending.setdefault(key, fp) != fp:
            raise HTTPException(409, "评测操作号已绑定其他内容。")


def _prepare(body, request, u, db, pending):
    """Create an inert action after validating access, arguments, rows and operation IDs."""
    tool, args = body.tool, body.arguments
    request.state.agent_tool = tool if tool in SCOPES else "unregistered"
    request.state.denial_code = "unregistered_tool"
    if tool not in SCOPES:
        raise HTTPException(403, "此工具未开放给外部调用。")
    request.state.denial_code = "missing_scope"
    permission(u, tool)
    request.state.denial_code = "invalid_arguments_or_state"
    key, fp, old = _operation(db, u, body.operation_id, body.model_dump())
    try:
        if tool in LIVE_QUERIES:
            if args:
                raise HTTPException(422, "查询不接受额外参数。")
        elif tool == "case.create":
            issue = Issue.model_validate(args)
            visible_sample(db, u["tenant"], issue.sample_id)
        elif tool == "surface.propose":
            proposal = Proposal.model_validate(args)
            if set(proposal.fields) - set(DATA_PATHS) or len(proposal.fields) != len(
                set(proposal.fields)
            ):
                raise HTTPException(422, "不允许的字段路径或重复引用。")
            visible_sample(db, u["tenant"], proposal.sample_id)
        elif tool == "evaluation.run":
            sid = args.get("sample_id")
            if not isinstance(sid, str):
                raise HTTPException(422, "请提供样本编号。")
            judge = Judge.model_validate(
                {k: v for k, v in args.items() if k != "sample_id"}
            )
            _check_judge(db, u, sid, judge, pending)
        else:
            raise HTTPException(403, "此工具未开放给外部调用。")
    except ValidationError:
        raise HTTPException(422, "工具入参与定义不匹配。") from None

    def execute():
        if tool == "summary.read":
            return stats(db, u["tenant"], request.app.state.modules)
        if tool == "sample.list":
            return {
                "items": [
                    {k: s[k] for k in ("id", "revision", "score", "turns")}
                    for s in scope_rows(db, u["tenant"], limit=100)
                ]
            }
        if tool == "case.create":
            return create_case(db, u, issue)
        if tool == "surface.propose":
            return create_surface(db, u, proposal)
        result = run_eval(sid, judge, u, db)
        return {
            "id": result["id"],
            **{k: result["report"][k] for k in ("passed", "known", "total")},
        }

    def apply():
        request.state.agent_tool = tool
        if tool in LIVE_QUERIES:
            # Bind the operation but never replay a former partition's rows or
            # totals. This also ignores results cached by older versions.
            result = execute()
            if old is None:
                db.execute("INSERT INTO agent_ops VALUES(?,?,?,?,?)", (*key, fp, "{}"))
        else:
            result = once(db, u, body.operation_id, body.model_dump(), execute)
        audit(
            db,
            u,
            "agent." + tool,
            u.get("delegate_id", u["id"]),
            {"op": body.operation_id},
        )
        return result

    return apply


@router.post("/agent/invoke")
def invoke(body: Invoke, request: Request, u=U, db=DB):
    return _prepare(body, request, u, db, {})()


@router.post("/agent/batch")
def invoke_batch(body: Batch, request: Request, u=U, db=DB):
    """Complete all read-only checks under one transaction before entering any tool."""
    request.state.denial_code = "invalid_arguments_or_state"
    try:
        operations = [Invoke.model_validate(item) for item in body.operations]
    except ValidationError:
        raise HTTPException(
            422, "批次未通过授权、参数或版本检查，未执行任何操作。"
        ) from None
    if len({op.operation_id for op in operations}) != len(operations):
        request.state.denial_code = "duplicate_operation"
        raise HTTPException(422, "一个批次内不能使用重复的操作号。")
    pending: dict[tuple, str] = {}
    try:
        steps = [_prepare(item, request, u, db, pending) for item in operations]
    except HTTPException as exc:
        # Keep the original partition metadata for the denial journal, not the caller.
        exc.detail = "批次未通过授权、参数或版本检查，未执行任何操作。"
        raise
    return {"results": [apply() for apply in steps]}


def init(db):
    # A downgrade followed by restoration can leave identical source columns.
    # Retain only a generation counter, never a copy of the target configuration.
    db.execute("""CREATE TABLE IF NOT EXISTS surface_generations(
        tenant TEXT NOT NULL, scope TEXT NOT NULL, ref TEXT NOT NULL,
        revision INTEGER NOT NULL, PRIMARY KEY(tenant,scope,ref)) WITHOUT ROWID""")
    for table, tenant, ref, changes in (
        ("tenants", "NEW.id", "''", ("mode",)),
        (
            "targets",
            "NEW.tenant",
            "NEW.id",
            ("id", "tenant", "name", "kind", "mode", "config", "created_at"),
        ),
    ):
        changed = " OR ".join(f"OLD.{column} IS NOT NEW.{column}" for column in changes)
        for event, condition in (("insert", ""), ("update", f"WHEN {changed}")):
            db.execute(f"""CREATE TRIGGER IF NOT EXISTS surface_{table}_{event}
                AFTER {event} ON {table} {condition} BEGIN
                INSERT INTO surface_generations VALUES({tenant},'{table}',{ref},1)
                ON CONFLICT(tenant,scope,ref) DO UPDATE SET revision=revision+1;
                END""")


def _evidence_version(db, tenant, sample):
    target = sample["meta"].get("target_id")
    record = db.execute(
        """SELECT t.mode,g.revision,b.revision,bound.kind,bound.mode,
                       bound.name,bound.config,bound.created_at
         FROM tenants t
         LEFT JOIN surface_generations g ON g.tenant=t.id AND g.scope='tenants' AND g.ref=''
         LEFT JOIN surface_generations b ON b.tenant=t.id AND b.scope='targets' AND b.ref=:target
         LEFT JOIN targets bound ON bound.tenant=t.id AND bound.id=:target
         WHERE t.id=:tenant""",
        {"target": target, "tenant": tenant},
    ).fetchone()
    # An independent result may be supplemented or revoked without revising
    # the conversation. Bind the change, never render its status on an AI card.
    result = db.execute(
        """SELECT r.grant_version,r.supplement,g.epoch,g.granted,
                 b.epoch,b.revision,b.active
            FROM cap_result_checks r
            LEFT JOIN result_grants g ON g.tenant=r.tenant
            LEFT JOIN result_bindings b ON b.tenant=r.tenant AND b.target=r.target
            WHERE r.tenant=? AND r.sample=?""",
        (tenant, sample["id"]),
    ).fetchone()
    return [target, list(record), list(result) if result else None]


def _proposal_version(db, row):
    actor_id = row["actor"]
    if not actor_id.startswith("deleg_"):
        return None, None
    grant = db.execute(
        """SELECT d.user_id,d.scopes,d.expires,d.revoked,d.created_at,
                  m.role,u.active
           FROM delegates d LEFT JOIN memberships m ON m.user_id=d.user_id AND m.tenant=d.tenant
           LEFT JOIN users u ON u.id=d.user_id
           WHERE d.tenant=? AND d.id=?""",
        (row["tenant"], actor_id),
    ).fetchone()
    valid = bool(
        grant
        and not grant["revoked"]
        and grant["expires"] > now()
        and grant["active"]
        and grant["role"] == "fde"
        and "surface.propose" in load(grant["scopes"], [])
    )
    return [
        list(grant) if grant else None,
        valid,
    ], None if valid else "原委托已失效。请按当前权限独立复核草稿内容。"


def _button_context(spec):
    return next(x for x in spec["createSurface"]["components"] if x["id"] == "create")[
        "action"
    ]["event"]["context"]


def surface_row(db, u, ident, *, include_history=False):
    t = u["tenant"]
    row = db.execute(
        "SELECT * FROM surfaces WHERE tenant=? AND id=?", (t, ident)
    ).fetchone()
    if not row:
        raise HTTPException(404, "界面不可用。")
    s = visible_sample(db, t, row["sample_id"])
    if s["revision"] != row["source_revision"]:
        message = "来源已更新，请重新生成界面。"
        if not include_history:
            raise HTTPException(409, message)
        # Expose only the verified handoff, never obsolete fields or actions.
        confirmed = _confirmed_case(db, row)
        raise HTTPException(
            409,
            {
                "message": message,
                "kind": "surface_revision_changed",
                "surface_id": ident,
                "sample_id": row["sample_id"],
                "source_revision": row["source_revision"],
                "current_revision": s["revision"],
                "case_id": confirmed.result["case_id"] if confirmed else None,
            },
        )
    spec = load(row["spec"])
    fields = spec["createSurface"]["dataModel"]["sample"]
    evidence = None
    if "evidence" in fields:
        fields["evidence"] = _surface_evidence(db, t, s)
        evidence = _evidence_version(db, t, s)
    proposer, notice = _proposal_version(db, row)
    # Derive from the immutable saved nonce. The same review stays stable across
    # reads and network retries; a changed scope requires explicit confirmation.
    context = _button_context(spec)
    context["operationId"] = "op_" + digest(
        dump(
            [
                t,
                u["id"],
                ident,
                row["actor"],
                s["id"],
                s["revision"],
                spec,
                evidence,
                proposer,
            ]
        )
    )
    return row, spec, notice


class _Confirmation(NamedTuple):
    result: dict
    actor: str
    fingerprint: str
    reason: str

    def matches(self, operation: str, reason: str) -> bool:
        # Old writes kept both the client's key order and surrounding whitespace.
        for text in {reason, reason.strip()}:
            if self.fingerprint in (
                digest(dump({"operationId": operation, "reason": text})),
                digest(dump({"reason": text, "operationId": operation})),
            ):
                if self.reason != reason.strip():
                    raise HTTPException(
                        409, "建单依据与原始回执不一致，请核对问题单和操作审计。"
                    )
                return True
        return False


def _confirmed_case(db, row):
    """A shared receipt must still lead to its original case and confirmation."""
    tenant, ident = row["tenant"], row["id"]
    done = db.execute(
        "SELECT payload,result FROM agent_ops WHERE tenant=? AND caller='surface' AND op=?",
        (tenant, ident),
    ).fetchone()
    confirmed = db.execute(
        """SELECT actor,detail FROM events
           WHERE tenant=? AND resource=? AND action='agent.confirm' LIMIT 2""",
        (tenant, ident),
    ).fetchall()
    if not done and not confirmed:
        return None
    error = HTTPException(409, "建单回执与原始记录不一致，请核对问题单和操作审计。")
    if not done or len(confirmed) != 1:
        raise error
    event = confirmed[0]
    result = load(done["result"])
    detail = load(event["detail"])
    cid = detail.get("case") if isinstance(detail, dict) else None
    if not isinstance(cid, str) or result != _case_receipt(ident, cid):
        raise error
    case = db.execute(
        """SELECT h.actor,h.note FROM cases c JOIN case_updates h
             ON h.tenant=c.tenant AND h.case_id=c.id AND h.version=1
           WHERE c.tenant=? AND c.id=? AND c.sample_id=? AND h.note=c.reason""",
        (tenant, cid, row["sample_id"]),
    ).fetchone()
    if not case or case["actor"] != event["actor"]:
        raise error
    return _Confirmation(result, case["actor"], done["payload"], case["note"])


def _case_receipt(ident, cid):
    return {
        "case_id": cid,
        "message": {
            "version": "1.0",
            "updateDataModel": {
                "surfaceId": ident,
                "path": "/receipt",
                "value": {"status": "created", "id": cid},
            },
        },
    }


class SurfaceReceipt(Body):
    # Keep the original input for receipts issued before reason normalization.
    model_config = ConfigDict(str_strip_whitespace=False)
    sample_id: str = Field(min_length=1, max_length=90)
    operation_id: str = Field(min_length=1, max_length=128)
    reason: str = Field(max_length=2000)


@router.post("/surfaces/{ident}/receipt")
def check_surface_receipt(ident: str, body: SurfaceReceipt, u=U, db=DB):
    """Read only. A newer sample can invalidate a draft, never undo an existing case."""
    require(u, "fde")
    row = db.execute(
        "SELECT * FROM surfaces WHERE tenant=? AND id=?", (u["tenant"], ident)
    ).fetchone()
    if not row:
        raise HTTPException(404, "界面不可用。")
    visible_sample(db, u["tenant"], row["sample_id"])
    if row["sample_id"] != body.sample_id:
        raise HTTPException(409, "样本与当前任务不符。")
    done = _confirmed_case(db, row)
    status = "missing"
    if done:
        if done.actor != u["id"]:
            status = "by_other"
        elif done.matches(body.operation_id, body.reason):
            status = "recorded"
        else:
            status = "different"
    return {
        "surface_id": ident,
        "sample_id": row["sample_id"],
        "source_revision": row["source_revision"],
        "case_id": done.result["case_id"] if done else None,
        "status": status,
    }


@router.get("/surfaces/{ident}")
def read_surface(ident: str, u=U, db=DB):
    require(u, "fde")
    row, spec, notice = surface_row(db, u, ident, include_history=True)
    done = _confirmed_case(db, row)
    return {
        "message": spec,
        "source_revision": row["source_revision"],
        "receipt": done.result if done else None,
        "receipt_origin": ("self" if done.actor == u["id"] else "other")
        if done
        else None,
        **({"review_notice": notice} if notice and not done else {}),
        "sample_id": row["sample_id"],
    }


def valid_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(
        r"[0-9]{4}-[0-9]{2}-[0-9]{2}[Tt][0-9]{2}:[0-9]{2}:[0-9]{2}"
        r"(?:\.[0-9]+)?(?:[Zz]|[+-](?:[01][0-9]|2[0-3]):[0-5][0-9])",
        value,
    ):
        return False
    try:
        return datetime.fromisoformat(value.upper()).tzinfo is not None
    except ValueError:
        return False


@router.post("/surfaces/{ident}/actions")
def action(ident: str, body: Action, u=U, db=DB):
    require(u, "fde")
    row, spec, _ = surface_row(db, u, ident)
    a = body.action
    expected = _button_context(spec)
    ctx = a.get("context")
    if (
        set(a) != {"name", "surfaceId", "sourceComponentId", "context", "timestamp"}
        or a.get("name") != "createCase"
        or not valid_timestamp(a.get("timestamp"))
        or a["surfaceId"] != ident
        or a.get("sourceComponentId") != "create"
        or not isinstance(ctx, dict)
        or set(ctx) != {"operationId", "reason"}
        or not isinstance(ctx.get("operationId"), str)
        or not ctx["operationId"]
        or not isinstance(ctx.get("reason"), str)
        or not 2 <= len(ctx["reason"].strip()) <= 2000
    ):
        raise HTTPException(422, "事件与授权界面不匹配，或未填写问题依据。")

    done = _confirmed_case(db, row)
    if done:
        if done.actor == u["id"] and done.matches(ctx["operationId"], ctx["reason"]):
            return done.result
        raise HTTPException(409, "该草稿已有问题单，本次依据未写入。")

    def save():
        if ctx["operationId"] != expected["operationId"]:
            raise HTTPException(
                409, "证据、授权或操作已变化，请重新核对当前界面后再确认。"
            )
        case = create_case(
            db,
            u,
            Issue(
                sample_id=row["sample_id"],
                title="从对照证据发现的问题",
                reason=ctx["reason"],
            ),
        )
        audit(db, u, "agent.confirm", ident, {"case": case["id"]})
        return _case_receipt(ident, case["id"])

    # Issue stores a stripped reason. Bind retries to that same persisted text.
    normalized = {"operationId": ctx["operationId"], "reason": ctx["reason"].strip()}
    return once(db, {**u, "delegate_id": "surface"}, ident, normalized, save)
