"""Scoped follow-ups, authorized successor snapshots and independent re-evaluations."""

from datetime import date, datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, ValidationError, model_validator

from . import delivery_hooks, opt_runner, opt_store
from .core import dump, load, now, pooled_read, uid, visible_sample
from .delivery_store import (
    DB,
    Command,
    Day,
    Key,
    Strict,
    Text,
    U,
    Version,
    change,
    events,
    human,
    once,
    person,
    review_item,
    stamp,
    today,
)

router = APIRouter()
DONE = ("linked", "resolved", "dismissed")
# Use the same predicate for the partial index and its authorized reads.
OPEN_STATUS = "status NOT IN ('linked','resolved','dismissed')"


def init(db):
    db.executescript(f"""
    CREATE TABLE IF NOT EXISTS delivery_appendices(
        tenant TEXT,run_id TEXT,payload TEXT,actor TEXT,reviewer TEXT,at TEXT,
        PRIMARY KEY(tenant,run_id),CHECK(actor<>reviewer));
    CREATE TABLE IF NOT EXISTS delivery_successors(
        tenant TEXT,prior TEXT,work TEXT,successor TEXT,reason TEXT,at TEXT,
        PRIMARY KEY (tenant,prior),UNIQUE(tenant,successor));
    CREATE INDEX IF NOT EXISTS delivery_work_ref ON delivery_work(tenant,source,origin,kind);
    CREATE INDEX IF NOT EXISTS delivery_open_work ON delivery_work(tenant,due,updated_at DESC)
      WHERE {OPEN_STATUS};
    """)


def approval_alerts(db, tenant_id=None):
    from .optimization import approval_queue

    tenants = (
        [(tenant_id,)]
        if tenant_id
        else db.execute(
            "SELECT DISTINCT tenant FROM opt_runs WHERE state='approval'"
        ).fetchall()
    )
    for (tenant,) in tenants:
        for rid, state in approval_queue(db, tenant).items():
            if state in ("current", "superseded"):
                continue
            with review_item(db, "审批计划"):
                run = opt_store.fetch(db, tenant, rid)
                if (
                    run
                    and run.get("id") == rid
                    and run.get("config")
                    and run.get("created_by")
                ):
                    delivery_hooks.optimization(db, tenant, run, eligibility=state)


@router.post("/work/recheck")
def recheck(body: Command, u=U, db=DB):
    """On-demand equivalent of the approval sweep, scoped to the signed-in tenant."""
    human(u, "fde")

    def perform():
        approval_alerts(db, u["tenant"])
        return {"at": now()}

    return once(db, u, body, "approval-recheck", perform)


def revisit(db):
    """Bring due observations back to the inbox once, with the original deadline."""
    from .delivery_store import system

    for row in db.execute(
        """SELECT * FROM delivery_work WHERE status='observing' AND due<=?
        AND (kind!='promotion' OR json_extract(payload,'$.proposal')='deferred'
          OR julianday(json_extract(payload,'$.matures'))<=julianday(?))""",
        (today(), now()),
    ).fetchall():
        change(
            db,
            system(row["tenant"]),
            row,
            "open",
            "due",
            note="已到约定复查日，请核对最新依据。",
        )


def _allowed(db, u, item, cache=None):
    if not item or item["mode"] == "full" and u["mode"] != "full":
        return False
    if item["access"] == "private" and u["id"] != item["owner"]:
        return False
    if (
        u["role"] != "fde"
        and item["access"] != "shared"
        and not (u["role"] == "approver" and item["status"] == "authorization")
    ):
        return False
    # Cache only inside one authorized queue request. A debug report may have
    # hundreds of affected cases and several MiB of private input rows.
    source = item["source"]
    key = (
        source,
        item["origin"] if source in ("optimization", "mapping") else item["current"],
    )
    if source == "voice":
        meta = load(item["payload"])
        key = ("voice", meta["project"], meta["version"])
    if cache is not None and key in cache:
        return cache[key]
    try:
        if source == "optimization":
            run = opt_store.fetch(db, u["tenant"], item["origin"])
            if opt_runner.restricted(db, u["tenant"], run):
                raise HTTPException(404)
        if source == "debug":
            from . import debug_workspace as debug

            row = db.execute(
                "SELECT target,binding FROM debug_runs WHERE tenant=? AND id=? AND author=?",
                (u["tenant"], item["current"], u["id"]),
            ).fetchone()
            if not row or not debug._valid(row, debug._targets(db, u)):
                raise HTTPException(404)
        if source == "mapping":
            from .delivery_site import mapping

            mapping(db, u, item["origin"])
        if source == "voice":
            from .voice_assessment_runs import _scope

            _scope(db, u, meta["project"], meta["version"])
    except HTTPException:
        allowed = False
    else:
        allowed = True
    if cache is not None:
        cache[key] = allowed
    return allowed


