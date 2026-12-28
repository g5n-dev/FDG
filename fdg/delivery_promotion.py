"""Disposition and externally supplied evidence. No production deployment adapter."""

from datetime import date, datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from . import opt_runner, opt_store, opt_target
from .core import dump, load, now
from .delivery_store import (
    DB,
    ZONE,
    person,
    Command,
    Day,
    Key,
    Strict,
    Text,
    U,
    change,
    events,
    human,
    once,
    receive,
    record,
    stamp,
    today,
)

router = APIRouter()
FINAL = ("rejected", "withdrawn", "trial", "confirmed", "rolled_back")
ACTIONS = {
    "adopt": ("pending", "deferred"),
    "reject": ("pending", "deferred"),
    "defer": ("pending", "deferred"),
    "withdraw": ("pending", "deferred", "adopted", "trial"),
    "receipt": ("adopted",),
    "verify": ("observing", "insufficient", "confirmed"),
    "rollback": ("observing", "insufficient", "confirmed", "regressed"),
    "confirm_rollback": ("rollback_reported",),
}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS delivery_proposals(
       tenant TEXT,run_id TEXT,revision INTEGER,status TEXT,payload TEXT,
       PRIMARY KEY(tenant,run_id));
    CREATE TABLE IF NOT EXISTS delivery_release_refs(
       tenant TEXT,receipt TEXT,run_id TEXT,action TEXT,
       PRIMARY KEY(tenant,receipt));
    """)


class Cohort(Strict):
    total: int = Field(ge=1, le=10**9)
    users: int = Field(ge=1, le=10**9)
    known: int = Field(ge=0, le=10**9)
    errors: int = Field(ge=0, le=10**9)
    lost: int = Field(ge=0, le=10**9)

    @model_validator(mode="after")
    def validate_counts(self):
        if (
            self.errors + self.lost > self.known
            or self.known > self.total
            or self.users > self.known
        ):
            raise ValueError("人数按可判独立用户计，错误和丢失确认不能超过可判量")
        return self


class Decision(Command):
    revision: int = Field(ge=0, lt=2**31)
    action: Literal[
        "adopt",
        "reject",
        "defer",
        "withdraw",
        "receipt",
        "verify",
        "rollback",
        "confirm_rollback",
    ]
    note: Text
    due: Day | None = None
    hours: int = Field(default=24, ge=1, le=24 * 365)
    version: Key | None = None
    reference: Text | None = None
    external_approval: Text | None = None
    at: Key | None = None
    control: Cohort | None = None
    treatment: Cohort | None = None


def _read(db, tenant, run_id):
    row = db.execute(
        "SELECT * FROM delivery_proposals WHERE tenant=? AND run_id=?", (tenant, run_id)
    ).fetchone()
    return load(row["payload"]) if row else {"revision": 0, "status": "pending"}


def _basis(db, user, rid):
    from .optimization import check_plan, valid_approval

    tenant = user["tenant"]
    r = opt_store.fetch(db, tenant, rid)
    if (
        user["mode"] != "full"
        or opt_runner.restricted(db, tenant, r)
        or r["state"] != "pending_promotion"
        or not r.get("proposal")
    ):
        raise HTTPException(404, "没有可访问的改善提案。")
    source = opt_target.observation_source(db, tenant, r)
    valid = True
    try:
        check_plan(db, tenant, r, launched=True)
        valid = bool(
            valid_approval(r)
            and r["restore"]["verified"]
            and r["restore"]["pct"] == 0
            and r["restore"]["operation_id"] == r["stage"]["operation_id"]
            and source in ("generated", "imported")
            and not opt_target.observation_mismatch(db, tenant, r)
        )
    except (HTTPException, KeyError, ValueError, TypeError):
        valid = False
    return r, source, valid


def disposition(db, user, ident):
    if user["mode"] != "full":
        return None
    p = _read(db, user["tenant"], ident)
    if not p["revision"]:
        return None
    try:
        _, _, valid = _basis(db, user, ident)
        if p["status"] not in ("rejected", "withdrawn", "rolled_back"):
            if not valid:
                return "stale"
            if p.get("approver"):
                person(db, user["tenant"], p["approver"], "approver")
            if p["status"] == "confirmed":
                person(db, user["tenant"], p["reviewer"], "approver")
        return p["status"]
    except HTTPException:
        return None


def verified(db, user, ident):
    _, source, valid = _basis(db, user, ident)
    p = _read(db, user["tenant"], ident)
    if not valid or source != "imported" or p["status"] != "confirmed":
        raise HTTPException(409, "发布凭据未获独立核实或当前依据有变。")
    person(db, user["tenant"], p["approver"], "approver")
    person(db, user["tenant"], p["reviewer"], "approver")
    return stamp(p)


def _instant(value):
    try:
        t = datetime.fromisoformat(value or "")
        if not t.tzinfo or t > datetime.fromisoformat(now()):
            raise ValueError
        return t.astimezone(timezone.utc)
    except (TypeError, ValueError) as exc:
        raise HTTPException(422, "请选择已经发生且含时区的实际回执时间。") from exc


def _assess(body, cfg):
    a, b = body.control, body.treatment
    if not a or not b:
        raise HTTPException(422, "请独立核实同一观察窗的两组可判人数和请求计数。")
    if any(m.users < cfg["min_users"] for m in (a, b)):
        return "insufficient"
    if any(
        m.lost
        or m.known * 100 < m.total * cfg["coverage_pct"]
        or (m.total - m.known) * 100 > m.total * cfg["max_handoff_pct"]
        for m in (a, b)
    ):
        return "regressed"
    return "confirmed" if b.errors * a.known < a.errors * b.known else "regressed"


def _work(db, u, r, p, body):
    tenant = u["tenant"]
    rid = r["id"]
    status = p["status"]
    if status == "regressed":
        receive(
            db,
            tenant,
            source="optimization",
            kind="rollback",
            scope=rid,
            ref=rid,
            access="shared",
            owner=r["created_by"],
            event=p["revision"],
            reason="复算未确认改善，请复查或核对外部回退回执",
        )
    rows = db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='optimization'
       AND origin=? AND kind IN ('promotion','rollback')""",
        (tenant, rid),
    ).fetchall()
    for row in rows:
        if row["kind"] == "rollback" and status != "rolled_back":
            continue
        state = (
            "resolved"
            if status in FINAL
            else "observing"
            if status in ("deferred", "observing")
            else "open"
        )
        change(
            db,
            u,
            row,
            state,
            body.action,
            note=body.note,
            due=p.get("due")
            or (date.fromisoformat(today()) + timedelta(days=3)).isoformat(),
            extra={"proposal": status, "matures": p.get("matures")},
        )


