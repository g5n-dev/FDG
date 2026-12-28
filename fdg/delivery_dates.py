"""Opt-in date remediation. The original handoff and every checkpoint stay immutable."""

from datetime import datetime
from typing import Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from . import date_acceptance, date_rules, opt_runner, opt_store
from .core import dump, load, now, visible_sample
from .delivery_store import (
    DB,
    Command,
    Key,
    Text,
    U,
    change,
    events,
    human,
    once,
    person,
    receive,
    record,
    review_item,
    stamp,
    system,
)
from .opt_objective import DATE
from .opt_rules import fingerprint
from .trajectory import matches

router = APIRouter()


def init(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS delivery_dates(
        tenant TEXT,run_id TEXT,revision INTEGER,actor TEXT,status TEXT,candidate TEXT,
        PRIMARY KEY(tenant,run_id,revision));
    """)


class DateAction(Command):
    action: Literal["submit", "accept", "reject", "withdraw"]
    revision: int = Field(ge=0, lt=2**31)
    note: Text
    version: Key | None = None
    anchor: Key | None = None
    timezone: Key | None = None
    acceptance: Literal["date-boundaries@1"] | None = None

    @model_validator(mode="after")
    def check(self):
        if self.action == "submit" and not self.version:
            raise ValueError("须填写修订版号")
        if self.anchor and (
            not self.timezone or datetime.fromisoformat(self.anchor).tzinfo is None
        ):
            raise ValueError("相对日期须提供含偏移量的对话时点和时区")
        if self.timezone:
            try:
                ZoneInfo(self.timezone)
            except ZoneInfoNotFoundError as exc:
                raise ValueError("时区不可识别") from exc
        return self


def _source(db, u, rid):
    from .optimization import _objective_review

    run = opt_store.fetch(db, u["tenant"], rid)
    if (
        run["field"] != DATE
        or u["mode"] != "full"
        or run.get("access_mode") != "full"
        or opt_runner.restricted(db, u["tenant"], run)
    ):
        raise HTTPException(404, "无可用日期任务。")
    digest = fingerprint([DATE, run["snapshot_digest"], run["objective_checks"]])
    return run, not opt_store.superseded(db, u["tenant"], rid) and digest == run.get(
        "objective_digest"
    ) and _objective_review(db, u, run)["current"]


def _assess(db, u, run, config):
    from .quality import current_rules

    checks = run["objective_checks"]
    samples = run["snapshot"]
    if not checks or len({p["sample_id"] for p in checks}) != len(samples):
        raise HTTPException(
            409, "每条样本都须提供原始日期检查点。请补齐金标或单独创建任务。"
        )
    if config["anchor"] and len(samples) != 1:
        raise HTTPException(409, "不同会话不得共用同一个时间锚点，请分开建任务。")
    rules = current_rules(db, u["tenant"], sorted({p["field"] for p in checks}))
    outputs = {}
    for sample in samples:
        row = visible_sample(db, u["tenant"], sample["id"])
        states = date_rules.replay(row["chat"], config["anchor"], config["timezone"])
        outputs[sample["id"]] = states if row["meta"].get("complete") else {}
    # The executor above never receives a human label or a subsequent correction.
    results = []
    gold = {}
    for check in checks:
        sid = check["sample_id"]
        if sid not in gold:
            item = db.execute(
                "SELECT expectation FROM gold WHERE tenant=? AND sample_id=? AND revision=?",
                (u["tenant"], sid, check["gold_version"]),
            ).fetchone()
            if not item:
                raise HTTPException(409, "原金标已不可用。")
            gold[sid] = load(item[0])
        field = check["field"]
        states = outputs[sid]
        turn = max((i for i in states if i <= check["turn"]), default=None)
        candidate = states.get(turn, (None, None))[
            0 if field in ("日期", "预约日期") else 1
        ]
        method = rules.get(field, {}).get("method", "exact")
        verdict = "unknown"
        if candidate is not None:
            try:
                verdict = (
                    "pass" if matches(candidate, gold[sid][field], method) else "fail"
                )
            except (TypeError, ValueError, ArithmeticError, RuntimeError):
                verdict = "unknown"
        results.append(dict(**check, proposed=candidate, after=verdict))
    return dict(
        total=len(results),
        fixed=sum(r["result"] == "fail" and r["after"] == "pass" for r in results),
        regressed=sum(r["result"] == "pass" and r["after"] != "pass" for r in results),
        unknown=sum(r["after"] == "unknown" for r in results),
        passed=all(r["after"] == "pass" for r in results)
        and any(r["result"] == "fail" for r in results),
        checks=results,
    )


def _latest(db, tenant, rid):
    row = db.execute(
        "SELECT candidate FROM delivery_dates WHERE tenant=? AND run_id=? ORDER BY revision DESC LIMIT 1",
        (tenant, rid),
    ).fetchone()
    return load(row[0]) if row else {"revision": 0, "status": "handoff"}


def _current(db, u, run, item):
    if not item["revision"]:
        return True
    if item["config"]["executor"] != date_rules.VERSION:
        return False
    try:
        person(db, u["tenant"], item["actor"], "fde")
        if item["status"] == "accepted":
            person(db, u["tenant"], item["reviewer"], "approver")
            if (
                item["actor"] == item["reviewer"]
                or item.get("gate") != date_acceptance.assess()
            ):
                return False
        return item["report"] == _assess(db, u, run, item["config"])
    except HTTPException:
        return False


def verified(db, user, ident):
    run, current = _source(db, user, ident)
    item = _latest(db, user["tenant"], ident)
    if not current or item["status"] != "accepted" or not _current(db, user, run, item):
        raise HTTPException(409, "日期继承尚无有效的独立验收。")
    return stamp(item)


def _signal(db, u, run, item, action, note):
    rid = run["id"]
    tenant = u["tenant"]
    if item["status"] == "pending":
        receive(
            db,
            tenant,
            source="optimization",
            kind="date_acceptance",
            scope=rid,
            ref=rid,
            owner=item["actor"],
            event=item["revision"],
            access="shared",
            reason="日期继承候选等待独立验收",
        )
    else:
        for row in db.execute(
            """SELECT * FROM delivery_work WHERE tenant=? AND origin=?
                AND kind IN ('date','date_acceptance') AND status!='linked'""",
            (tenant, rid),
        ).fetchall():
            status = (
                "resolved"
                if item["status"] == "accepted"
                else "dismissed"
                if row["kind"] == "date_acceptance"
                else "open"
            )
            change(
                db,
                u,
                row,
                status,
                action,
                note=note,
                extra={"date_revision": item["revision"]},
            )
    if item["status"] == "accepted" and (issue := run["config"].get("issue")):
        receive(
            db,
            tenant,
            source="optimization",
            kind="case",
            scope=rid,
            ref=rid,
            owner=item["actor"],
            reason="日期继承已独立验收，原问题单待正式复验",
            payload={"issue": issue},
        )


def _apply(db, u, rid, body):
    run, current = _source(db, u, rid)
    last = _latest(db, u["tenant"], rid)
    if last["revision"] != body.revision:
        raise HTTPException(409, "修订版已变化。")
    if body.action in ("submit", "accept") and not current:
        raise HTTPException(409, "金标、样本、规则或原问题单已变化，请重建。")
    if body.action == "submit":
        human(u, "fde")
        owner = db.execute(
            "SELECT owner FROM delivery_work WHERE tenant=? AND origin=? AND kind='date'",
            (u["tenant"], rid),
        ).fetchone()
        if u["id"] != (owner[0] if owner else run["created_by"]):
            raise HTTPException(403, "仅当前日期任务经办人可提交。")
        if (
            last["status"] in ("pending", "accepted")
            or db.execute(
                """SELECT 1 FROM delivery_dates
            WHERE tenant=? AND run_id=? AND json_extract(candidate,'$.config.version')=?""",
                (u["tenant"], rid, body.version),
            ).fetchone()
        ):
            raise HTTPException(409, "请先撤回已有修订，并使用新的版本编号。")
        cfg = dict(
            version=body.version,
            executor=date_rules.VERSION,
            anchor=body.anchor,
            timezone=body.timezone,
            acceptance=body.acceptance,
        )
        report = _assess(db, u, run, cfg)
        item = dict(
            config=cfg,
            actor=u["id"],
            report=report,
            status="pending" if report["passed"] and body.acceptance else "handoff",
        )
    else:
        item = last.copy()
        if body.action == "withdraw":
            human(u, "fde")
            if u["id"] != last.get("actor") or last["status"] == "withdrawn":
                raise HTTPException(403, "仅提交人可撤回本次修订。")
            item.update(status="withdrawn")
        else:
            human(u, "approver")
            if last["status"] != "pending" or last["actor"] == u["id"]:
                raise HTTPException(409, "无可独立验收的修订。")
            item.update(reviewer=u["id"], status="rejected")
            if body.action == "accept":
                author = person(db, u["tenant"], last["actor"], "fde")
                if (
                    not _current(db, author, run, last)
                    or not last["report"]["passed"]
                    or last["config"]["acceptance"] != date_acceptance.REVISION
                ):
                    raise HTTPException(409, "修订或验收配置已变化。")
                gate = date_acceptance.assess()
                item.update(
                    gate=gate, status="accepted" if gate["passed"] else "failed"
                )
    item.update(revision=last["revision"] + 1, at=now(), note=body.note)
    return _store(db, u, run, item, body.action)


def _store(db, u, run, item, action):
    rid = run["id"]
    db.execute(
        "INSERT INTO delivery_dates VALUES (?,?,?,?,?,?)",
        (u["tenant"], rid, item["revision"], u["id"], item["status"], dump(item)),
    )
    record(
        db,
        u,
        "date",
        rid,
        item["revision"],
        action,
        dict(
            status=item["status"], version=item["config"]["version"], note=item["note"]
        ),
    )
    _signal(db, u, run, item, action, item["note"])
    return dict(id=rid, revision=item["revision"])


def reconcile(db):
    """Keep the original independent receipt, append a stale version and reopen only its work."""
    for row in db.execute("""
        SELECT d.* FROM delivery_dates d WHERE d.status IN ('accepted','pending')
        AND NOT EXISTS (SELECT 1 FROM delivery_dates n WHERE n.tenant=d.tenant
            AND n.run_id=d.run_id AND n.revision>d.revision)
    """).fetchall():
        with review_item(db, "日期复验"):
            item = load(row["candidate"])
            u = system(row["tenant"])
            run = opt_store.fetch(db, u["tenant"], row["run_id"])
            try:
                author = person(db, u["tenant"], item["actor"], "fde")
                _, current = _source(db, author, row["run_id"])
                if current and _current(db, author, run, item):
                    continue
            except HTTPException:
                pass
            item.update(
                status="stale",
                revision=row["revision"] + 1,
                at=now(),
                note="原日期检查点、规则或人员授权已变化，须重新复验。",
            )
            _store(db, u, run, item, "invalidate")


@router.get("/dates/{rid}")
def read(rid: str, u=U, db=DB):
    human(u, "fde", "approver", "auditor")
    run, current = _source(db, u, rid)
    item = _latest(db, u["tenant"], rid)
    valid = current and (item["status"] == "stale" or _current(db, u, run, item))
    if u["role"] != "fde" and item["revision"]:
        item["report"].pop("checks", None)
    return dict(
        item,
        run=rid,
        valid=valid,
        executor=date_rules.VERSION,
        acceptance=date_acceptance.REVISION,
        events=events(db, u["tenant"], "date", rid),
    )


@router.post("/dates/{rid}")
def decide(rid: str, body: DateAction, u=U, db=DB):
    human(u, "fde", "approver")
    receipt = once(db, u, body, ["date", rid], lambda: _apply(db, u, rid, body))
    return dict(read(rid, u, db), receipt=receipt)
