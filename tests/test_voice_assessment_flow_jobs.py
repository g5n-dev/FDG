"""Schedule, lease, authorization and idempotency for assessment workflows."""

import sqlite3
from functools import partial
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

import fdg
from fdg import voice_assessment_flow_jobs as jobs
from fdg.core import connect

SCOPE = ("workspace", "project", 1)
OWNER = {"id": "author", "tenant": SCOPE[0], "role": "fde", "mode": "full"}
OTHER = {"id": "other", "tenant": SCOPE[0], "role": "fde", "mode": "full"}
START = "2026-05-16T09:00:00+00:00"


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    db = partial(connect, tmp_path / "workflows.sqlite3")
    with db(write=True) as conn:
        conn.executescript("""
            CREATE TABLE voice_contracts(tenant,project_id,version,
                PRIMARY KEY(tenant,project_id,version));
            INSERT INTO voice_contracts VALUES('workspace','project',1),('workspace','project',2);
            CREATE TABLE users(id,username,name,active);
            INSERT INTO users VALUES('author','author','Author',1),('other','other','Other',1);
            CREATE TABLE memberships(user_id,tenant,role);
            INSERT INTO memberships VALUES('author','workspace','fde'),('other','workspace','fde');
            CREATE TABLE tenants(id,name,mode,industry);
            INSERT INTO tenants VALUES('workspace','评测工作区','full','retail');
            CREATE TABLE events(tenant,actor,role,action,resource,detail,created_at);
            CREATE TABLE reports(id TEXT PRIMARY KEY);
        """)
        jobs.init(conn)
    clock = [START]
    monkeypatch.setattr(jobs, "now", lambda: clock[0])
    return db, clock


def workflow(db, interval=None, identifier="regression"):
    with db(write=True) as conn:
        return jobs.save_workflow(
            conn,
            SCOPE,
            OWNER,
            {"id": identifier, "name": "每日评测", "interval_minutes": interval},
            "initial",
        )


def mock_execution(monkeypatch, calculate, persist=None):
    if persist is None:

        def persist(db, job, workflow, user, result):
            db.execute("INSERT INTO reports VALUES(?)", (job["id"],))
            return result

    monkeypatch.setattr(
        fdg,
        "voice_assessment_workflows",
        SimpleNamespace(calculate_execution=calculate, persist_execution=persist),
        raising=False,
    )


def test_save_and_enqueue_idempotency_and_project_version(workspace, monkeypatch):
    db, _ = workspace
    saved = workflow(db)
    assert saved["enabled"] is False and saved["next_due"] is None
    assert workflow(db) == saved
    with db(write=True) as conn:
        assert (
            jobs.get_workflow(conn, (*SCOPE[:2], 2), saved["id"], required=False)
            is None
        )
        with pytest.raises(HTTPException) as conflict:
            jobs.save_workflow(conn, SCOPE, OWNER, {"id": saved["id"]}, "another")
        assert conflict.value.status_code == 409
        with pytest.raises(HTTPException) as no_schedule:
            jobs.toggle_workflow(conn, SCOPE, saved["id"], True, OWNER)
        assert no_schedule.value.status_code == 422
        with pytest.raises(HTTPException) as reserved:
            jobs.enqueue(conn, SCOPE, saved["id"], "schedule_spoof", OWNER)
        assert reserved.value.status_code == 422
        first = jobs.enqueue(conn, SCOPE, saved["id"], "manual-1", OWNER)
        assert jobs.enqueue(conn, SCOPE, saved["id"], "manual-1", OTHER) == first
        assert first["status"] == "queued" and first["source"] == "manual"
        assert first["due_at"] is None
        with pytest.raises(HTTPException) as missing:
            jobs.get_execution(conn, (SCOPE[0], SCOPE[1], 2), saved["id"], "manual-1")
        assert missing.value.status_code == 404

    def calculate(connect, job, workflow, user):
        assert job["as_of"] == START and user["id"] == OWNER["id"]
        assert user["is_agent"] is False and workflow["id"] == saved["id"]
        return {"comparison": {"rows": []}, "private_payload": "do not return"}

    mock_execution(monkeypatch, calculate)
    assert jobs.run_once(db) is True
    assert jobs.run_once(db) is False
    with db(write=True) as conn:
        result = jobs.get_execution(conn, SCOPE, saved["id"], "manual-1")
        assert jobs.enqueue(conn, SCOPE, saved["id"], "manual-1", OWNER) == result
        assert result["status"] == "completed" and result["comparison"] == {"rows": []}
        assert "private_payload" not in result and "actor_id" not in result
        history = jobs.list_executions(conn, SCOPE, saved["id"], limit=1, offset=0)
        assert len(history["items"]) == 1 and "comparison" not in history["items"][0]
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 1
        assert (
            conn.execute(
                "SELECT count(*) FROM events WHERE action='voice.assessment.workflow.enqueue'"
            ).fetchone()[0]
            == 1
        )


