"""Tenant-scoped optimization runs. All policy changes target only the local SQLite adapter."""

import logging
import sqlite3
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Path, Query
from pydantic import Field

from .core import get_db, actor, require, audit, now, load, membership
from . import opt_automation as automation, opt_intent, opt_protocol
from .opt_automation import (
    automation_worker as automation_worker,
    run_automation_once as run_automation_once,
)
from .opt_store import fetch, persist, superseded
from . import opt_runner as engine, opt_target as target
from .opt_rules import BASELINE, compare, fingerprint, score
from .opt_objective import DATE, compare_history
from .quality import current_rules

router = APIRouter(prefix="/api/optimization", tags=["调优与隔离实验"])


router.include_router(opt_protocol.router)


def init(db):
    opt_protocol.init(db)
    db.executescript("""
     CREATE TABLE IF NOT EXISTS opt_runs(
       tenant TEXT, id TEXT, state TEXT NOT NULL, version INTEGER NOT NULL,
       created_at TEXT NOT NULL, updated_at TEXT NOT NULL, data TEXT NOT NULL,
       PRIMARY KEY(tenant,id));
     CREATE INDEX IF NOT EXISTS opt_runs_by_tenant ON opt_runs(tenant,created_at DESC);
     CREATE INDEX IF NOT EXISTS opt_active_targets ON opt_runs(state) WHERE state IN ('running','staged');
     CREATE INDEX IF NOT EXISTS opt_pending_approval ON opt_runs(tenant) WHERE state='approval';
     CREATE INDEX IF NOT EXISTS opt_feed_events ON events(tenant,resource,actor,json_extract(detail,'$.version')) WHERE action='optimization.feed';
     CREATE TABLE IF NOT EXISTS opt_vectors(
       revision TEXT, id INTEGER, status TEXT, expected INTEGER, PRIMARY KEY(revision,id));
     CREATE TABLE IF NOT EXISTS opt_gates(
       tenant TEXT, run_id TEXT, candidate_digest TEXT, report TEXT, PRIMARY KEY(tenant,run_id));
     CREATE TABLE IF NOT EXISTS opt_history(
       tenant TEXT,run_id TEXT,version INTEGER,action TEXT,actor TEXT,at TEXT,
       state TEXT,detail TEXT,PRIMARY KEY(tenant,run_id,version));
    """)
    db.executemany(
        "INSERT OR IGNORE INTO opt_vectors VALUES ('GS-07',?,?,?)",
        ((i, s, v) for i, (s, v) in enumerate(engine.VECTORS)),
    )
    target.schema(db)
    automation.init(db)


def _verified_traffic_id(db, tenant):
    """A tenant has at most one live target. Reading it never repairs a lease."""
    row = db.execute(
        """SELECT r.id, r.version, r.data
           FROM opt_targets t JOIN opt_runs r ON r.tenant=t.tenant AND r.id=t.owner_run
           JOIN tenants w ON w.id=t.tenant
           WHERE t.tenant=? AND w.mode='full' AND r.state='running' AND t.pct>0""",
        (tenant,),
    ).fetchone()
    if not row:
        return None
    run = load(row["data"])
    try:
        if (
            run["state"] != "running"
            or run["id"] != row["id"]
            or run["version"] != row["version"]
            or not run["stage"]["operation_id"]
            or not run["gate"]["passed"]
            or run["winner"]["digest"] != fingerprint(run["winner"]["allow"])
        ):
            return None
        actual = target.read_target(db, tenant, run)
        if not actual or actual["pct"] != run["config"]["pct"]:
            return None
        accepted = datetime.fromisoformat(run["stage"]["accepted"])
        start = datetime.fromisoformat(run["verified"]["at"])
        expiry = datetime.fromisoformat(actual["expires"])
        if not accepted <= start <= datetime.fromisoformat(now()) < expiry:
            return None
        if (
            not engine.restricted(db, tenant, run)
            and experiment_current(db, tenant, run)
            and target.batch_current(db, tenant, run)
        ):
            return run["id"]
    except (KeyError, TypeError, ValueError, AttributeError):
        # A partial legacy receipt cannot attest to current traffic.
        return None
    return None