def _apply(db, u, rid, body):
    r, source, valid = _basis(db, u, rid)
    p = _read(db, u["tenant"], rid)
    action = body.action
    if p["revision"] != body.revision or p["status"] not in ACTIONS[action]:
        raise HTTPException(409, "提案状态或版本已变化，请核对最新回执。")
    if action in ("receipt", "rollback", "withdraw"):
        human(u, "fde")
        if u["id"] != r["created_by"]:
            raise HTTPException(403, "请由原发起人登记。")
    else:
        human(u, "approver")
        if u["id"] == r["created_by"]:
            raise HTTPException(403, "必须经独立业务审批。")
    if action in ("adopt", "receipt", "verify") and not valid:
        raise HTTPException(409, "原始来源、问题单或统计回执已变化，暂停推进。")
    if action in ("receipt", "verify"):
        person(db, u["tenant"], p["approver"], "approver")
    if action == "adopt":
        p.update(
            status="trial" if source == "generated" else "adopted",
            approved_at=now(),
            approver=u["id"],
            hours=body.hours,
        )
    elif action == "defer":
        try:
            if not body.due or date.fromisoformat(body.due) <= date.fromisoformat(
                today()
            ):
                raise ValueError
        except ValueError as exc:
            raise HTTPException(422, "搁置须指定未来复核日期。") from exc
        p.update(status="deferred", due=body.due)
    elif action == "reject":
        p.update(status="rejected")
    elif action == "withdraw":
        p.update(status="withdrawn")
    elif action == "confirm_rollback":
        p.update(status="rolled_back")
    else:
        if source != "imported" or not body.reference or not body.version:
            raise HTTPException(422, "需要独立外部版本及回执编号，演练不能登记为上线。")
        if not db.execute(
            "INSERT OR IGNORE INTO delivery_release_refs VALUES (?,?,?,?)",
            (u["tenant"], stamp(body.reference), rid, action),
        ).rowcount:
            raise HTTPException(409, "该外部回执已经登记，请核对历史。")
        at = _instant(body.at)
        if action == "receipt":
            if (
                not body.external_approval
                or body.external_approval == body.reference
                or at < datetime.fromisoformat(p["approved_at"])
            ):
                raise HTTPException(422, "请核对独立外部授权编号和采纳后的生效时间。")
            end = at + timedelta(hours=p["hours"])
            p.update(
                status="observing",
                version=body.version,
                started=at.isoformat(),
                matures=end.isoformat(),
                reference=body.reference,
                due=end.astimezone(ZONE).date().isoformat(),
                external_approval=body.external_approval,
            )
        elif action == "verify":
            if body.version != p["version"] or at < datetime.fromisoformat(
                p["matures"]
            ):
                raise HTTPException(409, "外部版本不符或观察窗未成熟。")
            if p.get("observed") and at <= datetime.fromisoformat(p["observed"]):
                raise HTTPException(409, "复验须晚于上次已审计的观察。")
            p.update(
                status=_assess(body, r["config"]),
                observed=at.isoformat(),
                reviewer=u["id"],
                review=body.reference,
            )
        elif action == "rollback":
            if (
                at < datetime.fromisoformat(p.get("observed", p["started"]))
                or body.version == p["version"]
            ):
                raise HTTPException(422, "请核对回退时间及恢复版本。")
            p.update(
                status="rollback_reported",
                rollback=body.reference,
                restored_version=body.version,
            )
    p["revision"] += 1
    p["updated_at"] = now()
    if p["status"] not in ("deferred", "observing"):
        p.pop("due", None)
    db.execute(
        "INSERT OR REPLACE INTO delivery_proposals VALUES(?,?,?,?,?)",
        (u["tenant"], rid, p["revision"], p["status"], dump(p)),
    )
    record(
        db,
        u,
        "proposal",
        rid,
        p["revision"],
        action,
        dict(
            status=p["status"],
            source=source,
            **body.model_dump(
                exclude_none=True, exclude={"operation", "action", "revision"}
            ),
        ),
    )
    _work(db, u, r, p, body)
    return dict(id=rid, revision=p["revision"], status=p["status"])


