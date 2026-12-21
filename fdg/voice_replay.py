"""Project-scoped orchestration controls. No endpoint accepts executable code or destinations."""

from datetime import datetime, timezone
from typing import Literal
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from . import replay_engine as engine, replay_store as st, replay_tree
from .core import actor, audit, get_db, load, now, uid

router = APIRouter(prefix=st.BASE, tags=["语音评测任务"])
U, DB = Depends(actor), Depends(get_db)


def init(db):
    st.init(db)
    # Keep the original request separate from next_at, which advances with
    # every run. Pre-upgrade schedules have no recoverable first_at.
    db.execute("""CREATE TABLE IF NOT EXISTS replay_schedule_receipts(
        schedule TEXT PRIMARY KEY REFERENCES replay_schedules(id) ON DELETE CASCADE,
        first_at TEXT, revision INTEGER NOT NULL DEFAULT 1
    ) WITHOUT ROWID""")
    # Worker failures can pause a plan independently of a browser session.
    db.execute("""CREATE TRIGGER IF NOT EXISTS replay_schedule_transition
        AFTER UPDATE OF enabled ON replay_schedules WHEN NEW.enabled IS NOT OLD.enabled
        BEGIN
          INSERT INTO replay_schedule_receipts(schedule,revision) VALUES(NEW.id,2)
          ON CONFLICT(schedule) DO UPDATE SET revision=revision+1;
        END""")


class Subscribe(st.Strict):
    channel_id: st.Channel
    event: Literal["all", "attention"]
    confirm_live: bool = False
    confirmation_id: st.Confirmation | None = None


class Notify(st.Action):
    channel_id: st.Channel
    confirmation_id: st.Confirmation | None = None
    reviewed_delivery: str | None = Field(default=None, min_length=1, max_length=128)


class Share(st.Strict):
    days: int = Field(ge=1, le=30)
    include_breakdown: bool = True


class Schedule(st.Action):
    template_id: str = Field(min_length=1, max_length=100)
    minutes: int = Field(ge=5, le=43200)
    first_at: str = Field(default="", max_length=50)


class UpdateSchedule(st.DestinationConfirmation):
    revision: int = Field(ge=1)
    enabled: bool


def _extras(db, u, p, v):
    return dict(
        channels=st.choices(db, u, p, v),
        subscriptions=st.subscriptions(db, u["tenant"], p, v, u["id"]),
    )


def _job(db, u, p, v, task):
    st.scope(db, u, p, v)
    return st.get_job(db, u["tenant"], p, v, task)


def _owned(db, u, p, v, task, completed=True):
    row = _job(db, u, p, v, task)
    if row["actor"] != u["id"]:
        raise HTTPException(403, "只能管理本人创建的任务。")
    if completed and row["status"] != "completed":
        raise HTTPException(409, "请等待任务正常完成。")
    return row