def _deadline_status(run):
    """Compare instants. An incomplete legacy date can prove expiry, never validity."""
    try:
        deadline = datetime.fromisoformat(run["approval_deadline"])
        current = datetime.fromisoformat(now())
        if deadline.tzinfo is None:
            return "expired" if deadline.date() < current.date() else "unverified"
        return "expired" if deadline <= current else "current"
    except (KeyError, TypeError, ValueError):
        return "unverified"


def approval_eligibility(db, tenant, run):
    """Re-use the write checks without mutating a historical approval request."""
    try:
        if not run or run["state"] != "approval" or run.get("approval"):
            return "unverified"
        if superseded(db, tenant, run["id"]):
            return "superseded"
        deadline = _deadline_status(run)
        if deadline != "current":
            return deadline
        if engine.restricted(db, tenant, run):
            return "unverified"
        check_plan(db, tenant, run)
    except HTTPException as exc:
        return "stale" if exc.status_code == 409 else "unverified"
    except (TypeError, ValueError, KeyError, AttributeError):
        return "unverified"
    return "current"


def approval_queue(db, tenant):
    pending = {}
    for rid, version, data in db.execute(
        "SELECT id,version,data FROM opt_runs WHERE tenant=? AND state='approval'",
        (tenant,),
    ):
        run = load(data, {})
        pending[rid] = (
            approval_eligibility(db, tenant, run)
            if isinstance(run, dict) and run.get("id") == rid and run.get("version") == version
            else "unverified"
        )
    return pending


def _summary(db, tenant, verified_id, *, include_pending=False, approvals=None):
    row = db.execute(
        """SELECT count(*) runs, count(*) FILTER (WHERE state='running') running
           FROM opt_runs WHERE tenant=?""",
        (tenant,),
    ).fetchone()
    if approvals is None:
        approvals = approval_queue(db, tenant)
    active = int(verified_id is not None)
    result = dict(
        runs=row["runs"],
        active=active,
        waiting=sum(v == "current" for v in approvals.values()),
    )
    if include_pending:
        result["traffic_pending"] = row["running"] - active
    return result


def summary(db, tenant):
    return _summary(db, tenant, _verified_traffic_id(db, tenant))


def dashboard_summary(db, tenant):
    return _summary(db, tenant, _verified_traffic_id(db, tenant), include_pending=True)


def _sweep_active(db, tenant, run, expired):
    if not expired:
        try:
            actual = target.read_target(db, tenant, run)
            if run["state"] == "running":
                if (
                    actual
                    and _verified_traffic_id(db, tenant) == run["id"]
                ):
                    return False
            elif (
                actual and actual["pct"] == 0 and not engine.restricted(db, tenant, run)
            ):
                check_plan(db, tenant, run)
                if valid_approval(run):
                    return False
        except (HTTPException, KeyError, ValueError, TypeError):
            pass
    interrupt_experiment(db, tenant, run)
    persist(
        db,
        {"id": "system", "role": "system", "tenant": tenant},
        run,
        "expiry" if expired else "drift",
        "租约已到期，自动止流"
        if expired
        else "活动实验依据或目标已变化，已请求恢复并核对回执",
    )
    return True


def sweep(db):
    """Inspect only live runs. A missing target needs reconciliation, never a fake 0%."""
    active = db.execute(
        """SELECT r.tenant,r.data,t.owner_run IS NOT NULL AND (t.expires IS NULL OR t.expires<=?)
           FROM opt_runs r LEFT JOIN opt_targets t ON t.tenant=r.tenant AND t.owner_run=r.id
           WHERE r.state IN ('running','staged')""",
        (now(),),
    ).fetchall()
    changed = 0
    for tenant, raw, expired in active:
        db.execute("SAVEPOINT experiment_review")
        try:
            changed += int(_sweep_active(db, tenant, load(raw), expired))
        except (HTTPException, KeyError, TypeError, ValueError, sqlite3.Error):
            db.execute("ROLLBACK TO experiment_review")
            logging.getLogger("fdg.optimization").exception(
                "活动实验核对失败，保留原回执等待重试"
            )
        finally:
            db.execute("RELEASE experiment_review")
    return changed