@router.get("/proposals/{rid}")
def read(rid: str, u=U, db=DB):
    human(u, "fde", "approver", "auditor")
    r, source, valid = _basis(db, u, rid)
    p = _read(db, u["tenant"], rid)
    mature = bool(
        p.get("matures")
        and datetime.fromisoformat(now()) >= datetime.fromisoformat(p["matures"])
    )
    if p.get("approver") and p["status"] not in ("withdrawn", "rolled_back"):
        try:
            person(db, u["tenant"], p["approver"], "approver")
            if p["status"] == "confirmed":
                person(db, u["tenant"], p["reviewer"], "approver")
        except HTTPException:
            valid = False
    actions = [
        a
        for a, states in ACTIONS.items()
        if p["status"] in states
        and (a != "verify" or mature)
        and (valid or a not in ("adopt", "receipt", "verify"))
        and (
            u["role"] == "fde" and u["id"] == r["created_by"]
            if a in ("receipt", "rollback", "withdraw")
            else u["role"] == "approver" and u["id"] != r["created_by"]
        )
    ]
    return dict(
        p,
        run=rid,
        source=source,
        valid=valid,
        published=False,
        actions=actions,
        overdue=mature
        if p["status"] == "observing"
        else bool(p.get("due") and today() >= p["due"]),
        mature=mature,
        events=events(db, u["tenant"], "proposal", rid),
    )


@router.post("/proposals/{rid}")
def decide(rid: str, body: Decision, u=U, db=DB):
    human(u, "fde", "approver")
    receipt = once(db, u, body, ["proposal", rid], lambda: _apply(db, u, rid, body))
    return dict(read(rid, u, db), receipt=receipt)