def lookup(db, u, ident):
    item = db.execute(
        "SELECT * FROM delivery_work WHERE tenant=? AND id=?", (u["tenant"], ident)
    ).fetchone()
    if not _allowed(db, u, item):
        raise HTTPException(404, "该待办不存在或超出当前接入范围。")
    return item


def present(db, u, row, *, detail=False):
    result = {
        k: row[k]
        for k in (
            "id",
            "kind",
            "source",
            "origin",
            "current",
            "owner",
            "status",
            "revision",
            "due",
            "reason",
            "updated_at",
        )
    }
    result["overdue"] = row["status"] not in DONE and row["due"] < today()
    metadata = load(row["payload"])
    if u["role"] != "fde":
        metadata = {
            k: metadata[k]
            for k in ("version", "increase", "requester", "proposal", "requested")
            if k in metadata
        }
    if u["role"] == "approver" and row["status"] == "authorization":
        metadata["supplements"] = [
            {k: v for k, v in x.items() if k not in ("sample_id", "request_id")}
            for x in load(row["payload"]).get("adjustment", {}).get("supplements", [])
        ]
    result["payload"] = metadata
    if detail and u["role"] == "fde":
        result["events"] = events(db, u["tenant"], "work", row["id"])
        if row["source"] == "debug":
            from . import debug_workspace as debug

            _, cases = debug._read_run(db, u, debug._targets(db, u), row["current"])
            result["case_id"] = next(
                (
                    x["case_id"]
                    for x in cases
                    if stamp(x["case_id"]) == metadata["case"]
                ),
                None,
            )
        if row["source"] == "optimization":
            r = opt_store.fetch(db, u["tenant"], row["origin"])
            result["run"] = dict(
                state=r["state"],
                name=r["config"]["name"],
                version=r["version"],
                budget=r["config"]["max_replays"],
                rounds=r["config"]["max_rounds"],
                requests=[
                    dict(
                        request,
                        revision=sample["revision"],
                        local=sample["source_target"] == "local",
                    )
                    for request in r.get("evidence_requests", [])
                    for sample in r["snapshot"]
                    if sample["id"] == request["sample_id"]
                ]
                if row["kind"] == "evidence"
                else [],
            )
    return result


OPEN_ITEMS = f"""SELECT id,reason,due,mode,access,owner,status,source,origin,current,
       CASE WHEN source='voice' THEN payload END AS payload
    FROM delivery_work WHERE tenant=? AND {OPEN_STATUS} ORDER BY due,updated_at DESC,rowid"""


def open_summary(db, u, *, limit=0):
    """Recheck every visible open item, never read closed history or send raw payloads."""
    cache = {}
    first = []
    count = 0
    current = today()
    for item in db.execute(OPEN_ITEMS, (u["tenant"],)).fetchall():
        if not _allowed(db, u, item, cache):
            continue
        count += 1
        if count <= limit:
            first.append(
                dict(
                    id=item["id"],
                    reason=item["reason"],
                    status=item["status"],
                    owner=item["owner"],
                    due=item["due"],
                    overdue=item["due"] < current,
                )
            )
    return {"items": first, "open": count}