def test_idle_probe_never_requests_writer(workspace):
    db, _ = workspace
    workflow(db, interval=15)

    def probe(write=False):
        assert write is False
        return db()

    assert jobs.run_once(probe) is False


def test_schedule_coalesces_missed_slots_and_rechecks_owner(workspace, monkeypatch):
    db, clock = workspace
    saved = workflow(db, interval=15)
    assert saved["next_due"] == "2026-05-16T09:15:00+00:00"
    clock[0] = "2026-05-16T10:47:00+00:00"

    def calculate(connect, job, workflow, user):
        assert job["source"] == "schedule" and user["id"] == OWNER["id"]
        assert job["due_at"] == job["as_of"] == "2026-05-16T10:45:00+00:00"
        return {"status": "waiting", "selection": {"left": {"selected": 0}}}

    mock_execution(monkeypatch, calculate)
    assert jobs.run_once(db) is True
    assert jobs.run_once(db) is False
    with db(write=True) as conn:
        state = jobs.get_workflow(conn, SCOPE, saved["id"])
        assert state["next_due"] == "2026-05-16T11:00:00+00:00"
        previous = jobs.list_executions(conn, SCOPE, saved["id"], 10, 0)["items"]
        assert len(previous) == 1 and previous[0]["status"] == "waiting"
        report = jobs.get_execution(conn, SCOPE, saved["id"], previous[0]["id"])
        assert report["selection"]["left"]["selected"] == 0
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 0
        conn.execute("DELETE FROM memberships WHERE user_id='author'")
    clock[0] = "2026-05-16T11:01:00+00:00"
    assert jobs.run_once(db) is True
    assert jobs.run_once(db) is False
    with db(write=True) as conn:
        state = jobs.get_workflow(conn, SCOPE, saved["id"])
        assert state["enabled"] is False and state["next_due"] is None
        assert (
            jobs.list_executions(conn, SCOPE, saved["id"], 10, 0)["items"] == previous
        )
        with pytest.raises(HTTPException) as error:
            jobs.toggle_workflow(conn, SCOPE, saved["id"], True, OTHER)
        assert error.value.status_code == 403


def test_pausing_while_calculating_prevents_scheduled_output(workspace, monkeypatch):
    db, clock = workspace
    saved = workflow(db, interval=15)
    clock[0] = "2026-05-16T09:15:01+00:00"

    def calculate(connect, job, workflow, user):
        # Acquiring a writer during scoring also verifies that the queue releases its claim.
        with connect(write=True) as conn:
            assert (
                jobs.toggle_workflow(conn, SCOPE, saved["id"], False, OTHER)["enabled"]
                is False
            )
        return {"comparison": {"rows": [{"value": 1}]}}

    mock_execution(monkeypatch, calculate)
    assert jobs.run_once(db) is True
    with db() as conn:
        rows = jobs.list_executions(conn, SCOPE, saved["id"], 10, 0)["items"]
        assert len(rows) == 1 and rows[0]["status"] == "failed"
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 0
        assert "comparison" not in jobs.get_execution(
            conn, SCOPE, saved["id"], rows[0]["id"]
        )
    with db(write=True) as conn:
        jobs.enqueue(conn, SCOPE, saved["id"], "manual-after-pause", OTHER)
    mock_execution(monkeypatch, lambda *_: {"comparison": {"rows": []}})
    assert jobs.run_once(db) is True
    with db() as conn:
        assert (
            jobs.get_execution(conn, SCOPE, saved["id"], "manual-after-pause")["status"]
            == "completed"
        )