@router.get("")
def listing(
    project_id: str,
    version: int,
    status: Literal["", "queued", "running", "completed", "failed", "cancelled"] = "",
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    st.scope(db, u, project_id, version)
    items, total = st.history(
        db, u["tenant"], project_id, version, status=status, limit=limit, offset=offset
    )
    return dict(items=items, total=total, **_extras(db, u, project_id, version))


@router.post("")
def start(project_id: str, version: int, body: st.Start, u=U, db=DB):
    return st.create(db, u, project_id, version, body)


@router.post("/subscriptions")
def subscribe(project_id: str, version: int, body: Subscribe, u=U, db=DB):
    st.scope(db, u, project_id, version)
    recipient = st.reviewed_version(
        db,
        u,
        project_id,
        version,
        body.channel_id,
        body.confirm_live,
        body.confirmation_id,
    )
    db.execute(
        """INSERT INTO replay_subs VALUES(?,?,?,?,?,?,?)
       ON CONFLICT(tenant,project,ver,actor,channel_id) DO UPDATE SET event=excluded.event""",
        (
            uid("sub_"),
            u["tenant"],
            project_id,
            version,
            u["id"],
            body.channel_id,
            body.event,
        ),
    )
    st.bind_subscription(db, u, project_id, version, body.channel_id, recipient)
    audit(
        db,
        u,
        "voice.replay.subscribe",
        project_id,
        dict(version=version, channel=body.channel_id, event=body.event),
    )
    return {"ok": True}


@router.post("/subscriptions/{sid}/delete")
def unsubscribe(project_id: str, version: int, sid: str, u=U, db=DB):
    st.scope(db, u, project_id, version)
    if not db.execute(
        "DELETE FROM replay_subs WHERE id=? AND tenant=? AND project=? AND ver=? AND actor=?",
        (sid, u["tenant"], project_id, version, u["id"]),
    ).rowcount:
        raise HTTPException(404, "订阅不存在。")
    audit(db, u, "voice.replay.unsubscribe", project_id, {"version": version})
    return {"ok": True}


def _template(row):
    if row["status"] not in st.DONE:
        raise HTTPException(409, "请选择已经结束的任务作为模板。")


@router.get("/schedules")
def schedules(project_id: str, version: int, u=U, db=DB):
    st.scope(db, u, project_id, version)
    params = dict(tenant=u["tenant"], p=project_id, v=version, a=u["id"])
    base = f"j.tenant=:tenant AND j.project=:p AND j.ver=:v AND j.actor=:a AND {st.VISIBLE_JOB}"
    templates = [
        dict(r)
        for r in db.execute(
            f"""SELECT j.id,json_extract(j.doc,'$.name') name,
        j.created,json_array_length(j.doc,'$.plan.channels') destinations,json_extract(j.doc,'$.plan.channels') channel_ids FROM replay_jobs j
        WHERE {base} AND j.status IN ('completed','failed','cancelled') ORDER BY j.created DESC LIMIT 100""",
            params,
        )
    ]
    items = [
        dict(r)
        for r in db.execute(
            f"""SELECT s.id,s.minutes,s.template,s.next_at,s.enabled,s.last_job,s.error,
        s.operation,r.first_at,coalesce(r.revision,1) AS revision,
        json_extract(j.doc,'$.name') name,json_array_length(j.doc,'$.plan.channels') destinations,json_extract(j.doc,'$.plan.channels') channel_ids
        FROM replay_schedules s JOIN replay_jobs j ON s.template=j.id
        AND s.tenant=j.tenant AND s.project=j.project AND s.ver=j.ver
        LEFT JOIN replay_schedule_receipts r ON s.id=r.schedule
        WHERE {base} AND s.actor=:a ORDER BY s.created DESC""",
            params,
        )
    ]
    for entry in templates + items:
        entry["channel_ids"] = load(entry["channel_ids"])
    return dict(
        templates=templates,
        items=items,
        channels=st.choices(db, u, project_id, version),
    )


@router.post("/schedules")
def schedule(project_id: str, version: int, body: Schedule, u=U, db=DB):
    template = _owned(db, u, project_id, version, body.template_id, False)
    first_at = ""
    if body.first_at:
        try:
            when = datetime.fromisoformat(body.first_at)
            if not when.tzinfo:
                raise ValueError
            first_at = when.astimezone(timezone.utc).isoformat()
        except (ValueError, OverflowError):
            raise HTTPException(422, "首次执行需指定带时区的未来时间。") from None
    prior = db.execute(
        """SELECT s.*,r.first_at FROM replay_schedules s
        LEFT JOIN replay_schedule_receipts r ON r.schedule=s.id
        WHERE s.tenant=? AND s.actor=? AND s.operation=?""",
        (u["tenant"], u["id"], body.operation),
    ).fetchone()
    if prior:
        if prior["first_at"] is None:
            raise HTTPException(
                409, "旧计划缺少首次执行时间，请核对原计划，勿重复创建。"
            )
        if (
            prior["project"],
            prior["ver"],
            prior["template"],
            prior["minutes"],
            prior["first_at"],
        ) != (project_id, version, body.template_id, body.minutes, first_at):
            raise HTTPException(
                409, "操作号已绑定其他计划或首次执行时间，请先核对已保存的计划。"
            )
        return {"id": prior["id"]}
    if first_at and first_at <= now():
        raise HTTPException(422, "首次执行需指定带时区的未来时间。")
    _template(template)
    at = first_at or st.future(60 * body.minutes)
    sid = uid("sched_")
    db.execute(
        """INSERT INTO replay_schedules VALUES(?,?,?,?,?,?,?,?,?,1,NULL,'',?)""",
        (
            sid,
            u["tenant"],
            project_id,
            version,
            u["id"],
            body.template_id,
            body.operation,
            body.minutes,
            at,
            now(),
        ),
    )
    db.execute(
        "INSERT INTO replay_schedule_receipts(schedule,first_at) VALUES(?,?)",
        (sid, first_at),
    )
    st.bind_schedule(db, u, sid, template, body)
    audit(
        db,
        u,
        "voice.replay.schedule",
        sid,
        dict(
            template=body.template_id,
            minutes=body.minutes,
            first_at=first_at,
            revision=1,
        ),
    )
    return {"id": sid}


@router.post("/schedules/{sid}/toggle")
def toggle(project_id: str, version: int, sid: str, body: UpdateSchedule, u=U, db=DB):
    st.scope(db, u, project_id, version)
    s = db.execute(
        """SELECT s.*,coalesce(r.revision,1) AS revision FROM replay_schedules s
           LEFT JOIN replay_schedule_receipts r ON r.schedule=s.id
           WHERE s.id=? AND s.tenant=? AND s.project=? AND s.ver=? AND s.actor=?""",
        (sid, u["tenant"], project_id, version, u["id"]),
    ).fetchone()
    if not s:
        raise HTTPException(404, "计划不存在。")
    same = bool(s["enabled"]) == body.enabled
    if s["revision"] != body.revision:
        if same and s["revision"] == body.revision + 1:
            return {"ok": True}
        raise HTTPException(409, "计划已变化，请刷新后重新核对。")
    if same:
        return {"ok": True}
    next_at = s["next_at"]
    if body.enabled:
        template = _owned(db, u, project_id, version, s["template"], False)
        _template(template)
        st.bind_schedule(db, u, sid, template, body)
        if next_at <= now():
            next_at = st.future(s["minutes"] * 60)
    db.execute(
        "UPDATE replay_schedules SET enabled=?,next_at=?,error='' WHERE id=?",
        (int(body.enabled), next_at, sid),
    )
    audit(
        db,
        u,
        "voice.replay.schedule.toggle",
        sid,
        dict(enabled=body.enabled, revision=s["revision"] + 1),
    )
    return {"ok": True}


@router.get("/shared/{share_id}")
def shared(project_id: str, version: int, share_id: str, u=U, db=DB):
    st.scope(db, u, project_id, version)
    row = db.execute(
        f"""SELECT * FROM replay_jobs j WHERE tenant=:tenant AND project=:p AND ver=:v
      AND status='completed' AND json_extract(doc,'$.share.id')=:key
      AND json_extract(doc,'$.share.expires_at')>:at AND {st.VISIBLE_JOB}""",
        dict(tenant=u["tenant"], p=project_id, v=version, key=share_id, at=now()),
    ).fetchone()
    if not row:
        raise HTTPException(404, "看板链接已失效或不可用。")
    st.owner(db, row)
    d = st.public(db, row)
    c = d["summary"].copy()
    if not d["share"]["include_breakdown"]:
        c.pop("issues", None)
    return dict(
        summary=c,
        created_at=d["created_at"],
        finished_at=d["finished_at"],
        expires_at=d["share"]["expires_at"],
        stale=d["stale"],
        verdict=d["verdict"],
        rule_version=d["rule_version"],
        baseline_source=d.get("baseline_source", "active"),
        min_labeled=d["plan"]["min_labeled"],
        checks=d["plan"]["checks"],
    )


@router.get("/{task}")
def detail(
    project_id: str,
    version: int,
    task: str,
    scope: Literal["all", "risk", "wrong", "unknown"] = "all",
    offset: int = Query(0, ge=0, le=2**31 - 1),
    limit: int = Query(25, ge=1, le=100),
    delivery_before: str | None = Query(None, min_length=1, max_length=128),
    delivery_after: str | None = Query(None, min_length=1, max_length=128),
    delivery_id: str | None = Query(None, min_length=1, max_length=128),
    u=U,
    db=DB,
):
    row = _job(db, u, project_id, version, task)
    selector = {
        "all": "1",
        "risk": "risk=1",
        "wrong": "wrong=1",
        "unknown": "unknown_label=1",
    }[scope]
    where = f"m.job=? AND m.wrong IS NOT NULL AND {selector}"
    total = db.execute(
        f"SELECT count(*) FROM replay_members m WHERE {where}", (task,)
    ).fetchone()[0]
    items = []
    for item in db.execute(
        f"""SELECT m.revision,m.output,c.title,c.external_id,
        CASE WHEN m.revision=0 THEN c.segments ELSE l.segments END AS segments
        FROM replay_members m JOIN voice_calls c ON c.sequence=m.pos AND c.tenant=?
        LEFT JOIN voice_labels l ON l.tenant=c.tenant AND l.call_id=c.id AND l.revision=m.revision
        WHERE {where} ORDER BY m.pos DESC LIMIT ? OFFSET ?""",
        (u["tenant"], task, limit, offset),
    ):
        items.append(replay_tree.transcript(item))
    deliveries, delivery_page = engine.delivery_history(
        db,
        row,
        u["id"],
        before=delivery_before,
        after=delivery_after,
        delivery_id=delivery_id,
    )
    return dict(
        task=st.public(db, row),
        items=items,
        total=total,
        deliveries=deliveries,
        delivery_page=delivery_page,
        delivery_checks=engine.delivery_checks(db, task, u["id"]),
        **_extras(db, u, project_id, version),
    )


@router.post("/{task}/retry")
def retry(project_id: str, version: int, task: str, body: st.Action, u=U, db=DB):
    return st.restart(db, u, _job(db, u, project_id, version, task), body)


@router.post("/{task}/cancel")
def stop(project_id: str, version: int, task: str, body: st.Action, u=U, db=DB):
    row = _job(db, u, project_id, version, task)
    st.cancel(db, u, row)
    return st.public(db, _job(db, u, project_id, version, task))


def make_report(db, u, row):
    d = load(row["doc"])
    if d["status"] != "completed":
        raise HTTPException(409, "任务尚未生成评测结果。")
    if not d["report"]:
        d["report"] = engine.report(d)
        st.persist(db, d)
        audit(db, u, "voice.replay.report", d["id"], {})
    return d["report"]


@router.post("/{task}/report")
def manual_report(project_id: str, version: int, task: str, u=U, db=DB):
    return {"report": make_report(db, u, _owned(db, u, project_id, version, task))}


@router.post("/{task}/share")
def share(project_id: str, version: int, task: str, body: Share, u=U, db=DB):
    row = _owned(db, u, project_id, version, task)
    d = load(row["doc"])
    d["share"] = dict(
        id=uid("view_"),
        expires_at=st.future(86400 * body.days),
        include_breakdown=body.include_breakdown,
    )
    st.persist(db, d)
    audit(db, u, "voice.replay.share", task, body.model_dump())
    return d["share"]


@router.post("/{task}/unshare")
def unshare(project_id: str, version: int, task: str, u=U, db=DB):
    d = load(_owned(db, u, project_id, version, task)["doc"])
    d["share"] = None
    st.persist(db, d)
    audit(db, u, "voice.replay.unshare", task, {})
    return {"ok": True}


@router.post("/{task}/notify")
def notify(project_id: str, version: int, task: str, body: Notify, u=U, db=DB):
    row = _owned(db, u, project_id, version, task)
    created = engine.enqueue(
        db,
        row,
        load(row["doc"]),
        u["id"],
        body.channel_id,
        "manual:" + body.operation,
        confirm_live=body.confirm_live,
        confirmation_id=body.confirmation_id,
        reviewed_delivery=body.reviewed_delivery,
    )
    if created:
        audit(
            db,
            u,
            "voice.replay.notify",
            task,
            {"channel": body.channel_id, "reviewed_delivery": body.reviewed_delivery},
        )
    return {"ok": True}