def _objective_review(db, u, run):
    """Check the frozen date findings without recalculating or replacing them."""
    tenant = u["tenant"]
    checks = run.get("objective_checks", [])
    fields = sorted({point["field"] for point in checks})
    active = current_rules(db, tenant, fields)
    rules = {field: active.get(field, {}).get("revision", 0) for field in fields}
    rules_match = all(rules[p["field"]] == p.get("rule_revision") for p in checks)
    try:
        engine.verify_issue(db, tenant, run["config"])
        issue_changed = False
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        issue_changed = True
    try:
        sample_ids = [row["id"] for row in run["snapshot"]]
        fresh = engine.snapshot(db, u, sample_ids)
        sample_changed = fingerprint(fresh) != run["snapshot_digest"]
    except HTTPException as exc:
        if exc.status_code != 422:
            raise
        sample_changed = True
    return {
        "rules": rules,
        "issue_changed": issue_changed,
        "sample_changed": sample_changed,
        "current": rules_match and not issue_changed and not sample_changed,
    }


def _disposition(db, u, result):
    """Surface the business decision separately from the frozen experiment result."""
    from .delivery_promotion import disposition

    state = disposition(db, u, result["id"])
    if state:
        result["disposition"] = state


def response(db, u, r):
    tenant = u["tenant"]
    history = db.execute(
        """SELECT version,action,actor,at,state,detail FROM opt_history
                     WHERE tenant=? AND run_id=? ORDER BY version DESC LIMIT 100""",
        (tenant, r["id"]),
    )
    details = {
        **r,
        "target": target.target(db, tenant, expected=bool(r.get("stage"))),
        "automation": automation.latest(db, tenant, r["id"]),
        "history": [dict(ev, detail=load(ev["detail"])) for ev in history],
    }
    if r["state"] == "approval":
        details["eligibility"] = approval_eligibility(db, tenant, r)
    if r.get("stage") or r["state"] == "approval":
        details["observation_source"] = target.observation_source(db, tenant, r)
    if target.observation_mismatch(db, tenant, r):
        details.update(observation_mismatch=True, metrics={})
        details.pop("last_batch", None)
        if r["state"] != "running":
            # Keep the verified restoration and immutable event history. Only
            # withdraw the current claim, so an exact repair can be read back.
            details.update(
                state="restored",
                reason="观测依据已变化，已暂停展示统计、结论与提案。请核对原始记录，修复后刷新。",
            )
            details.pop("proposal", None)
            details.pop("outcome", None)
    # A formerly full tenant may retain operational stop controls, never the
    # frozen business statuses or candidate issues after losing that scope.
    lost_scope = u["mode"] != "full" and (
        r.get("access_mode") == "full"
        or r["baseline"]["known"] > 0
        or any(
            x.get("source_mode") == "full" or x.get("evidence_digest")
            for x in r["snapshot"]
        )
    )
    if lost_scope or engine.restricted(db, tenant, r):
        restricted = {
            "id": r["id"],
            "version": r["version"],
            "state": details["state"],
            "stage": r.get("stage"),
            "config": {"name": r["config"]["name"]},
            "history": details["history"],
            "restricted": True,
            "automation": details["automation"],
        }
        if r["state"] == "running":
            restricted["traffic_verified"] = False
        if lost_scope:
            restricted.update(rounds=[], target=details["target"])
        return restricted
    if retry := automation.retries(db, tenant, r["id"]).get(r["id"]):
        details["storage_retry"] = retry
    if details.get("proposal"):
        _disposition(db, u, details)
    if r["state"] == "running":
        details["traffic_verified"] = r["id"] == _verified_traffic_id(db, tenant)
    details.pop("observation_snapshot", None)
    if u["role"] == "fde" and r.get("field") == DATE:
        details["objective_review"] = _objective_review(db, u, r)
    if u["mode"] == "full":
        details["intent_check"] = opt_intent.report(r, evidence=u["role"] == "fde")
    if u["role"] != "fde":
        details["config"] = {k: v for k, v in r["config"].items() if k != "issue"}
        if "source_scopes" in details:
            details["source_scopes"] = [
                {k: v for k, v in group.items() if k != "sample_ids"}
                for group in details["source_scopes"]
            ]
        details.pop("objective_checks", None)
        details.pop("evidence_receipt", None)
        details.pop("snapshot")
        details.pop("evidence_requests")
    return details