def test_expired_lease_is_reclaimed_once_and_old_worker_cannot_publish(
    workspace, monkeypatch
):
    db, clock = workspace
    saved = workflow(db)
    with db(write=True) as conn:
        jobs.enqueue(conn, SCOPE, saved["id"], "crashed", OWNER)

    def calculate(connect, job, workflow, user):
        if job["attempt"] == 1:
            clock[0] = jobs._future(START, jobs.LEASE_SECONDS + 1)
            assert (
                jobs.run_once(connect) is True
            )  # Simulate a second worker taking the expired lease.
            return {"comparison": {"rows": [{"result": "stale"}]}}
        assert job["attempt"] == 2
        assert job["as_of"] == START
        return {"comparison": {"rows": [{"result": "fresh"}]}}

    mock_execution(monkeypatch, calculate)
    assert jobs.run_once(db) is True
    with db() as conn:
        result = jobs.get_execution(conn, SCOPE, saved["id"], "crashed")
        assert result["comparison"]["rows"][0]["result"] == "fresh"
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 1


def test_rechecks_manual_member_and_rolls_back_partial_report(workspace, monkeypatch):
    db, _ = workspace
    saved = workflow(db)
    with db(write=True) as conn:
        jobs.enqueue(conn, SCOPE, saved["id"], "partial", OWNER)
        jobs.enqueue(conn, SCOPE, saved["id"], "revoked", OWNER)

    def calculate(connect, job, workflow, user):
        if job["id"] == "revoked":
            with connect(write=True) as conn:
                conn.execute("DELETE FROM memberships WHERE user_id='author'")
        return {"comparison": {"rows": []}}

    def persist(db, job, workflow, user, result):
        db.execute("INSERT INTO reports VALUES(?)", (job["id"],))
        raise sqlite3.IntegrityError("private input or provider exception")

    mock_execution(monkeypatch, calculate, persist)
    assert jobs.run_once(db) is True
    assert jobs.run_once(db) is True
    with db() as conn:
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 0
        partial = jobs.get_execution(conn, SCOPE, saved["id"], "partial")
        revoked = jobs.get_execution(conn, SCOPE, saved["id"], "revoked")
        assert partial["status"] == revoked["status"] == "failed"
        assert "private" not in partial["message"]
        assert "授权" in revoked["message"]


def test_repeated_worker_loss_ends_lease_recovery(workspace, monkeypatch):
    db, clock = workspace
    saved = workflow(db)
    with db(write=True) as conn:
        jobs.enqueue(conn, SCOPE, saved["id"], "never-finishes", OWNER)

    claims = []

    def calculate(connect, job, workflow, user):
        # A result arriving after the lease expired does not settle the execution,
        # whether or not another worker has reclaimed it yet.
        claims.append(job["attempt"])
        clock[0] = jobs._future(clock[0], jobs.LEASE_SECONDS + 1)
        return {"comparison": {"rows": []}}

    mock_execution(monkeypatch, calculate)
    for _ in range(jobs.MAX_CLAIMS + 1):
        assert jobs.run_once(db) is True
    assert claims == list(range(1, jobs.MAX_CLAIMS + 1))
    assert jobs.run_once(db) is False
    with db() as conn:
        result = jobs.get_execution(conn, SCOPE, saved["id"], "never-finishes")
        assert result["status"] == "failed"
        assert conn.execute("SELECT count(*) FROM reports").fetchone()[0] == 0
