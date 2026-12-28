"""Contract-scoped queue and recurring assessment schedules."""

import logging
from datetime import datetime, timedelta

from fastapi import HTTPException

from . import delivery_hooks, delivery_store
from .core import audit, digest, dump, load, membership, now, uid

LOG = logging.getLogger(__name__)
SCOPE = "tenant=? AND project_id=? AND contract_version=?"
LEASE_SECONDS = 600
MAX_CLAIMS = 2
SCHEDULE_PREFIX = "schedule_"


def init(db):
    # This queue is also embedded without the HTTP delivery module.
    delivery_store.init(db)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS voice_evaluation_workflows(
        tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
        id TEXT NOT NULL, actor_id TEXT NOT NULL, configuration TEXT NOT NULL,
        fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
        interval_minutes INTEGER CHECK(interval_minutes BETWEEN 15 AND 10080),
        enabled INTEGER NOT NULL CHECK(enabled IN (0,1)), next_due TEXT,
        message TEXT,
        PRIMARY KEY(tenant,project_id,contract_version,id),
        FOREIGN KEY(tenant,project_id,contract_version)
            REFERENCES voice_contracts(tenant,project_id,version),
        CHECK((enabled=0 AND next_due IS NULL) OR
              (enabled=1 AND next_due IS NOT NULL AND interval_minutes IS NOT NULL))
    );
    CREATE INDEX IF NOT EXISTS voice_evaluation_due
        ON voice_evaluation_workflows(next_due,tenant,project_id,contract_version,id)
        WHERE enabled=1;
    CREATE TABLE IF NOT EXISTS voice_evaluation_executions(
        tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
        workflow_id TEXT NOT NULL, id TEXT NOT NULL, actor_id TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('queued','running','completed','waiting','failed')),
        source TEXT NOT NULL CHECK(source IN ('manual','schedule')),
        created_at TEXT NOT NULL, due_at TEXT, started_at TEXT, finished_at TEXT,
        lease TEXT, lease_until TEXT, attempt INTEGER NOT NULL DEFAULT 0,
        message TEXT, result TEXT,
        PRIMARY KEY(tenant,project_id,contract_version,workflow_id,id),
        FOREIGN KEY(tenant,project_id,contract_version,workflow_id)
            REFERENCES voice_evaluation_workflows(tenant,project_id,contract_version,id),
        CHECK((source='manual' AND due_at IS NULL) OR (source='schedule' AND due_at IS NOT NULL)),
        CHECK((status='running' AND lease IS NOT NULL AND lease_until IS NOT NULL) OR
              (status<>'running' AND lease IS NULL AND lease_until IS NULL))
    );
    CREATE INDEX IF NOT EXISTS voice_evaluation_exec_history ON voice_evaluation_executions(
        tenant,project_id,contract_version,workflow_id,created_at DESC,id);
    CREATE INDEX IF NOT EXISTS voice_evaluation_queued ON voice_evaluation_executions(
        created_at,tenant,project_id,contract_version,workflow_id,id) WHERE status='queued';
    CREATE INDEX IF NOT EXISTS voice_evaluation_leases ON voice_evaluation_executions(
        lease_until,tenant,project_id,contract_version,workflow_id,id) WHERE status='running';
    CREATE INDEX IF NOT EXISTS voice_evaluation_active_schedule ON voice_evaluation_executions(
        tenant,project_id,contract_version,workflow_id) WHERE source='schedule'
        AND status IN ('queued','running');
    """)


def _future(stamp, seconds):
    return (datetime.fromisoformat(stamp) + timedelta(seconds=seconds)).isoformat()


def _scope(row):
    return row["tenant"], row["project_id"], row["contract_version"]


def _workflow_row(db, scope, identifier, *, required=True):
    row = db.execute(
        f"SELECT * FROM voice_evaluation_workflows WHERE {SCOPE} AND id=?",
        (*scope, identifier),
    ).fetchone()
    if row is None and required:
        raise HTTPException(404, "评测流程不存在。")
    return row


def _workflow_doc(row):
    return {
        **load(row["configuration"]),
        "enabled": bool(row["enabled"]),
        "next_due": row["next_due"],
        "created_at": row["created_at"],
        "message": row["message"],
    }


def get_workflow(db, scope, identifier, *, required=True):
    row = _workflow_row(db, scope, identifier, required=required)
    return _workflow_doc(row) if row is not None else None


def save_workflow(db, scope, u, configuration, fingerprint):
    identifier = configuration["id"]
    prior = _workflow_row(db, scope, identifier, required=False)
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "该编号已绑定另一份评测流程，请使用新编号。")
        return _workflow_doc(prior)
    created = now()
    interval = configuration.get("interval_minutes")
    next_due = _future(created, 60 * interval) if interval else None
    db.execute(
        """INSERT INTO voice_evaluation_workflows(
            tenant,project_id,contract_version,id,actor_id,configuration,fingerprint,
            created_at,interval_minutes,enabled,next_due)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            *scope,
            identifier,
            u["id"],
            dump(configuration),
            fingerprint,
            created,
            interval,
            int(next_due is not None),
            next_due,
        ),
    )
    audit(
        db,
        u,
        "voice.assessment.workflow.save",
        identifier,
        {
            "project_id": scope[1],
            "contract_version": scope[2],
            "interval_minutes": interval,
        },
    )
    return get_workflow(db, scope, identifier)