@router.get("")
def index(u: dict = Depends(actor), db: sqlite3.Connection = Depends(get_db)):
    require(u, "fde", "approver", "auditor")
    items = []
    approvals = approval_queue(db, u["tenant"])
    verified_id = _verified_traffic_id(db, u["tenant"])
    full = u["mode"] == "full"
    hidden, ids = engine.holdout_scope(db, u["tenant"]) if full else (set(), set())
    modes = engine.source_modes(db, u["tenant"]) if full else {}
    retries = automation.retries(db, u["tenant"]) if full else {}
    for rec in db.execute(
        """SELECT id,state,version,created_at,updated_at,
                  json_extract(data,'$.config.name') name,
                  json_extract(data,'$.created_by') created_by,
                  json_extract(data,'$.outcome') outcome,
                  CASE WHEN state IN ('pending_promotion','restored') THEN
                       json_extract(data,'$.verified','$.metrics','$.observation_snapshot',
                                    '$.restore.at','$.config','$.baseline_digest',
                                    '$.winner.digest','$.winner.allow','$.proposal')
                       END observation_basis,
                  json_type(data,'$.observation_snapshot') snapshot_type,
                  json_type(data,'$.proposal') proposal_type,
                  json_extract(data,'$.baseline.total') count,
                  json_extract(data,'$.used') used,
                  CASE WHEN ? OR json_type(data,'$.source_scopes') IS NULL
                       OR json_array_length(data,'$.source_scopes')>1
                       OR json_extract(data,'$.source_scopes[0].target_id')!='local'
                       THEN json_extract(data,'$.snapshot') END frozen,
                  json_extract(data,'$.source_scopes') AS domains,
                  CASE WHEN ? THEN json_extract(data,'$.rounds') END rounds,
                  CASE WHEN json_extract(data,'$.gate.passed')=0
                       OR json_extract(data,'$.historical_check.passed')=0
                       THEN json_extract(data,'$.winner.digest') END failed_winner,
                  (SELECT payload FROM opt_automations AS a
                     WHERE a.tenant=opt_runs.tenant AND a.run_id=opt_runs.id
                     ORDER BY a.version DESC LIMIT 1) automation
                  FROM opt_runs WHERE tenant=? ORDER BY created_at DESC""",
        (bool(hidden), full, u["tenant"]),
    ):
        item = dict(rec, automation=load(rec["automation"]))
        if item["id"] in approvals:
            item["eligibility"] = approvals[item["id"]]
        if item["state"] == "running":
            item["traffic_verified"] = item["id"] == verified_id
        basis = item.pop("observation_basis")
        snapshot_type = item.pop("snapshot_type")
        proposal_type = item.pop("proposal_type")
        if basis:
            (
                verified,
                metrics,
                snapshot,
                restored,
                config,
                baseline,
                digest,
                allow,
                proposal,
            ) = load(basis)
            run = dict(
                item,
                verified=verified,
                metrics=metrics,
                restore={"at": restored},
                config=config,
                baseline_digest=baseline,
                winner={"digest": digest, "allow": allow},
            )
            # Explicit nulls must not be mistaken for old records without a seal.
            if snapshot_type is not None:
                run["observation_snapshot"] = snapshot
            if proposal_type is not None:
                run["proposal"] = proposal
            item["observation_source"] = target.observation_source(db, u["tenant"], run)
            if target.observation_mismatch(db, u["tenant"], run):
                item.update(state="restored", outcome=None, observation_mismatch=True)
        frozen = item.pop("frozen")
        rounds = item.pop("rounds")
        failed_winner = item.pop("failed_winner")
        domains = load(item.pop("domains"), [])
        frozen_rows = load(frozen, [])
        if full and not (
            any(
                engine.source_denied(g["target_id"], g["source_mode"], modes)
                for g in domains
            )
            or engine.revoked(db, u["tenant"], frozen_rows, modes)
            or engine.touches_holdout(frozen_rows, hidden, ids)
        ):
            item["intent_summary"] = opt_intent.summary(load(rounds), failed_winner)
            if item["id"] in retries:
                item["storage_retry"] = retries[item["id"]]
            if item["state"] == "pending_promotion":
                _disposition(db, u, item)
        items.append(item)
    return {
        "runs": items,
        "summary": _summary(db, u["tenant"], verified_id, approvals=approvals),
        "samples": [
            dict(row, selection_key=engine.selection_key(u, row))
            for row in engine.snapshot(db, u)
        ]
        if u["role"] == "fde"
        else [],
        "target": target.target(
            db,
            u["tenant"],
            expected=any(
                x["state"] in {"running", "staged", "reconcile"} for x in items
            ),
        ),
    }


