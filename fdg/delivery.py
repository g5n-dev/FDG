"""Tenant project delivery, immutable contract editions and versioned task receipts."""

from pathlib import Path
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import Field

from . import (
    delivery_dsl as dsl,
    delivery_evidence,
    delivery_hooks,
    delivery_dates,
    delivery_promotion,
    delivery_site,
    delivery_work,
)
from . import delivery_store as store
from . import delivery_tasks as model
from .core import dump, load, now, pooled_read, uid
from .delivery_store import (
    DB,
    Command,
    Key,
    Strict,
    U,
    Version,
    events,
    human,
    once,
    person,
    record,
    stamp,
    today,
)

router = APIRouter(prefix="/api/delivery", tags=["指标契约、任务与复测"])
router.include_router(delivery_work.router)
router.include_router(delivery_site.router)
router.include_router(delivery_promotion.router)
router.include_router(delivery_dates.router)


def init(db):
    store.init(db)
    delivery_work.init(db)
    delivery_site.init(db)
    delivery_promotion.init(db)
    delivery_dates.init(db)
    delivery_hooks.prepare_history(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS delivery_projects(
        tenant TEXT,id TEXT,customer TEXT,name TEXT,created_at TEXT,
        PRIMARY KEY(tenant,id),UNIQUE(tenant,customer,name));
    CREATE TABLE IF NOT EXISTS delivery_contracts(
        tenant TEXT,id TEXT,version INTEGER,revision INTEGER,state TEXT,number TEXT,project_id TEXT,
        mode TEXT,definition TEXT,runtime TEXT,created_at TEXT,updated_at TEXT,
        PRIMARY KEY(tenant,id,version),
        FOREIGN KEY(tenant,project_id) REFERENCES delivery_projects(tenant,id));
    CREATE UNIQUE INDEX IF NOT EXISTS delivery_current_version ON delivery_contracts(tenant,id,state)
      WHERE state IN ('active','draft');
    CREATE INDEX IF NOT EXISTS delivery_number ON delivery_contracts(tenant,number);
    CREATE INDEX IF NOT EXISTS delivery_recent
      ON delivery_contracts(tenant,updated_at DESC,version DESC,id DESC);
    CREATE TABLE IF NOT EXISTS delivery_signatures(
        tenant TEXT,receipt TEXT,contract TEXT,version INTEGER,
        PRIMARY KEY(tenant,receipt));
    """)


class Blueprint(Strict):
    format: Literal["fdg.delivery/v1"]
    definition: model.Contract


class Save(Command):
    definition: model.Contract
    id: Key | None = None
    version: Version | None = None
    revision: Version | None = None
    revise: bool = False


class OutcomePreview(Strict):
    revision: Version
    outcomes: model.Outcomes


class Action(Command):
    revision: Version
    action: Literal[
        "activate",
        "discard",
        "measure",
        "assess",
        "retract",
        "submit",
        "accept",
        "reject",
        "withdraw",
        "refresh",
    ]
    task: Key | None = None
    clause: Key | None = None
    measure: model.Measure | None = None
    outcomes: model.Outcomes | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    preview_digest: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{64}$", exclude_if=lambda v: v is None
    )
    evidence: model.Evidence | None = None
    note: str = Field(default="", max_length=500)


def _read(row):
    return dict(row, definition=load(row["definition"]), runtime=load(row["runtime"]))


def _get(db, u, ident, version):
    row = db.execute(
        """SELECT * FROM delivery_contracts WHERE tenant=? AND id=? AND version=?
         AND (mode='io' OR mode=?)""",
        (u["tenant"], ident, version, u["mode"]),
    ).fetchone()
    if not row:
        raise HTTPException(404, "契约版本不存在或不在授权范围。")
    return _read(row)


def _owner(db, u, contract):
    human(u, "fde")
    owner = contract["definition"]["owner"]
    if owner != u["id"]:
        active = db.execute(
            """SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id
            WHERE m.tenant=? AND u.id=? AND u.active=1 AND m.role='fde'""",
            (u["tenant"], owner),
        ).fetchone()
        if active:
            raise HTTPException(403, "只有契约负责人可执行此操作。")


def _check(contract, revision):
    if contract["revision"] != revision:
        raise HTTPException(409, "契约或任务已变化，请刷新后核对最新依据。")


def _update(db, u, c, action, detail):
    at = now()
    # After a scope upgrade, a new proof or a revised draft can reference
    # full-only material. Never expose that edition on a later downgrade.
    if u["mode"] == "full" and action not in ("archive", "invalidate"):
        c["mode"] = "full"
    if not db.execute(
        """UPDATE delivery_contracts SET state=?,mode=?,definition=?,runtime=?,revision=revision+1,
        updated_at=? WHERE tenant=? AND id=? AND version=? AND revision=?""",
        (
            c["state"],
            c["mode"],
            dump(c["definition"]),
            dump(c["runtime"]),
            at,
            u["tenant"],
            c["id"],
            c["version"],
            c["revision"],
        ),
    ).rowcount:
        raise HTTPException(409, "契约已被更新。")
    c.update(revision=c["revision"] + 1, updated_at=at)
    record(
        db,
        u,
        "contract",
        c["id"],
        c["version"],
        action,
        dict(detail, revision=c["revision"]),
    )
    return _receipt(c)


def _receipt(c):
    return {k: c[k] for k in ("id", "version", "revision")}


def _view(db, u, c, *, summary=False, people=None):
    allowed = (
        "id",
        "version",
        "revision",
        "state",
        "number",
        "project_id",
        "updated_at",
        "created_at",
    )
    result = {k: c[k] for k in allowed}
    spec = c["definition"]
    result.update({k: spec[k] for k in ("title", "project", "owner", "start", "end")})
    result["customer"] = spec.get("customer", "")
    if "north_star" in spec:
        result["metric_contract"] = True
        if goal := spec.get("north_star"):
            result["primary"] = {
                k: goal[k] for k in ("id", "metric", "threshold", "op")
            }
            result["guard_count"] = len(spec["guards"])
    if c["state"] in ("active", "archived"):
        progress = c["runtime"].get("frozen") or model.progress(db, u, c, people=people)
        if summary:
            result["progress"] = {
                k: v
                for k, v in progress.items()
                if k not in ("tasks", "report", "invalid")
            }
            result["agenda"] = [
                {
                    k: t[k]
                    for k in (
                        "id",
                        "name",
                        "due",
                        "weight",
                        "state",
                        "next_owner",
                        "overdue",
                    )
                }
                for t in progress["tasks"]
                if t["id"] in progress["next"] and c["state"] == "active"
            ]
            result["mine"] = sum(t["next_owner"] == u["id"] for t in result["agenda"])
            result["demo"] = progress["report"]["demo"]
            result["unavailable"] = progress["report"]["unavailable"]
            result["metrics_passed"] = progress["report"]["passed"]
            result["metrics_total"] = len(progress["report"]["items"])
            if "north_star" in spec:
                report = progress["report"]
                result["verdict"] = report["verdict"]
                if report["items"]:
                    first = report["items"][0]
                    result["metric_value"] = first["value"]
                    result["metric_unit"] = first["unit"]
                    result["metric_label"] = first["label"]
                    result["guard_failures"] = sum(
                        x["status"] == "fail" for x in report["items"][1:]
                    )
        else:
            result["progress"] = progress
    if not summary:
        result["definition"] = dsl.expand(spec)
        result["task_actions"] = {
            t["id"]: dsl.actions(u, c, t)
            for t in result.get("progress", {}).get("tasks", [])
        }
        result["events"] = events(db, u["tenant"], "contract", c["id"], c["version"])
        result["measures"] = c["runtime"].get("measures", {})
        if c["state"] == "draft" and (spec.get("voice") or "north_star" in spec):
            result["preview"] = model.metrics(db, u["tenant"], spec, c["runtime"])
    return result


def _members(db, tenant):
    return [
        dict(row)
        for row in db.execute(
            """SELECT u.id,u.name,m.role FROM memberships m JOIN users u ON u.id=m.user_id
        WHERE m.tenant=? AND u.active=1 AND m.role IN ('fde','approver') ORDER BY u.name,u.id""",
            (tenant,),
        )
    ]


_LIST = "SELECT * FROM delivery_contracts WHERE tenant=? AND (mode='io' OR mode=?)"
_ORDER = " ORDER BY updated_at DESC,version DESC,id DESC"
_CURRENT = " AND state IN ('active','draft')"
_PAGE_SIZE = 24


def _summaries(db, u, query, args, *, cursor=None, batch_size=128):
    """Keep live checks in the same snapshot without loading every stored proof."""
    people: dict = {}
    while True:
        where = " AND (updated_at,version,id) < (?,?,?)" if cursor else ""
        boundary = (
            [cursor[k] for k in ("updated_at", "version", "id")] if cursor else []
        )
        # Finish the outer query before evidence readers register SQLite functions.
        batch = db.execute(
            query + where + _ORDER + " LIMIT ?", [*args, *boundary, batch_size]
        ).fetchall()
        for row in batch:
            yield _view(db, u, _read(row), summary=True, people=people)
        if len(batch) < batch_size:
            return
        cursor = batch[-1]


def _totals(contracts):
    totals = dict(
        active=0, drafts=0, pending=0, overdue=0, signed=0, verified=0, failed=0
    )
    for item in contracts:
        if item["state"] == "draft":
            totals["drafts"] += 1
        elif item["state"] == "active":
            totals["active"] += 1
            totals["pending"] += item["mine"]
            totals["overdue"] += item["progress"]["overdue"]
            totals["signed"] += int(item["progress"]["fulfilled"])
            totals["verified"] += int(item["progress"].get("verified", False))
            totals["failed"] += int(not item["demo"] and item.get("verdict") == "fail")
    return totals


@router.get("/contracts", dependencies=[Depends(pooled_read)])
def directory(
    u=U,
    db=DB,
    *,
    q: Annotated[str, Query(max_length=600)] = "",
    state: Literal["", "draft", "active", "archived", "discarded", "mine", "late"] = "",
    current: bool = False,
    after: Key | None = None,
    version: Version | None = None,
):
    """Seek by the last authorized edition. Always search before limiting the page."""
    human(u, "fde", "approver", "auditor")
    if (after is None) != (version is None):
        raise HTTPException(422, "请同时提供上一页末尾的契约与版本。")
    cursor = _get(db, u, after, version) if after else None
    query = _LIST + (_CURRENT if current else "")
    args = [u["tenant"], u["mode"]]
    if q.strip():
        # SQLite's built-in lower() only covers ASCII. Treat % and _ literally.
        db.create_function("fdg_fold", 1, str.casefold, deterministic=True)
        query += """ AND instr(fdg_fold(json_extract(definition,'$.title') || ' ' ||
            number || ' ' || coalesce(json_extract(definition,'$.customer'),'') || ' ' ||
            json_extract(definition,'$.project') || ' ' ||
            coalesce(json_extract(definition,'$.north_star.metric'),'')), ?) > 0"""
        args.append(q.strip().casefold())
    if state in ("draft", "active", "archived", "discarded"):
        query += " AND state=?"
        args.append(state)
    elif state == "mine":
        query += " AND state='active'"
    elif state == "late":
        query += " AND state IN ('active','archived')"

    items: list[dict] = []
    for item in _summaries(
        db, u, query, args, cursor=cursor, batch_size=_PAGE_SIZE + 1
    ):
        if state == "mine" and not item["mine"]:
            continue
        if state == "late" and not item["progress"]["overdue"]:
            continue
        items.append(item)
        if len(items) > _PAGE_SIZE:
            break
    page = items[:_PAGE_SIZE]
    following = None
    if len(items) > _PAGE_SIZE:
        following = dict(after=page[-1]["id"], version=page[-1]["version"])
    result = dict(
        contracts=page,
        next=following,
        today=today(),
        members=_members(db, u["tenant"]),
    )
    # Only a complete, unfiltered set can be used for the dashboard counters.
    if current and not (following or after or q.strip() or state):
        result["totals"] = _totals(page)
    return JSONResponse(result)


@router.get("", dependencies=[Depends(pooled_read)])
def index(
    u=U,
    db=DB,
    *,
    section: Literal["all", "overview", "agenda", "editor", "navigation"] = "all",
    voice_project: Key | None = None,
):
    human(u, "fde", "approver", "auditor")
    voice: list[dict] = []
    if section in ("all", "editor") and u["mode"] == "full" and u["role"] == "fde":
        from .voice import METRICS

        for row in db.execute(
            """SELECT payload FROM voice_contracts v WHERE tenant=? AND version=(
            SELECT max(version) FROM voice_contracts x WHERE x.tenant=v.tenant AND x.project_id=v.project_id)
            ORDER BY created_at DESC""",
            (u["tenant"],),
        ):
            doc = load(row[0])
            voice.append(
                {
                    k: doc[k]
                    for k in (
                        "name",
                        "contract_no",
                        "project_id",
                        "version",
                        "start_date",
                        "end_date",
                        "demo",
                        "clause",
                    )
                }
            )
            if section == "editor":
                voice[-1].update(
                    min_calls=doc["min_calls"],
                    min_coverage=doc["min_coverage"],
                    goals=[
                        dict(
                            label=METRICS[g["key"]][0],
                            unit=METRICS[g["key"]][1],
                            op=METRICS[g["key"]][2],
                            threshold=g["threshold"],
                        )
                        for g in [doc["north_star"], *doc["guards"]]
                    ],
                )
    contracts: list[dict] = []
    args = (u["tenant"], u["mode"])
    if section == "overview":
        totals = _totals(_summaries(db, u, _LIST + _CURRENT, args))
        return JSONResponse(dict(totals=totals, today=today()))
    if section == "agenda":
        keys = ("id", "version", "title", "number", "customer", "agenda")
        contracts = [
            {k: item[k] for k in keys}
            for item in _summaries(db, u, _LIST + " AND state='active'", args)
            if item["agenda"]
        ]
    elif section == "all":
        contracts = list(_summaries(db, u, _LIST, args))
    elif section == "editor" and voice_project:
        # Use delivery_number for the selected voice contract. The editor
        # needs only links to existing editions, never their evidence.
        selected = next((v for v in voice if v["project_id"] == voice_project), None)
        if selected:
            contracts = [
                dict(row)
                for row in db.execute(
                    """SELECT id,version,state,number,json_extract(definition,'$.title') title,
                       json_extract(definition,'$.customer') customer,
                       json_extract(definition,'$.project') project
                       FROM delivery_contracts WHERE tenant=? AND number=? AND (mode='io' OR mode=?)"""
                    + _CURRENT
                    + _ORDER,
                    (u["tenant"], selected["contract_no"], u["mode"]),
                )
            ]
    return JSONResponse(
        dict(
            today=today(),
            members=_members(db, u["tenant"]),
            voice=voice,
            contracts=contracts,
        )
    )


@router.get("/contracts/{ident}/{version}", dependencies=[Depends(pooled_read)])
def detail(ident: str, version: Version, u=U, db=DB):
    human(u, "fde", "approver", "auditor")
    return _view(db, u, _get(db, u, ident, version))


@router.get(
    "/contracts/{ident}/{version}/workspace", dependencies=[Depends(pooled_read)]
)
def workspace(ident: str, version: Version, u=U, db=DB):
    """One authorized snapshot for a single contract page or evaluation."""
    contract = detail(ident, version, u, db)
    # The primary key already covers this lookup and the version ordering.
    # Never evaluate sibling contracts or read their evidence to build tabs.
    versions = [
        dict(row)
        for row in db.execute(
            """SELECT id,version,state FROM delivery_contracts
               WHERE tenant=? AND id=? AND (mode='io' OR mode=?)
               ORDER BY version DESC""",
            (u["tenant"], ident, u["mode"]),
        )
    ]
    return JSONResponse(
        dict(
            contract=contract,
            versions=versions,
            today=today(),
            members=_members(db, u["tenant"]),
            open=delivery_work.open_summary(db, u)["open"],
        )
    )


@router.get(
    "/contracts/{ident}/{version}/references/{task_id}/{kind}",
    dependencies=[Depends(pooled_read)],
)
def references(
    ident: str,
    version: Version,
    task_id: str,
    kind: str,
    u=U,
    db=DB,
    *,
    reference: Key | None = None,
):
    human(u, "fde")
    c = _get(db, u, ident, version)
    if c["state"] != "active":
        raise HTTPException(409, "请从生效版选择凭据。")
    task = next((t for t in c["definition"]["tasks"] if t["id"] == task_id), None)
    if not task or task["owner"] != u["id"]:
        raise HTTPException(403, "只有本版任务执行人可选择交付凭据。")
    if task["kind"] == "signoff" or task["evidence"] not in ("any", kind):
        raise HTTPException(422, "请选择约定的凭据来源。")
    if not any(
        t["id"] == task_id and t["state"] in ("ready", "returned")
        for t in model.progress(db, u, c)["tasks"]
    ):
        raise HTTPException(409, "请从可提交的任务选择凭据。")
    if reference is not None:
        # Check the selected run even when it is older than the recent list.
        # Ineligible results are still useful for diagnosing a regression.
        if kind != "debug" or not dsl.find(task, "comparison"):
            raise HTTPException(422, "请从版本对照任务核对调试报告。")
        try:
            basis = delivery_evidence.resolve(
                db, u, dict(kind=kind, reference=reference), c["definition"], task
            )
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            return dict(items=[], blocker=exc.detail)
        return dict(items=[dict(reference=reference, basis=basis)])
    return {"items": delivery_evidence.recent(db, u, c["definition"], task, kind)}


def _prepare(db, u, definition):
    tenant = u["tenant"]
    spec = definition.model_dump(by_alias=True)
    primary = None
    if "north_star" in spec:
        primary = (
            spec["north_star"]["metric"] if spec["north_star"] else "语音项目北极星"
        )
        spec["title"] = spec["title"] or primary
        spec["owner"] = spec["owner"] or u["id"]
        if spec["north_star"]:
            spec["collection"] = spec["collection"] or "requests"
        if not spec["number"]:
            identity = [
                spec["project"],
                spec["north_star"]["id"],
                primary,
                spec["start"],
            ]
            spec["number"] = "KPI-" + stamp(identity)[:12].upper()
    person(db, tenant, spec["owner"], "fde")
    if spec.get("voice"):
        if u["mode"] != "full":
            raise HTTPException(403, "当前工作区无权引用语音全期证据。")
        model.voice_contract(db, tenant, spec)
    if not spec["tasks"]:
        reviewer = next(
            (m["id"] for m in _members(db, tenant) if m["role"] == "approver"), None
        )
        if not reviewer:
            raise HTTPException(409, "本租户尚无可用的独立业务审批人。")
        clauses = [x["id"] for x in model.goals(spec)] + (
            ["voice"] if spec.get("voice") else []
        )
        spec["tasks"] = model.template(
            spec["start"],
            spec["end"],
            spec["owner"],
            reviewer,
            clauses,
            primary=primary,
        )
    return dsl.expand(spec)


@router.get("/example")
def example(u=U):
    human(u, "fde")
    path = Path(__file__).resolve().parents[1] / "examples" / "delivery.json"
    return Blueprint.model_validate_json(path.read_bytes()).model_dump(
        exclude_unset=True, by_alias=True
    )


@router.get("/example/comparison")
def comparison_example(u=U):
    human(u, "fde")
    return dict(baseline_version="v1", records=dsl.EXAMPLE_CASES)


@router.get("/example/outcomes")
def outcomes_example(u=U):
    human(u, "fde")
    path = Path(__file__).resolve().parents[1] / "examples" / "outcomes.json"
    return model.Outcomes.model_validate_json(path.read_bytes())


@router.post("/preview", dependencies=[Depends(pooled_read)])
def preview(body: Blueprint, u=U, db=DB):
    """Check a definition without creating a project, revision, or operation."""
    human(u, "fde")
    spec = _prepare(db, u, body.definition)
    _validate_plan(db, u, spec)
    return dict(format=body.format, definition=spec)


def _save(db, u, body):
    tenant = u["tenant"]
    spec = _prepare(db, u, body.definition)
    if body.id:
        previous = _get(db, u, body.id, body.version)
        _owner(db, u, previous)
        _check(previous, body.revision)
        if any(
            spec.get(k) != previous["definition"].get(k)
            for k in ("project", "customer", "number")
        ):
            raise HTTPException(409, "标识、所属项目和契约类型已绑定，请新建定义。")
        if not body.revise:
            if previous["state"] != "draft":
                raise HTTPException(409, "已冻结版本只能发起修订。")
            previous["definition"] = spec
            return _update(db, u, previous, "edit", {"definition": spec})
        if (
            previous["state"] != "active"
            or db.execute(
                "SELECT 1 FROM delivery_contracts WHERE tenant=? AND id=? AND state='draft'",
                (tenant, body.id),
            ).fetchone()
        ):
            raise HTTPException(409, "请从生效版发起修订，同一契约只能保留一份草案。")
        ident = body.id
        version = db.execute(
            "SELECT max(version)+1 FROM delivery_contracts WHERE tenant=? AND id=?",
            (tenant, ident),
        ).fetchone()[0]
        project = previous["project_id"]
    else:
        if body.version or body.revision or body.revise:
            raise HTTPException(422, "缺少修订来源。")
        if db.execute(
            "SELECT 1 FROM delivery_contracts WHERE tenant=? AND number=? AND state!='discarded'",
            (tenant, spec["number"]),
        ).fetchone():
            raise HTTPException(409, "该编号已登记，请在原契约内修订。")
        ident = uid("dc_")
        version = 1
        key = tenant, spec.get("customer", ""), spec["project"]
        db.execute(
            "INSERT OR IGNORE INTO delivery_projects VALUES(?,?,?,?,?)",
            (tenant, uid("dp_"), *key[1:], now()),
        )
        project = db.execute(
            "SELECT id FROM delivery_projects WHERE tenant=? AND customer=? AND name=?",
            key,
        ).fetchone()[0]
    at = now()
    db.execute(
        "INSERT INTO delivery_contracts VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            tenant,
            ident,
            version,
            1,
            "draft",
            spec["number"],
            project,
            u["mode"],
            dump(spec),
            "{}",
            at,
            at,
        ),
    )
    record(
        db,
        u,
        "contract",
        ident,
        version,
        "revise" if body.id else "create",
        dict(definition=spec, previous=body.version, revision=1),
    )
    return dict(id=ident, version=version, revision=1)


@router.post("/contracts")
def save(body: Save, u=U, db=DB):
    human(u, "fde")
    receipt = once(db, u, body, "contract", lambda: _save(db, u, body))
    return dict(
        _view(db, u, _get(db, u, receipt["id"], receipt["version"])), receipt=receipt
    )


def _validate_plan(db, u, definition):
    model.validate(db, u["tenant"], definition)
    dsl.check_bindings(db, u, definition)
    if u["mode"] != "full" and any(
        t["evidence"] in ("voice_job", "date", "mapping", "promotion")
        for t in definition["tasks"]
    ):
        raise HTTPException(422, "当前接入模式不支持指定的内部凭据，请调整任务来源。")


def _activate(db, u, c):
    definition = c["definition"]
    _validate_plan(db, u, definition)
    if definition.get("voice"):
        model.voice_contract(db, u["tenant"], definition)
    old = db.execute(
        "SELECT * FROM delivery_contracts WHERE tenant=? AND id=? AND state='active'",
        (u["tenant"], c["id"]),
    ).fetchone()
    if old:
        archived = _get(db, u, c["id"], old["version"])
        archived["runtime"]["frozen"] = model.progress(db, u, archived)
        archived["state"] = "archived"
        _update(db, u, archived, "archive", dict(successor=c["version"]))
    c["state"] = "active"
    return _update(
        db,
        u,
        c,
        "activate",
        dict(digest=stamp(definition), tasks=len(definition["tasks"])),
    )


def _compute_outcomes(db, u, c, batch):
    _owner(db, u, c)
    spec = c["definition"]
    if c["state"] != "active" or spec.get("collection") != "requests":
        raise HTTPException(409, "请从按业务请求评测的生效指标契约核对回执。")
    if not spec["start"] <= batch.through <= min(today(), spec["end"]):
        raise HTTPException(422, "统计截止日须在观察期内且不晚于今天。")
    measures, issues = model.aggregate(spec, batch)
    history = c["runtime"].get("measure_versions", {})
    for key, measure in measures.items():
        measure.update(actor=u["id"], revision=history.get(key, 0) + 1)
    report = model.metrics(db, u["tenant"], spec, dict(measures=measures))
    # Bind the unrounded counts, input rows and live revision to this actor.
    # Only the digest and per-metric totals enter the durable records.
    digest = stamp([u["tenant"], u["id"], _receipt(c), batch.model_dump(), report])
    return measures, dict(report=report, issues=issues, preview_digest=digest)


@router.post(
    "/contracts/{ident}/{version}/outcomes/preview",
    dependencies=[Depends(pooled_read)],
)
def preview_outcomes(ident: str, version: Version, body: OutcomePreview, u=U, db=DB):
    human(u, "fde")
    c = _get(db, u, ident, version)
    _check(c, body.revision)
    _, preview = _compute_outcomes(db, u, c, body.outcomes)
    return preview


def _assess(db, u, c, body):
    if not body.outcomes or not body.preview_digest:
        raise HTTPException(422, "请先预览本次回执和指标判定。")
    measures, preview = _compute_outcomes(db, u, c, body.outcomes)
    if preview["preview_digest"] != body.preview_digest:
        raise HTTPException(409, "回执或判定依据已变化，请重新预览。")
    runtime = c["runtime"]
    prior = runtime.get("measures", {})
    if all(
        key in prior
        and all(prior[key].get(k) == v for k, v in measure.items() if k != "revision")
        for key, measure in measures.items()
    ):
        raise HTTPException(409, "本批回执已登记。")
    runtime["measures"] = measures
    runtime["measure_versions"] = {
        key: value["revision"] for key, value in measures.items()
    }
    return dict(measures=measures, verdict=preview["report"]["verdict"])


def _measure(u, c, body):
    definition = c["definition"]
    runtime = c["runtime"]
    if definition.get("collection") == "requests":
        if body.action == "measure":
            raise HTTPException(422, "本版按请求评测，请提交同一批业务回执。")
        if body.clause or not body.note or not runtime.get("measures"):
            raise HTTPException(422, "撤回整批回执需填写原因，不能单独移除护栏。")
        runtime.pop("measures")
        return dict(note=body.note, batch=True)
    if body.clause not in {x["id"] for x in model.goals(definition)}:
        raise HTTPException(422, "请指定本版本可手工核验的指标，语音指标由原项目计算。")
    current = runtime.setdefault("measures", {})
    history = runtime.setdefault("measure_versions", {})
    item = body.measure
    if body.action == "measure":
        if not item or not definition["start"] <= item.through <= min(
            today(), definition["end"]
        ):
            raise HTTPException(422, "统计截止日须在考核期内且不晚于今天。")
        prior = current.get(body.clause)
        if prior and all(prior[k] == v for k, v in item.model_dump().items()):
            raise HTTPException(409, "该版证据已经登记。")
        result = dict(
            **item.model_dump(),
            actor=u["id"],
            at=now(),
            revision=history.get(body.clause, 0) + 1,
        )
        current[body.clause] = result
        history[body.clause] = result["revision"]
    elif not body.note or not current.pop(body.clause, None):
        raise HTTPException(422, "请确认待撤回的统计并填写原因。")
    return dict(clause=body.clause, measure=current.get(body.clause), note=body.note)


def _task_action(db, u, c, body, progress):
    runtime = c["runtime"]
    task = next((t for t in progress["tasks"] if t["id"] == body.task), None)
    if not task:
        raise HTTPException(404, "未找到本版任务。")
    key = task["id"]
    proofs = runtime.setdefault("proofs", {})
    detail = dict(task=key, note=body.note)
    if body.action == "submit":
        claim = model.submit(db, u, task, body.evidence, progress, c["definition"])
        if task["kind"] == "signoff":
            sig = (u["tenant"], stamp(body.evidence.reference))
            existing = db.execute(
                "SELECT contract,version FROM delivery_signatures WHERE tenant=? AND receipt=?",
                sig,
            ).fetchone()
            if existing and tuple(existing) != (c["id"], c["version"]):
                raise HTTPException(409, "该签收凭据已关联其他合同版本，请重新核实。")
            db.execute(
                "INSERT OR IGNORE INTO delivery_signatures VALUES (?,?,?,?)",
                (*sig, c["id"], c["version"]),
            )
        proofs[key] = dict(claim, at=now())
        runtime.get("returns", {}).pop(key, None)
        detail["claim"] = proofs[key]
    else:
        if not body.note:
            raise HTTPException(422, "请填写核验意见或原因。")
        if body.action == "withdraw":
            human(u, "fde")
            if u["id"] not in (c["definition"]["owner"], task["owner"]):
                raise HTTPException(403, "只有执行人或契约负责人可以撤回。")
            if key not in proofs:
                raise HTTPException(409, "该任务没有可撤回的凭据。")
        else:
            human(u, "approver")
            if task["reviewer"] != u["id"] or task["owner"] == u["id"]:
                raise HTTPException(403, "须由指定的独立验收人审核。")
            if task["state"] != "submitted":
                raise HTTPException(409, task["blocker"] or "当前没有可验收的交付物。")
        if body.action == "accept":
            proofs[key]["accepted"] = dict(actor=u["id"], at=now(), note=body.note)
            if task["kind"] == "review" and "north_star" in c["definition"]:
                runtime.pop("reopened", None)
            if task["kind"] == "signoff":
                runtime.pop("reopened", None)
                detail["external_receipt"] = proofs[key]["proof"]["reference"]
        else:
            _, dependencies = model.graph(c["definition"]["tasks"])
            detail["invalidated"] = model.revoke(
                runtime,
                [k for k, p in dependencies.items() if k == key or key in p],
                body.note,
            )
    return detail


def _act(db, u, c, body):
    _check(c, body.revision)
    action = body.action
    if action in ("activate", "discard"):
        _owner(db, u, c)
        if c["state"] != "draft":
            raise HTTPException(409, "仅可操作当前草稿。")
        if action == "activate":
            return _activate(db, u, c)
        c["state"] = "discarded"
        return _update(db, u, c, action, dict(note=body.note))
    if c["state"] != "active":
        raise HTTPException(409, "请在当前生效的契约版本上办理。")
    progress = model.progress(db, u, c)
    if action == "assess":
        detail = _assess(db, u, c, body)
        progress = model.progress(db, u, c)
    elif action in ("measure", "retract"):
        _owner(db, u, c)
        detail = _measure(u, c, body)
        progress = model.progress(db, u, c)
    elif action == "refresh":
        human(u, "fde", "approver")
        detail = {}
        if not progress["invalid"]:
            return _receipt(c)
    else:
        detail = _task_action(db, u, c, body, progress)
    if progress["invalid"]:
        detail["expired"] = model.revoke(
            c["runtime"], progress["invalid"], "引用依据变化，须重新核实"
        )
    return _update(db, u, c, action, detail)


@router.post("/contracts/{ident}/{version}")
def act(ident: str, version: Version, body: Action, u=U, db=DB):
    human(u, "fde", "approver")
    receipt = once(
        db,
        u,
        body,
        ["contract", ident, version],
        lambda: _act(db, u, _get(db, u, ident, version), body),
    )
    return dict(_view(db, u, _get(db, u, ident, version)), receipt=receipt)


def reconcile(db):
    """A late report invalidates affected acceptances even when the UI is closed."""
    delivery_hooks.import_history(db)
    delivery_work.approval_alerts(db)
    delivery_work.revisit(db)
    delivery_dates.reconcile(db)
    for row in db.execute("""SELECT c.* FROM delivery_contracts c JOIN tenants t ON t.id=c.tenant
        WHERE state='active' AND (c.mode='io' OR t.mode=c.mode) AND json_type(runtime,'$.proofs')='object'
        AND EXISTS (SELECT 1 FROM json_each(c.runtime,'$.proofs'))""").fetchall():
        with store.review_item(db, "合同任务"):
            c = _read(row)
            u = dict(store.system(c["tenant"]), mode=c["mode"])
            progress = model.progress(db, u, c)
            if progress["invalid"]:
                keys = model.revoke(
                    c["runtime"], progress["invalid"], "引用依据变化，须重新核实"
                )
                _update(db, u, c, "invalidate", dict(expired=keys))