@router.get("/work", dependencies=[Depends(pooled_read)])
def queue(u=U, db=DB, *, summary: bool = False):
    human(u, "fde", "approver", "auditor")
    if summary:
        return open_summary(db, u, limit=4)
    cache: dict[tuple, bool] = {}
    items = [
        present(db, u, r)
        for r in db.execute(
            """SELECT * FROM delivery_work WHERE tenant=? ORDER BY status IN ('linked','resolved','dismissed'),due,updated_at DESC,rowid""",
            (u["tenant"],),
        ).fetchall()
        if _allowed(db, u, r, cache)
    ]
    return {"items": items, "open": sum(i["status"] not in DONE for i in items)}


@router.get("/work/{ident}")
def read(ident: str, u=U, db=DB):
    human(u, "fde", "approver", "auditor")
    return present(db, u, lookup(db, u, ident), detail=True)


class Supplement(Strict):
    sample_id: Key
    request_id: Key
    revision: Version
    reference: Text
    occurred_at: Key
    visible_at: Key
    replied_at: Key
    status: Literal["CONFIRMED", "REJECTED", "PENDING"]
    claim: bool

    @model_validator(mode="after")
    def chronology(self):
        stamps = [
            datetime.fromisoformat(x)
            for x in (self.occurred_at, self.visible_at, self.replied_at, now())
        ]
        if any(t.tzinfo is None for t in stamps) or stamps != sorted(stamps):
            raise ValueError("请提供带时区的发生、可见和回复时刻，禁止事后证据回流。")
        return self


class Adjust(Strict):
    supplements: list[Supplement] | None = Field(None, min_length=1, max_length=500)
    max_replays: int | None = Field(None, ge=1, le=2000)
    max_rounds: int | None = Field(None, ge=1, le=3)
    objective: Literal["reply.success.condition", "dialogue.date"] | None = None
    sample_ids: list[Key] | None = Field(None, min_length=1, max_length=500)


class Handle(Command):
    revision: Version
    action: Literal[
        "assign",
        "observe",
        "dismiss",
        "resolve",
        "reopen",
        "rebuild",
        "authorize",
        "deny",
        "cancel",
        "rerun",
        "watch",
    ]
    note: Text
    owner: Key | None = None
    due: Day | None = None
    adjustment: Adjust | None = None
    confirmation: Key | None = None