class ManualPlan(engine.Plan):
    operation: str | None = Field(None, pattern=automation.OPERATION, exclude=True)

    def request_digest(self):
        # Reuse the operation ledger, but never mix background and manual intent.
        return "manual:" + fingerprint(["manual", self.model_dump()])


class ManualRecovery(engine.Strict):
    operation: str = Field(pattern=automation.OPERATION)
    recover: Literal[True]


@router.post("/creation-receipt")
def creation_receipt(
    plan: ManualPlan | ManualRecovery,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    require(u, "fde")
    if isinstance(plan, ManualRecovery):
        # Recovery is read-only. Never reinterpret an automated or untyped
        # operation as a manual freeze when the original draft is gone.
        return automation.creation_receipt(db, u, plan.operation, "manual")
    if not plan.operation:
        raise HTTPException(422, "请提供本次创建任务的操作号。")
    run = automation.prior_run(db, u, plan.operation, plan.request_digest())
    return {"operation": plan.operation, "run_id": run["id"] if run else None}


@router.post("")
def create(
    plan: ManualPlan,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    require(u, "fde")
    r, _ = automation.freeze_once(db, u, plan, plan.operation, plan.request_digest())
    result = response(db, u, r)
    if plan.operation:
        result["operation"] = plan.operation
    return result


@router.post("/automated-runs")
def create_automated(
    request: automation.Create,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    return response(db, u, automation.create(db, u, request))


@router.get("/automated-runs/receipt/{operation}")
def automated_creation_receipt(
    operation: str = Path(pattern=automation.OPERATION),
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    """Read only the original task identity, even for a plan that required no queue."""
    automation.authorize(u)
    receipt = automation.creation_receipt(db, u, operation, "automated")
    return {**receipt, "tenant": u["tenant"], "actor": u["id"]}


@router.post("/{run_id}/automate")
def automate(
    run_id: str,
    request: automation.Start,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    automation.authorize(u)
    run = fetch(db, u["tenant"], run_id)
    automation.enqueue(db, u, run, request)
    return response(db, u, run)


FEED_OPERATION = r"^[a-zA-Z0-9_-]{8,120}$"


def feed_receipt(db, u, run_id, operation):
    # Last batch and the 100-row history window can both move past this write.
    key = (u["tenant"], run_id, u["id"], operation)
    history = db.execute(
        """SELECT version,detail FROM opt_history
           WHERE tenant=? AND run_id=? AND actor=? AND action='feed'
           AND json_extract(detail,'$.batch.operation')=? LIMIT 2""",
        key,
    ).fetchall()
    # The history and the independent audit are written in one transaction.
    # Version and operation alone are reusable by another run.
    events = db.execute(
        """SELECT detail FROM events
           WHERE tenant=? AND resource=? AND actor=? AND action='optimization.feed'
           AND json_extract(detail,'$.batch.operation')=? LIMIT 2""",
        key,
    ).fetchall()
    if not history and not events:
        return None
    if (
        len(history) != 1
        or len(events) != 1
        or load(history[0]["detail"]) != load(events[0]["detail"])
    ):
        raise HTTPException(409, "观测回执与任务审计不一致，请核对原始记录。")
    saved = history[0]
    batch = load(saved["detail"])["batch"]
    if batch.get("version") != saved["version"]:
        raise HTTPException(409, "观测回执版本不一致，请核对原始记录。")
    return batch


@router.get("/{run_id}")
def detail(
    run_id: str,
    feed_operation: str | None = Query(None, pattern=FEED_OPERATION),
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    require(u, "fde", "approver", "auditor")
    result = response(db, u, fetch(db, u["tenant"], run_id))
    if feed_operation is not None:
        require(u, "fde")
        if u["mode"] != "full" or result.get("restricted"):
            raise HTTPException(403, "当前接入范围不允许核对实验观测。")
        if result.get("observation_mismatch"):
            raise HTTPException(409, "观测依据不一致，请核对原始记录。")
        result["feed_receipt"] = feed_receipt(db, u, run_id, feed_operation)
    return result


class Policy(engine.Strict):
    allow: list[Literal["PENDING", "REJECTED", "CONFIRMED"]] = Field(max_length=3)


@router.post("/{run_id}/replay")
def replay(
    run_id: str,
    policy: Policy,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    require(u, "fde")
    r = fetch(db, u["tenant"], run_id)
    if engine.restricted(db, u["tenant"], r):
        raise HTTPException(409, "来源授权已变化或样本族已划入留出集，禁止继续回放")
    if u["mode"] != "full":
        raise HTTPException(409, "仅有会话导出，无法执行依赖回执的规则")
    if not r.get("replay_order"):
        raise HTTPException(409, "开发集尚未通过证据检查，请补证后重新冻结")
    allow = [k for k in BASELINE if k in policy.allow]
    result = score(r["snapshot"], allow)
    trial = opt_protocol.assess_replay(r, result)
    audit(
        db,
        u,
        "optimization.replay",
        run_id,
        {"allow": allow, "snapshot": r["snapshot_digest"]},
    )
    return {
        "allow": allow,
        "digest": fingerprint(allow),
        "snapshot_digest": r["snapshot_digest"],
        "candidate": result,
        "observed": r.get("observed"),
        "historical_check": compare_history(r["snapshot"], allow),
        "baseline": r["baseline"],
        "external_writes": 0,
        "qualified": trial["qualified"],
        "reason": trial.get("reason"),
        "intent_check": opt_intent.check_candidate(
            r, dict(trial, allow=allow), evidence=True
        ),
        "comparisons": [
            dict(compare(row, allow), id=row["id"]) for row in r["snapshot"]
        ],
    }


@router.get("/{run_id}/observations")
def observations(
    run_id: str,
    arm: Literal["control", "treatment", "baseline"] = "treatment",
    offset: int = Query(0, ge=0),
    version: int | None = Query(None, ge=1),
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    require(u, "fde", "approver", "auditor")
    run = fetch(db, u["tenant"], run_id)
    if u["mode"] != "full":
        raise HTTPException(403, "当前接入范围不允许读取实验明细。")
    if engine.restricted(db, u["tenant"], run):
        raise HTTPException(
            409, "来源授权已变化或样本族已划入留出集，禁止读取实验明细。"
        )
    if target.observation_mismatch(db, u["tenant"], run):
        raise HTTPException(409, "观测依据不一致，请核对原始记录。")
    if offset and version is None:
        raise HTTPException(422, "翻页请携带第一页返回的实验版本。")
    if version is not None and run["version"] != version:
        raise HTTPException(409, "实验观测已更新，请刷新统计后从第一页核对。")
    rows = db.execute(
        """SELECT request_id,arm,status,verdict,policy_digest,at FROM opt_exposures
                     WHERE tenant=? AND run_id=? AND arm=? ORDER BY rowid DESC LIMIT 30 OFFSET ?""",
        (u["tenant"], run_id, arm, offset),
    )
    return {"version": run["version"], "items": [dict(row) for row in rows]}


class Observation(engine.Strict):
    request_id: str = Field(min_length=1, max_length=128)
    user_id: str = Field(min_length=1, max_length=128)
    status: Literal["CONFIRMED", "PENDING", "REJECTED"] | None


class Command(engine.Strict):
    feed_operation: str | None = Field(None, pattern=FEED_OPERATION)
    version: int = Field(ge=1)
    note: str = Field("", max_length=300)
    count: int = Field(2000, ge=1, le=5000)
    missing_pct: int = Field(0, ge=0, le=100)
    items: list[Observation] | None = Field(None, min_length=1, max_length=500)


ALLOWED = {
    "step": {"ready"},
    "search": {"ready"},
    "gate": {"candidate"},
    "approve": {"approval"},
    "reject": {"approval"},
    "stage": {"approved"},
    "verify": {"staged"},
    "feed": {"running"},
    "finish": {"running"},
    "stop": {
        "ready",
        "candidate",
        "approval",
        "approved",
        "staged",
        "running",
        "reconcile",
    },
}


def check_plan(db, tenant, r, *, launched=False):
    try:
        _verify_plan(db, tenant, r, launched)
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise HTTPException(409, "审批依据不完整，请核实计划后重新发起。") from exc


def _verify_plan(db, tenant, r, launched):
    if not launched and superseded(db, tenant, r["id"]):
        raise HTTPException(409, "已建立后继快照，旧计划不再允许审批或启动。")
    if r.get("approval"):
        reviewer = membership(db, r["approval"].get("actor"), tenant)
        if not reviewer or reviewer["role"] != "approver":
            raise HTTPException(409, "审批人授权已变化，须重新核实。")
    requester = membership(db, r["created_by"], tenant)
    if not requester or requester["role"] != "fde" or requester["mode"] != "full":
        raise HTTPException(409, "发起人授权或租户接入范围已变化")
    opt_protocol.verify_binding(db, tenant, r)
    engine.verify_source(db, tenant, r)
    gate = db.execute(
        "SELECT candidate_digest,report FROM opt_gates WHERE tenant=? AND run_id=?",
        (tenant, r["id"]),
    ).fetchone()
    if not gate or gate[0] != r["winner"]["digest"] or load(gate[1]) != r["gate"]:
        raise HTTPException(409, "独立验收回执已变化，请重新核验。")
    proof = compare_history(r["snapshot"], r["winner"]["allow"])
    if (
        not proof["passed"]
        or proof != r.get("historical_check")
        or not r.get("gate", {}).get("passed")
    ):
        raise HTTPException(409, "缺少可追溯的历史修复依据，请重新核验。")
    if (
        (not launched and _deadline_status(r) != "current")
        or r["plan_digest"] != engine.signature(tenant, r)
        or r["winner"]["digest"] != fingerprint(r["winner"]["allow"])
        or r["snapshot_digest"] != fingerprint(r["snapshot"])
        or r.get("approval", {}).get("plan_digest", r["plan_digest"])
        != r["plan_digest"]
    ):
        raise HTTPException(409, "审批过期或范围发生变化，请终止后重新发起")


def valid_approval(run):
    review = run.get("approval") or {}
    return (
        review.get("plan_digest") == run["plan_digest"]
        and review.get("decision") == "approve"
        and bool(review.get("actor"))
        and review["actor"] == run.get("approved_by")
        and review["actor"] != run["created_by"]
    )


def experiment_current(db, tenant, run):
    """Launched experiments use the lease clock, not the pre-launch deadline."""
    try:
        check_plan(db, tenant, run, launched=True)
        if engine.restricted(db, tenant, run):
            return False
    except HTTPException:
        return False
    verified = run.get("verified") or {}
    lease = target.target(db, tenant)
    return (
        valid_approval(run)
        and verified.get("digest") == run["winner"]["digest"]
        and bool(verified.get("expires"))
        and verified["expires"] == lease["expires"]
    )


def interrupt_experiment(db, tenant, run):
    target.restore(db, tenant, run, "interrupted")
    if run["restore"]["verified"]:
        run["reason"] = (
            "实验依据、目标版本或租约已变化，已恢复基线，未生成改善提案。请重新核对。"
        )


@router.post("/{run_id}/{action}")
def advance(
    run_id: str,
    action: str,
    cmd: Command,
    u: dict = Depends(actor),
    db: sqlite3.Connection = Depends(get_db),
):
    if action not in ALLOWED:
        raise HTTPException(404, "不支持的动作")
    if cmd.feed_operation and action != "feed":
        raise HTTPException(422, "观测操作号仅用于提交观测。")
    if action in ("approve", "reject"):
        require(u, "approver")
    elif action == "stop":
        require(u, "approver", "fde")
    else:
        require(u, "fde")
    tenant = u["tenant"]
    r = fetch(db, tenant, run_id)
    job = automation.latest(db, tenant, run_id)
    active = job and job["status"] in automation.ACTIVE
    if active and action != "stop":
        raise HTTPException(409, "后台任务正在执行，请等待完成或先停止任务")
    # A stop from this exact operation remains valid while its worker advances.
    same_operation = active and job["version"] < cmd.version <= r["version"]
    if (not same_operation and r["version"] != cmd.version) or r[
        "state"
    ] not in ALLOWED[action]:
        raise HTTPException(409, "任务已更新或当前步骤不可执行，请刷新核对最新回执")
    if action != "stop" and engine.restricted(db, tenant, r):
        raise HTTPException(
            409, "来源授权已变化或样本族已划入留出集，请停止原任务并重建开发集"
        )
    if action != "stop" and u["mode"] != "full":
        raise HTTPException(403, "只读租户不能启动策略变更与实验")
    if cmd.feed_operation and feed_receipt(db, u, run_id, cmd.feed_operation):
        raise HTTPException(409, "本次观测已有回执，请核对原批次，勿重复发送。")
    if action in ("step", "search", "gate"):
        engine.verify_issue(db, tenant, r["config"])
        opt_protocol.verify_binding(db, tenant, r)
    if action in ("approve", "stage", "verify"):
        check_plan(db, tenant, r)
        if action == "approve" and (
            r.get("approval") or approval_eligibility(db, tenant, r) != "current"
        ):
            raise HTTPException(409, "审批依据不可核实，请重新发起")
        if action != "approve" and not valid_approval(r):
            raise HTTPException(409, "审批回执不一致，请重新核对")
    if action in ("step", "search"):
        engine.verify_source(db, tenant, r)
        engine.search(r, action == "search")
    elif action == "gate":
        opt_protocol.execute(
            r, "gate", db=db, tenant=tenant, evaluate=engine.acceptance
        )
    elif action in ("approve", "reject"):
        if u["id"] == r["created_by"] or u.get("is_agent"):
            raise HTTPException(403, "必须由另一位人工审批者决定")
        r["state"] = "approved" if action == "approve" else "rejected"
        r["approval"] = {
            "plan_digest": r["plan_digest"],
            "actor": u["id"],
            "at": now(),
            "decision": action,
            "note": cmd.note,
        }
        if action == "approve":
            r["approved_by"] = u["id"]
    elif action == "stage":
        target.stage(db, tenant, r)
    elif action == "verify":
        target.verify(db, tenant, r)
    elif action in ("feed", "finish") and not experiment_current(db, tenant, r):
        interrupt_experiment(db, tenant, r)
    elif action in ("feed", "finish") and not target.batch_current(db, tenant, r):
        interrupt_experiment(db, tenant, r)
        if r["restore"]["verified"]:
            r["reason"] = (
                "观测依据与原批次不一致，已恢复基线，未生成改善提案。请核对原始记录。"
            )
    elif action == "feed":
        # Omitting items selects the local simulator. An explicit null import
        # must never turn missing observations into a generated batch.
        if "items" in cmd.model_fields_set:
            if cmd.items is None or {"count", "missing_pct"} & cmd.model_fields_set:
                raise HTTPException(
                    422, "请提供非空的逐笔观测，不要同时传入模拟生成参数。"
                )
            batch = [item.model_dump() for item in cmd.items]
        else:
            cursor = r.get("cursor", 0)
            batch = target.generated(run_id, cursor, cmd.count, cmd.missing_pct)
        accepted = target.feed(
            db, tenant, r, batch, source="imported" if cmd.items else "generated"
        )
        if accepted and cmd.feed_operation:
            r["last_batch"]["operation"] = cmd.feed_operation
        if accepted and not cmd.items:
            r["cursor"] = cursor + cmd.count
    elif action == "finish":
        actual = target.read_target(db, tenant, r)
        if (
            not actual
            or actual["pct"] != r["config"]["pct"]
            or not actual["expires"]
            or actual["expires"] <= now()
            or not target.observations_match(db, tenant, r)
        ):
            interrupt_experiment(db, tenant, r)
        else:
            r["metrics"] = target.metrics(db, tenant, run_id)
            outcome = target.conclusion(r["metrics"], r["config"])
            target.restore(db, tenant, r, outcome)
    elif "stage" in r:
        target.restore(db, tenant, r, "interrupted")
    else:
        r.update(state="stopped", reason=cmd.note or "操作者停止任务")
    if active:
        automation.cancel(db, tenant, run_id, job)
    persist(db, u, r, action, cmd.note, automation=job if active else None)
    return response(db, u, r)
