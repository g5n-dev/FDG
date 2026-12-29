"""SQLite-backed, bounded automation for local search and optional acceptance.

Only the one local step being committed holds a write transaction. Nothing is
dequeued outside that transaction, so a killed worker has no lease to clear and
cannot leave a gate receipt without the corresponding run version.
"""

import asyncio
import logging
import sqlite3

from fastapi import HTTPException
from pydantic import Field

from . import opt_protocol, opt_runner as engine
from .core import dump, load, membership, now, require
from .opt_rules import BASELINE, JUDGE, VERSION, fingerprint
from .opt_store import fetch, persist
from .opt_target import deadline


log = logging.getLogger("fdg.optimization")
ACTIVE = ("queued", "running")
OPERATION = r"^[a-zA-Z0-9_-]{8,120}$"
# A non-null checkpoint is the digest of the exact state authorized to run next.
NEXT = """SELECT a.tenant,a.run_id,a.version,a.payload,a.checkpoint,
                 coalesce(r.attempts,0) attempts,r.review_reason
          FROM opt_automations a LEFT JOIN opt_retries r USING (tenant,run_id,version)
          WHERE a.checkpoint IS NOT NULL AND (r.next_at IS NULL OR r.next_at<=?)
          ORDER BY a.updated_at, a.rowid LIMIT 1"""
MAX_FAILURES = 4


class Create(engine.Strict):
    plan: engine.Plan
    operation: str = Field(pattern=OPERATION)
    auto_gate: bool = False


class Start(engine.Strict):
    version: int = Field(ge=1)
    auto_gate: bool = False