def _preview(db, u, item, adjust):
    if item["source"] != "optimization" or item["kind"] in (
        "promotion",
        "case",
        "rollback",
        "date_acceptance",
    ):
        raise HTTPException(409, "请使用本待办对应的复验流程。")
    if opt_store.superseded(db, u["tenant"], item["origin"]):
        raise HTTPException(409, "已有后继快照，请从新任务继续核对。")
    old = opt_store.fetch(db, u["tenant"], item["origin"])
    if old["state"] in (
        "running",
        "staged",
        "reconcile",
        "approved",
        "candidate",
        "ready",
    ):
        raise HTTPException(409, "原任务仍可执行，请先完成或停止原任务。")
    cfg = {
        **old["config"],
        **adjust.model_dump(exclude_none=True, exclude={"supplements"}),
    }
    additions = [s.model_dump() for s in adjust.supplements or []]
    previous = db.execute(
        "SELECT payload FROM delivery_appendices WHERE tenant=? AND run_id=?",
        (u["tenant"], old["id"]),
    ).fetchone()
    supplements = (load(previous[0]) if previous else []) + additions
    if additions and (
        item["kind"] != "evidence" or old.get("field") != "reply.success.condition"
    ):
        raise HTTPException(409, "只能在原回复缺证待办中补充人工核验凭据。")
    cfg.setdefault("objective", old.get("field"))
    if old.get("field") and cfg["objective"] != old["field"]:
        raise HTTPException(409, "后继快照必须保留原目标。")
    if not cfg["objective"]:
        raise HTTPException(422, "请先选择明确目标。")
    if issue := cfg.get("issue"):
        current = db.execute(
            "SELECT version,sample_id FROM cases WHERE tenant=? AND id=?",
            (u["tenant"], issue["id"]),
        ).fetchone()
        if not current:
            raise HTTPException(409, "原问题单已不可用。")
        visible_sample(db, u["tenant"], current["sample_id"])
        cfg["issue"] = {**issue, "version": current["version"]}
    try:
        plan = opt_runner.Plan.model_validate(cfg)
    except ValidationError as exc:
        raise HTTPException(
            409, "旧版任务参数无法直接复用，请重新核实任务范围。"
        ) from exc
    cfg = plan.model_dump()
    fresh = opt_runner.make_run(db, u, plan, supplements=supplements)
    if sorted(x["request_id"] for x in old["snapshot"]) != sorted(
        x["request_id"] for x in fresh["snapshot"]
    ):
        raise HTTPException(
            409, "后继任务须覆盖相同的请求，不可删除缺证样本或换用其他请求。"
        )

    def domains(r):
        return [(s["target_id"], s["environment"]) for s in r["source_scopes"]]

    if not old.get("source_scopes") or domains(old) != domains(fresh):
        raise HTTPException(409, "样本目标或环境已变化，请核对授权后另建任务。")
    changed = (
        old["snapshot_digest"] != fresh["snapshot_digest"]
        or old.get("objective_digest") != fresh.get("objective_digest")
        or old.get("evidence_receipt") != fresh.get("evidence_receipt")
        or old["config"].get("issue") != cfg.get("issue")
    )
    if item["kind"] in ("date", "evidence") and not changed:
        raise HTTPException(409, "来源尚无新证据，不能原样重试。")
    if item["kind"] == "evidence" and len(fresh["evidence_requests"]) >= len(
        old["evidence_requests"]
    ):
        raise HTTPException(409, "缺证尚未减少，请先补齐可判依据。")
    if old["state"] == "stable" and not changed:
        raise HTTPException(409, "稳定样本没有新依据。")
    increase = any(cfg[k] > old["config"][k] for k in ("max_replays", "max_rounds"))
    if item["kind"] == "budget" and not (changed or increase):
        raise HTTPException(409, "请调整额度或提供新证据，原预算保持冻结。")
    confirmation = stamp(
        [
            u["tenant"],
            item["id"],
            old["version"],
            fresh["config"],
            fresh["snapshot_digest"],
            fresh["workflow"]["digest"],
            fresh.get("objective_digest"),
            fresh.get("evidence_receipt"),
        ]
    )
    return (plan, supplements), dict(
        confirmation=confirmation,
        samples=len(fresh["snapshot"]),
        known=fresh["baseline"]["known"],
        missing=len(fresh["evidence_requests"]),
        changed=changed,
        increase=increase,
        issue=cfg.get("issue"),
        max_replays=cfg["max_replays"],
        max_rounds=cfg["max_rounds"],
        scope=domains(fresh),
        requires_review=bool(
            increase
            or supplements
            or old["state"] == "review"
            or old.get("gate")
            and not old["gate"]["passed"]
        ),
    )


@router.post("/work/{ident}/preview")
def preview(ident: str, body: Adjust, u=U, db=DB):
    human(u, "fde")
    item = lookup(db, u, ident)
    if item["owner"] != u["id"]:
        raise HTTPException(403, "请先指派给当前经办人。")
    return _preview(db, u, item, body)[1]