def _page(rows, limit, offset, present):
    return {
        "items": [present(row) for row in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def list_workflows(db, scope, limit, offset):
    rows = db.execute(
        f"""SELECT * FROM voice_evaluation_workflows WHERE {SCOPE}
            ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",
        (*scope, limit + 1, offset),
    ).fetchall()
    return _page(rows, limit, offset, _workflow_doc)


def _member(db, actor_id, tenant):
    person = membership(db, actor_id, tenant)
    if not person or person["role"] != "fde" or person["mode"] != "full":
        return None
    return dict(person, is_agent=False)


def _pause(db, scope, identifier, message, stamp):
    db.execute(
        f"""UPDATE voice_evaluation_workflows SET enabled=0,next_due=NULL,message=?
            WHERE {SCOPE} AND id=?""",
        (message, *scope, identifier),
    )
    # A paused schedule cannot publish a result from an older in-flight lease.
    db.execute(
        f"""UPDATE voice_evaluation_executions
            SET status='failed',message=?,finished_at=?,lease=NULL,lease_until=NULL
            WHERE {SCOPE} AND workflow_id=? AND source='schedule'
              AND status IN ('queued','running')""",
        (message, stamp, *scope, identifier),
    )


def toggle_workflow(db, scope, identifier, enabled, u):
    row = _workflow_row(db, scope, identifier)
    interval = row["interval_minutes"]
    if enabled:
        if interval is None:
            raise HTTPException(422, "此流程仅支持手动运行。")
        if u["id"] != row["actor_id"] or _member(db, row["actor_id"], scope[0]) is None:
            raise HTTPException(403, "仅流程创建者可以启用定时运行。")
    if bool(row["enabled"]) == enabled:
        return _workflow_doc(row)
    stamp = now()
    if enabled:
        db.execute(
            f"""UPDATE voice_evaluation_workflows SET enabled=1,next_due=?,message=NULL
                WHERE {SCOPE} AND id=?""",
            (_future(stamp, interval * 60), *scope, identifier),
        )
    else:
        _pause(db, scope, identifier, "定时运行已暂停。", stamp)
    audit(
        db,
        u,
        "voice.assessment.workflow.toggle",
        identifier,
        {"project_id": scope[1], "contract_version": scope[2], "enabled": enabled},
    )
    return get_workflow(db, scope, identifier)


_PUBLIC_JOB_FIELDS = (
    "id",
    "workflow_id",
    "status",
    "source",
    "due_at",
    "created_at",
    "started_at",
    "finished_at",
    "message",
)
_RESULT_FIELDS = (
    "selection",
    "left_run_id",
    "right_run_id",
    "comparison",
    "steps",
    "as_of",
)


def _job_doc(row, *, detail=True):
    result = {name: row[name] for name in _PUBLIC_JOB_FIELDS}
    if detail and row["result"]:
        payload = load(row["result"], {})
        result.update(
            {name: payload[name] for name in _RESULT_FIELDS if name in payload}
        )
    return result


def _execution_row(db, scope, identifier, execution_id):
    return db.execute(
        f"""SELECT * FROM voice_evaluation_executions
            WHERE {SCOPE} AND workflow_id=? AND id=?""",
        (*scope, identifier, execution_id),
    ).fetchone()


def get_execution(db, scope, identifier, execution_id):
    row = _execution_row(db, scope, identifier, execution_id)
    if row is None:
        raise HTTPException(404, "流程运行记录不存在。")
    return _job_doc(row)


def list_executions(db, scope, identifier, limit, offset):
    _workflow_row(db, scope, identifier)
    rows = db.execute(
        f"""SELECT id,workflow_id,status,source,due_at,created_at,started_at,finished_at,message
            FROM voice_evaluation_executions WHERE {SCOPE} AND workflow_id=?
            ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",
        (*scope, identifier, limit + 1, offset),
    ).fetchall()
    return _page(rows, limit, offset, lambda row: _job_doc(row, detail=False))


def _insert(db, scope, identifier, execution_id, actor_id, stamp, due_at=None):
    db.execute(
        """INSERT INTO voice_evaluation_executions(
            tenant,project_id,contract_version,workflow_id,id,actor_id,status,source,
            created_at,due_at) VALUES(?,?,?,?,?,?,'queued',?,?,?)""",
        (
            *scope,
            identifier,
            execution_id,
            actor_id,
            "schedule" if due_at else "manual",
            stamp,
            due_at,
        ),
    )


def enqueue(db, scope, identifier, execution_id, u):
    _workflow_row(db, scope, identifier)
    if execution_id.startswith(SCHEDULE_PREFIX):
        raise HTTPException(422, "手动运行编号不能使用定时任务前缀。")
    prior = _execution_row(db, scope, identifier, execution_id)
    if prior:
        return _job_doc(prior)
    _insert(db, scope, identifier, execution_id, u["id"], now())
    audit(
        db,
        u,
        "voice.assessment.workflow.enqueue",
        execution_id,
        {
            "project_id": scope[1],
            "contract_version": scope[2],
            "workflow_id": identifier,
        },
    )
    return get_execution(db, scope, identifier, execution_id)


def _due(db, stamp):
    return db.execute(
        """SELECT * FROM voice_evaluation_workflows
           WHERE enabled=1 AND next_due<=?
           ORDER BY next_due,tenant,project_id,contract_version,id LIMIT 1""",
        (stamp,),
    ).fetchone()


def _dispatch_due(db, workflow, stamp):
    scope = _scope(workflow)
    identifier = workflow["id"]
    owner = _member(db, workflow["actor_id"], scope[0])
    if owner is None:
        _pause(db, scope, identifier, "创建者授权已变化，定时运行已暂停。", stamp)
        return

    # Coalesce missed intervals, preserve calendar alignment across late polls.
    interval = timedelta(minutes=workflow["interval_minutes"])
    first = datetime.fromisoformat(workflow["next_due"])
    slot = first + interval * ((datetime.fromisoformat(stamp) - first) // interval)
    due_at = slot.isoformat()
    pending = db.execute(
        f"""SELECT 1 FROM voice_evaluation_executions
            WHERE {SCOPE} AND workflow_id=? AND source='schedule'
              AND status IN ('queued','running') LIMIT 1""",
        (*scope, identifier),
    ).fetchone()
    db.execute(
        f"""UPDATE voice_evaluation_workflows SET next_due=?,message=?
            WHERE {SCOPE} AND id=?""",
        (
            (slot + interval).isoformat(),
            "上次定时运行仍在处理，已跳过本次。" if pending else None,
            *scope,
            identifier,
        ),
    )
    if pending:
        return
    execution_id = SCHEDULE_PREFIX + digest(dump([*scope, identifier, due_at]))[:32]
    if _execution_row(db, scope, identifier, execution_id) is None:
        _insert(db, scope, identifier, execution_id, owner["id"], stamp, due_at)
        audit(
            db,
            owner,
            "voice.assessment.workflow.schedule",
            execution_id,
            {
                "project_id": scope[1],
                "contract_version": scope[2],
                "workflow_id": identifier,
                "due_at": due_at,
            },
        )


def _candidate(db, stamp):
    expired = db.execute(
        """SELECT * FROM voice_evaluation_executions
           WHERE status='running' AND lease_until<=?
           ORDER BY lease_until,tenant,project_id,contract_version,workflow_id,id LIMIT 1""",
        (stamp,),
    ).fetchone()
    return (
        expired
        if expired
        else db.execute(
            """SELECT * FROM voice_evaluation_executions WHERE status='queued'
           ORDER BY created_at,tenant,project_id,contract_version,workflow_id,id LIMIT 1"""
        ).fetchone()
    )


def _finish(db, job, status, message, *, result=None, stamp=None):
    # Claim ownership is always checked in the enclosing write transaction.
    db.execute(
        f"""UPDATE voice_evaluation_executions SET status=?,message=?,result=?,
            finished_at=?,lease=NULL,lease_until=NULL WHERE {SCOPE} AND workflow_id=? AND id=?""",
        (
            status,
            message,
            dump(result) if result is not None else None,
            stamp or now(),
            *_scope(job),
            job["workflow_id"],
            job["id"],
        ),
    )
    delivery_hooks.voice(db, job, status, result)


def _eligible_user(db, job, workflow):
    if job["source"] == "schedule" and (
        not workflow["enabled"] or workflow["actor_id"] != job["actor_id"]
    ):
        return None
    return _member(db, job["actor_id"], job["tenant"])


def _unauthorized(db, job, stamp):
    if job["source"] == "schedule":
        _pause(
            db,
            _scope(job),
            job["workflow_id"],
            "创建者授权已变化，定时运行已暂停。",
            stamp,
        )
    else:
        _finish(db, job, "failed", "发起者授权已变化，流程已停止。", stamp=stamp)


def _claim(db, row, stamp):
    scope = _scope(row)
    workflow = _workflow_row(db, scope, row["workflow_id"])
    user = _eligible_user(db, row, workflow)
    if user is None:
        _unauthorized(db, row, stamp)
        return None
    attempt = row["attempt"] + 1
    if attempt > MAX_CLAIMS:
        _finish(db, row, "failed", "执行多次中断，请检查后重新运行。", stamp=stamp)
        return None
    lease = uid("eval_")
    lease_until = _future(stamp, LEASE_SECONDS)
    started_at = row["started_at"] or stamp
    db.execute(
        f"""UPDATE voice_evaluation_executions SET status='running',lease=?,
            lease_until=?,attempt=?,started_at=? WHERE {SCOPE} AND workflow_id=? AND id=?""",
        (
            lease,
            lease_until,
            attempt,
            started_at,
            *scope,
            row["workflow_id"],
            row["id"],
        ),
    )
    job = dict(
        row,
        status="running",
        lease=lease,
        lease_until=lease_until,
        attempt=attempt,
        started_at=started_at,
        as_of=row["due_at"] or row["created_at"],
    )
    return job, _workflow_doc(workflow), user


def _live(db, job, stamp):
    current = _execution_row(db, _scope(job), job["workflow_id"], job["id"])
    return (
        current is not None
        and current["status"] == "running"
        and current["lease"] == job["lease"]
        and current["lease_until"] > stamp
    )


def run_once(connect):
    """Dispatch/claim with short SQLite transactions and score outside the writer."""
    stamp = now()
    with connect() as db:
        if _due(db, stamp) is None and _candidate(db, stamp) is None:
            return False

    with connect(write=True) as db:
        stamp = now()
        due = _due(db, stamp)
        if due is not None:
            _dispatch_due(db, due, stamp)
        row = _candidate(db, stamp)
        claim = _claim(db, row, stamp) if row is not None else None
    if claim is None:
        return True

    from . import voice_assessment_workflows

    job, workflow, user = claim
    try:
        result = voice_assessment_workflows.calculate_execution(
            connect, job, workflow, user
        )
        with connect(write=True) as db:
            stamp = now()
            if not _live(db, job, stamp):
                return True
            latest = _workflow_row(db, _scope(job), job["workflow_id"])
            user = _eligible_user(db, job, latest)
            if user is None:
                _unauthorized(db, job, stamp)
                return True
            status = result.get("status", "completed")
            if status == "waiting":
                payload = result
                message = "缺少评测证据，请检查数据来源和选取规则。"
            elif status == "completed":
                payload = voice_assessment_workflows.persist_execution(
                    db, job, workflow, user, result
                )
                message = None
            else:
                raise ValueError("unexpected execution status")
            public = {name: payload[name] for name in _RESULT_FIELDS if name in payload}
            public.setdefault("as_of", job["as_of"])
            _finish(db, job, status, message, result=public, stamp=stamp)
            audit(
                db,
                user,
                "voice.assessment.workflow.finish",
                job["id"],
                {
                    "project_id": job["project_id"],
                    "contract_version": job["contract_version"],
                    "workflow_id": job["workflow_id"],
                    "status": status,
                },
            )
    except Exception as error:  # noqa: BLE001
        # Never expose exception details or commit half-written scoring records.
        LOG.warning("Assessment workflow execution failed (%s)", type(error).__name__)
        with connect(write=True) as db:
            stamp = now()
            if _live(db, job, stamp):
                latest = _workflow_row(db, _scope(job), job["workflow_id"])
                if _eligible_user(db, job, latest) is None:
                    _unauthorized(db, job, stamp)
                else:
                    _finish(
                        db,
                        job,
                        "failed",
                        "流程执行失败，请核对来源和配置后重新运行。",
                        stamp=stamp,
                    )
    return True