def init(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS opt_run_requests (
        tenant TEXT NOT NULL, actor TEXT NOT NULL, operation TEXT NOT NULL,
        digest TEXT NOT NULL, run_id TEXT NOT NULL,
        PRIMARY KEY (tenant, actor, operation),
        FOREIGN KEY (tenant, run_id) REFERENCES opt_runs(tenant, id)
      );
      CREATE TABLE IF NOT EXISTS opt_automations (
        tenant TEXT NOT NULL, run_id TEXT NOT NULL, version INTEGER NOT NULL,
        updated_at TEXT NOT NULL, payload TEXT NOT NULL, checkpoint TEXT,
        PRIMARY KEY (tenant, run_id, version),
        FOREIGN KEY (tenant, run_id) REFERENCES opt_runs(tenant, id)
      );
      CREATE TABLE IF NOT EXISTS opt_retries (
        tenant TEXT, run_id TEXT, version INTEGER, attempts INTEGER NOT NULL, next_at TEXT NOT NULL,
        review_reason TEXT,
        PRIMARY KEY (tenant,run_id,version),
        FOREIGN KEY (tenant,run_id,version) REFERENCES opt_automations(tenant,run_id,version)
      );
      CREATE UNIQUE INDEX IF NOT EXISTS opt_one_pending ON opt_automations(tenant, run_id)
        WHERE checkpoint IS NOT NULL;
      CREATE INDEX IF NOT EXISTS opt_next_pending ON opt_automations(updated_at)
        WHERE checkpoint IS NOT NULL;
    """)
    # A failed review receipt may only be re-recorded, even after a restart.
    # Serialize the schema check across workers upgrading the same workspace.
    with db:
        db.execute("BEGIN IMMEDIATE")
        if "review_reason" not in {
            c[1] for c in db.execute("PRAGMA table_info(opt_retries)")
        }:
            db.execute("ALTER TABLE opt_retries ADD COLUMN review_reason TEXT")


def retries(db, tenant, run_id=None):
    """Project only the pending job's schedule. Never return internal review text."""
    query = """SELECT r.run_id,r.attempts,r.next_at,r.review_reason IS NOT NULL
               FROM opt_retries r JOIN opt_automations a USING (tenant,run_id,version)
               WHERE r.tenant=? AND a.checkpoint IS NOT NULL"""
    params = (tenant,)
    if run_id is not None:
        query += " AND r.run_id=?"
        params += (run_id,)
    result = {}
    for rid, attempts, next_at, review_only in db.execute(query, params):
        schedule = {"attempts": attempts, "next_at": next_at}
        if review_only:
            schedule["review_only"] = True
        result[rid] = schedule
    return result


def latest(db, tenant, run_id):
    row = db.execute(
        """SELECT payload FROM opt_automations WHERE tenant=? AND run_id=?
           ORDER BY version DESC LIMIT 1""",
        (tenant, run_id),
    ).fetchone()
    return load(row[0]) if row else None


def authorize(u):
    require(u, "fde")
    if u["mode"] != "full" or u.get("is_agent"):
        raise HTTPException(403, "只有全轨迹接入租户的 FDE 才能启动自动调优")


def creation_record(db, u, operation):
    key = (u["tenant"], u["id"], operation)
    return db.execute(
        """SELECT digest,run_id FROM opt_run_requests
           WHERE tenant=? AND actor=? AND operation=?""",
        key,
    ).fetchone()


def prior_run(db, u, operation, digest):
    old = creation_record(db, u, operation)
    if old:
        # Only a full, identical request can match a legacy untyped digest.
        if old["digest"] not in (digest, digest.split(":", 1)[-1]):
            raise HTTPException(409, "本次操作已绑定其他配置，请核对任务后重新发起")
        return fetch(db, u["tenant"], old["run_id"])
    return None


def creation_receipt(db, u, operation, kind):
    record = creation_record(db, u, operation)
    if record and not record["digest"].startswith(kind + ":"):
        raise HTTPException(409, "请使用原配置核对这次建任务回执。")
    return {"operation": operation, "run_id": record["run_id"] if record else None}


def freeze_once(db, u, plan, operation, digest):
    # A retry after a lost commit reads its original receipt even when inputs changed.
    if operation:
        existing = prior_run(db, u, operation, digest)
        if existing:
            return existing, False
    run = engine.make_run(db, u, plan)
    persist(db, u, run, "create")
    if operation:
        db.execute(
            "INSERT INTO opt_run_requests VALUES (?,?,?,?,?)",
            (u["tenant"], u["id"], operation, digest, run["id"]),
        )
    return run, True


def create(db, u, request):
    """Freeze and schedule once, including blocked plans that need no worker."""
    authorize(u)
    run, created = freeze_once(
        db,
        u,
        request.plan,
        request.operation,
        "automated:" + fingerprint(request.model_dump()),
    )
    if created and run["state"] == "ready":
        enqueue(db, u, run, Start(version=run["version"], auto_gate=request.auto_gate))
    return run


def enqueue(db, u, run, request):
    tenant = u["tenant"]
    key = (tenant, run["id"], request.version)
    old = db.execute(
        "SELECT payload FROM opt_automations WHERE tenant=? AND run_id=? AND version=?",
        key,
    ).fetchone()
    if old:
        job = load(old[0])
        if job["requested_by"] != u["id"] or job["auto_gate"] != request.auto_gate:
            raise HTTPException(409, "这一版本已绑定其他调优请求")
        return
    job = latest(db, tenant, run["id"])
    if job and job["status"] in ACTIVE:
        raise HTTPException(409, "已有后台任务正在执行")
    if request.version != run["version"] or not (
        run["state"] == "ready" or (run["state"] == "candidate" and request.auto_gate)
    ):
        raise HTTPException(409, "任务版本或状态已变化，请刷新核对最新回执")
    if reason := engine.restriction(db, tenant, run):
        raise HTTPException(409, reason)
    engine.verify_source(db, tenant, run)
    opt_protocol.verify_binding(db, tenant, run)
    if run["state"] == "ready":
        run.setdefault("search_deadline", deadline(run["config"]["max_minutes"] * 60))
    timestamp = now()
    job = {
        "version": request.version,
        "requested_by": u["id"],
        "requested_at": timestamp,
        "updated_at": timestamp,
        "auto_gate": request.auto_gate,
        "status": "queued",
        "message": "已排队，开发达标后自动提交独立验收"
        if request.auto_gate
        else "已排队，开发达标后等待人工提交验收",
    }
    persist(db, u, run, "automate", job["message"], automation=job)
    db.execute(
        "INSERT INTO opt_automations VALUES (?,?,?,?,?,?)",
        (*key, timestamp, dump(job), fingerprint([tenant, run, job])),
    )


def _save(db, tenant, run_id, job, checkpoint=None):
    db.execute(
        "DELETE FROM opt_retries WHERE tenant=? AND run_id=? AND version=?",
        (tenant, run_id, job["version"]),
    )
    db.execute(
        """UPDATE opt_automations SET updated_at=?, payload=?, checkpoint=?
           WHERE tenant=? AND run_id=? AND version=?""",
        (job["updated_at"], dump(job), checkpoint, tenant, run_id, job["version"]),
    )


def cancel(db, tenant, run_id, job):
    job.update(status="cancelled", updated_at=now(), message="已停止后台调优")
    _save(db, tenant, run_id, job)


def _advance(db, tenant, run, job, checkpoint):
    user = membership(db, job["requested_by"], tenant)
    if not user or user["mode"] != "full" or user["role"] != "fde":
        raise HTTPException(403, "发起人授权或接入范围已变化，已停止自动调优")
    if (
        checkpoint != fingerprint([tenant, run, job])
        or run["rule"] != VERSION
        or run["judge"] != JUDGE
        or run["baseline_digest"] != fingerprint(BASELINE)
        or run["snapshot_digest"] != fingerprint(run["snapshot"])
        or run["workflow"]
        != opt_protocol.resolve(db, tenant, run["config"]["workflow_id"])
    ):
        raise HTTPException(409, "冻结配置、执行版本或快照已变化，请重新建任务")
    if reason := engine.restriction(db, tenant, run):
        raise HTTPException(409, "已停止自动调优。" + reason)
    engine.verify_source(db, tenant, run)
    if run["state"] == "ready":
        action = "auto_step"
        engine.search(run, automatic=False)
    elif run["state"] == "candidate" and job["auto_gate"]:
        if run["winner"]["digest"] != fingerprint(run["winner"]["allow"]):
            raise HTTPException(409, "候选摘要已变化，已停止独立验收")
        action = "auto_gate"
        opt_protocol.execute(
            run, "gate", db=db, tenant=tenant, evaluate=engine.acceptance
        )
    else:
        raise HTTPException(409, "任务不在自动调优的授权范围内")

    state = run["state"]
    if state == "ready":
        return action, "running", f"已完成第 {len(run['rounds'])} 轮，等待下一轮搜索"
    if state == "candidate":
        if job["auto_gate"]:
            return action, "running", "开发集达标，等待独立验收"
        return action, "completed", "开发集达标，请核对候选后提交独立验收"
    if state == "approval":
        return action, "completed", "独立验收通过，等待业务审批人确认"
    return action, "completed", run["reason"]


def run_automation_once(connect):
    # Polling an empty queue must not compete with API writers. Re-select under
    # BEGIN IMMEDIATE to handle concurrent workers and intervening stop requests.
    with connect() as db:
        if db.execute(NEXT, (now(),)).fetchone() is None:
            return False
    with connect(write=True) as db:
        row = db.execute(NEXT, (now(),)).fetchone()
        if not row:
            return False
        db.execute("SAVEPOINT automation_step")
        _step(db, row)
        db.execute("RELEASE automation_step")
        return True


def _defer(db, row, review_reason=None):
    # The retry schedule is durable but outside the signed execution checkpoint.
    # A broken record must not monopolize the queue while awaiting repair.
    attempts = row["attempts"] + 1
    delay = min(0.5 * 2 ** min(attempts - 1, 5), 15)
    db.execute(
        """INSERT OR REPLACE INTO opt_retries
           (tenant,run_id,version,attempts,next_at,review_reason) VALUES (?,?,?,?,?,?)""",
        (
            row["tenant"],
            row["run_id"],
            row["version"],
            attempts,
            deadline(delay),
            review_reason,
        ),
    )
    log.warning("调优任务存储异常 run=%s attempt=%s", row["run_id"], attempts)


def _step(db, row):
    tenant, run_id = row["tenant"], row["run_id"]
    if row["review_reason"] is not None:
        return _fail(db, row, row["review_reason"])
    try:
        job = load(row["payload"])
        run = fetch(db, tenant, run_id)
        action, status, message = _advance(db, tenant, run, job, row["checkpoint"])
        _record(db, tenant, run, job, action, status, message)
    except Exception as exc:
        # Undo the entire attempt, even when its last history or checkpoint
        # write failed after a gate receipt or delivery alert had been inserted.
        db.execute("ROLLBACK TO automation_step")
        if isinstance(exc, sqlite3.OperationalError):
            if row["attempts"] + 1 < MAX_FAILURES:
                return _defer(db, row)
            message = "连续存储故障，已暂停本任务。请核对存储和最后一次成功回执后重建。"
        elif isinstance(exc, HTTPException) and isinstance(exc.detail, str):
            message = exc.detail
        else:
            log.error("自动调优执行失败 run=%s error=%s", run_id, type(exc).__name__)
            message = "自动执行异常，已撤销本步变更，请核查运行记录后重新建任务"
        return _fail(db, row, message)


def _fail(db, row, message):
    try:
        run = fetch(db, row["tenant"], row["run_id"])
        job = load(row["payload"])
        if run["id"] != row["run_id"] or job["version"] != row["version"]:
            raise ValueError("Inconsistent automation identifiers")
        engine.review(run, message)
        _record(db, row["tenant"], run, job, "auto_failed", "failed", message)
    except Exception as exc:
        db.execute("ROLLBACK TO automation_step")
        log.error(
            "调优复核回执写入失败 run=%s error=%s", row["run_id"], type(exc).__name__
        )
        _defer(db, row, message)


def _record(db, tenant, run, job, action, status, message):
    job.update(status=status, updated_at=now(), message=message)
    system = {"tenant": tenant, "id": "system", "role": "system"}
    persist(db, system, run, action, message, automation=job)
    checkpoint = fingerprint([tenant, run, job]) if status in ACTIVE else None
    _save(db, tenant, run["id"], job, checkpoint)


async def automation_worker(connect):
    """Drain persisted work on startup, then poll cheaply while idle."""
    delay = 0.5
    while True:
        try:
            worked = await asyncio.to_thread(run_automation_once, connect)
            delay = 0.5
            if not worked:
                await asyncio.sleep(delay)
        except Exception as exc:
            log.error("调优队列暂不可用，将重试 error=%s", type(exc).__name__)
            await asyncio.sleep(delay)
            delay = min(delay * 2, 15)