def _successor(db, u, item, body):
    if body.action == "authorize":
        payload = load(item["payload"])
        if item["status"] != "authorization" or u["id"] == payload["requester"]:
            raise HTTPException(409, "没有可独立批准的请求。")
        caller = person(db, u["tenant"], payload["requester"], "fde")
        adjust = Adjust.model_validate(payload["adjustment"])
        confirmed = payload["confirmation"]
    else:
        caller = u
        adjust = body.adjustment or Adjust()
        confirmed = body.confirmation
    (plan, supplements), preview = _preview(db, caller, item, adjust)
    if preview["confirmation"] != confirmed:
        raise HTTPException(409, "后继快照依据已变化，请重新预览并确认。")
    if preview["requires_review"] and body.action != "authorize":
        return change(
            db,
            u,
            item,
            "authorization",
            "request",
            note=body.note,
            extra=dict(
                confirmation=confirmed,
                requester=caller["id"],
                adjustment=adjust.model_dump(exclude_none=True),
                requested={
                    k: preview[k]
                    for k in (
                        "max_replays",
                        "max_rounds",
                        "samples",
                        "missing",
                        "increase",
                    )
                },
            ),
        )
    run = opt_runner.make_run(db, caller, plan, supplements=supplements)
    if supplements:
        db.execute(
            "INSERT INTO delivery_appendices VALUES (?,?,?,?,?,?)",
            (u["tenant"], run["id"], dump(supplements), caller["id"], u["id"], now()),
        )
    run["predecessor"] = {"run_id": item["origin"], "work_id": item["id"]}
    opt_store.persist(db, caller, run, "create")
    db.execute(
        "INSERT INTO delivery_successors VALUES(?,?,?,?,?,?)",
        (u["tenant"], item["origin"], item["id"], run["id"], body.note, now()),
    )
    for other in db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='optimization' AND origin=?
            AND kind IN ('evidence','budget','review','approval','scope','drift','observation','acceptance','date')
            AND status NOT IN ('dismissed','linked','resolved')""",
        (u["tenant"], item["origin"]),
    ).fetchall():
        change(
            db,
            u,
            other,
            "linked",
            "successor",
            note=body.note,
            extra={"successor": run["id"]},
        )
    return dict(id=item["id"], successor=run["id"])


def _selection(db, u, item):
    from . import voice_assessment_flow_jobs as jobs
    from . import voice_assessment_workflows as flows

    p = load(item["payload"])
    scope = (u["tenant"], p["project"], p["version"])
    workflow = jobs.get_workflow(db, scope, p["workflow"])
    _, picked = flows._selection(db, scope, workflow, now())
    # Counts alone can stay constant when the selected samples change.
    marker = stamp(
        [picked[s].get("input") or picked[s].get("run_id") for s in ("left", "right")]
    )
    return scope, p, picked, marker


def _rerun(db, u, item, note, *, automatic=False):
    from . import voice_assessment_flow_jobs as jobs

    scope, p, picked, marker = _selection(db, u, item)
    if automatic and p.get("selection") == marker:
        raise HTTPException(409, "当前补样未改变本工作流的选数。")
    if (
        any(not picked[s]["selected"] for s in ("left", "right"))
        or (
            picked["left"].get("run_id")
            and picked["left"]["run_id"] == picked["right"].get("run_id")
        )
        or picked.get("shared_available") == 0
    ):
        raise HTTPException(409, "仍缺两侧可配对证据，请补样后重试。")
    fresh = uid("recheck_")
    jobs.enqueue(db, scope, p["workflow"], fresh, u)
    # One fresh report can cover several metrics. Preserve each original job.
    for other in db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='voice' AND current=?
            AND status IN ('open','watch','verify','observing') AND owner=?""",
        (u["tenant"], item["current"], u["id"]),
    ).fetchall():
        q = load(other["payload"])
        if all(p[k] == q[k] for k in ("project", "version", "workflow")):
            change(db, u, other, "running", "rerun", note=note, extra={"next": fresh})
    return dict(id=item["id"], execution=fresh)


def resume_voice(db, tenant, project, version):
    """Only an explicit, one-shot follow-up can react to incoming samples."""
    for row in db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='voice' AND status='watch'
        AND json_extract(payload,'$.project')=? AND json_extract(payload,'$.version')=?""",
        (tenant, project, version),
    ).fetchall():
        try:
            user = person(db, tenant, row["owner"], "fde")
            current = lookup(db, user, row["id"])
            if current["status"] == "watch":
                _rerun(db, user, current, "补样后按经办人授权复验一次", automatic=True)
        except HTTPException:
            continue


def _handle(db, u, item, body):
    action = body.action
    if item["revision"] != body.revision:
        raise HTTPException(409, "待办已更新，请刷新。")
    if item["kind"] in ("promotion", "rollback", "date_acceptance"):
        raise HTTPException(409, "请使用专用的审批与回执操作。")
    if action in ("authorize", "deny"):
        human(u, "approver")
        if item["status"] != "authorization":
            raise HTTPException(409, "当前没有待审批事项。")
        if action == "deny":
            return change(db, u, item, "open", "deny", note=body.note)
        return _successor(db, u, item, body)
    human(u, "fde")
    if body.due:
        try:
            date.fromisoformat(body.due)
        except ValueError as exc:
            raise HTTPException(422, "请填写有效日期。") from exc
    if action == "reopen" and item["status"] in ("resolved", "dismissed"):
        return change(db, u, item, "open", action, note=body.note, due=body.due)
    if (
        action == "cancel"
        and item["status"] == "authorization"
        and item["owner"] == u["id"]
    ):
        return change(
            db,
            u,
            item,
            "open",
            action,
            note=body.note,
            extra={"requested": None, "adjustment": {}, "confirmation": None},
        )
    if item["status"] in (*DONE, "running", "authorization"):
        raise HTTPException(409, "本待办已处理或有在途回执。")
    if action == "assign":
        if item["access"] == "private" or not body.owner:
            raise HTTPException(409, "私人来源不可转派，其他待办请指定经办人。")
        person(db, u["tenant"], body.owner, "fde")
        return change(
            db,
            u,
            item,
            "open" if item["status"] == "watch" else item["status"],
            action,
            note=body.note,
            owner=body.owner,
            due=body.due,
        )
    if item["owner"] != u["id"]:
        raise HTTPException(403, "请先由当前经办人办理或重新指派。")
    if action == "rebuild":
        return _successor(db, u, item, body)
    if action == "rerun" and item["source"] == "voice":
        return _rerun(db, u, item, body.note)
    if (
        action == "watch"
        and item["source"] == "voice"
        and item["status"] in ("open", "observing")
    ):
        _, _, _, marker = _selection(db, u, item)
        return change(
            db, u, item, "watch", action, note=body.note, extra={"selection": marker}
        )
    if action == "resolve":
        if item["status"] != "verify":
            raise HTTPException(409, "尚无后续通过的复验依据，不能登记为解决。")
        return change(db, u, item, "resolved", action, note=body.note)
    if action == "dismiss":
        return change(db, u, item, "dismissed", action, note=body.note)
    if action == "observe" and body.due and body.due >= today():
        return change(db, u, item, "observing", action, note=body.note, due=body.due)
    raise HTTPException(422, "请选择当前待办适用的动作及期限。")


@router.post("/work/{ident}")
def handle(ident: str, body: Handle, u=U, db=DB):
    human(u, "fde", "approver")
    # Replaying an approval only returns the original opaque receipt.
    return once(
        db, u, body, ["work", ident], lambda: _handle(db, u, lookup(db, u, ident), body)
    )


def case_requests(db, u, cases):
    if not cases:
        return
    for row in db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND kind='case' AND
        json_extract(payload,'$.issue.id') IN (SELECT value FROM json_each(?)) ORDER BY created_at DESC""",
        (u["tenant"], dump(list(cases))),
    ):
        if _allowed(db, u, row):
            issue = load(row["payload"])["issue"]
            current = cases[issue["id"]]
            current.setdefault("delivery_requests", []).append(
                dict(
                    id=row["id"],
                    run=row["origin"],
                    version=issue["version"],
                    status=row["status"],
                    current=current["version"] == issue["version"]
                    and row["status"] not in DONE,
                )
            )


def case_result(db, u, ident, previous, state, detail):
    for item in db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND kind='case'
        AND json_extract(payload,'$.issue.id')=? AND json_extract(payload,'$.issue.version')=?
        AND status NOT IN ('linked','resolved','dismissed')""",
        (u["tenant"], ident, previous),
    ).fetchall():
        closed = state == "closed" and detail.get("evaluation_id")
        change(
            db,
            u,
            item,
            "resolved" if closed else "linked",
            "case_result",
            note="原问题单正式评测后关闭"
            if closed
            else "原问题单换版，不向新版本沿用旧结论",
            extra={
                "case_version": previous + 1,
                "evaluation": detail.get("evaluation_id"),
            },
        )
