"""Durable, opt-in, local optimization. All requests and workers use temporary DBs."""

import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fdg import optimization as opt
from fdg.main import create_app
from tests.support import client_for, fresh_app


URL = "/api/optimization"


@pytest.fixture
def ops():
    app = fresh_app()
    return app, client_for(app)


def ok(result):
    assert result.status_code == 200, result.text
    return result.json()


def create(client, **plan):
    return ok(client.post(URL, json=plan))


def action(client, run, verb="automate", **body):
    return client.post(
        f"{URL}/{run['id']}/{verb}", json={"version": run["version"], **body}
    )


def read(client, run):
    return ok(client.get(f"{URL}/{run['id']}"))


def tick(app):
    return opt.run_automation_once(app.state.connect)


def drain(app):
    for _ in range(10):
        if not tick(app):
            return
    pytest.fail("queue failed to reach a terminal state")


def test_restart_checkpoints_exactly_once_with_retry(ops):
    app, client = ops
    initial = create(client)
    assert initial["automation"] is None
    queued = ok(action(client, initial, auto_gate=True))
    assert queued["automation"]["status"] == "queued"
    assert queued["automation"]["version"] == initial["version"]
    assert queued["automation"]["requested_by"] == "fde"
    assert ok(client.get(URL))["runs"][0]["automation"] == queued["automation"]
    assert ok(action(client, initial, auto_gate=True))["version"] == queued["version"]
    assert action(client, initial, auto_gate=False).status_code == 409
    assert action(client, queued, auto_gate=True).status_code == 409
    assert action(client, queued, "step").status_code == 409
    assert action(client, queued, "search").status_code == 409

    assert tick(app)
    first = read(client, queued)
    assert first["automation"]["status"] == "running"
    assert len(first["rounds"]) == 1 and first["used"] == 6
    assert first["search_deadline"] == queued["search_deadline"]

    path = Path(app.state.tmpdir.name) / "test.sqlite3"
    restarted = create_app(path, testing=True)
    assert tick(restarted)
    candidate = read(client, initial)
    assert candidate["state"] == "candidate"
    assert action(client, candidate, "gate").status_code == 409
    assert candidate["automation"]["status"] == "running"

    assert tick(create_app(path, testing=True))
    assert not tick(app)
    result = ok(action(client, initial, auto_gate=True))
    assert result == read(client, initial)
    assert (
        result["state"] == "approval" and result["automation"]["status"] == "completed"
    )
    assert result["used"] == 9 and len(result["rounds"]) == 2
    assert result["gate"]["passed"] and result["gate"]["total"] == 200
    assert result["target"]["pct"] == 0 and not result.get("approval")
    assert [x["action"] for x in result["history"]][::-1] == [
        "create",
        "automate",
        "auto_step",
        "auto_step",
        "auto_gate",
    ]
    assert action(client, result, auto_gate=True).status_code == 409
    with app.state.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM opt_gates").fetchone()[0] == 1
        assert db.execute("SELECT COUNT(*) FROM opt_targets").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT COUNT(*) FROM events WHERE action LIKE 'optimization.auto%'"
            ).fetchone()[0]
            == 4
        )
    approver = client_for(app, "approver")
    assert ok(action(approver, result, "approve"))["state"] == "approved"


def test_without_gate_explicit_later_gate_and_old_operation_retry(ops):
    app, client = ops
    initial = create(client, strategy="strict")
    queued = ok(action(client, initial))
    assert queued["automation"]["auto_gate"] is False
    drain(app)
    run = read(client, initial)
    assert run["state"] == "candidate" and "gate" not in run
    assert run["automation"]["status"] == "completed"
    assert action(client, run, auto_gate=False).status_code == 409
    next_job = ok(action(client, run, auto_gate=True))
    assert next_job["automation"]["version"] == run["version"]
    assert ok(action(client, initial))["version"] == next_job["version"]
    drain(app)
    assert read(client, initial)["state"] == "approval"


@pytest.mark.parametrize("after_round", [False, True])
def test_stop_interrupts_queued_and_in_progress_without_new_work(ops, after_round):
    app, client = ops
    initial = create(client)
    queued = ok(action(client, initial, auto_gate=True))
    if after_round:
        assert tick(app)
    assert action(client, initial, "stop").status_code == 409
    stopped = ok(action(client, queued, "stop", note="需复核"))
    assert stopped["state"] == "stopped" and stopped["reason"] == "需复核"
    assert stopped["automation"]["status"] == "cancelled"
    assert not tick(app)
    assert len(stopped["rounds"]) == int(after_round)
    assert ok(action(client, initial, auto_gate=True)) == stopped


@pytest.mark.parametrize(
    "plan,reason",
    [
        ({"max_rounds": 1}, "轮次"),
        ({"max_replays": 1}, "额度"),
        ({"sample_ids": ["MC-01"]}, "独立验收"),
    ],
)
def test_budget_or_gate_failure_ends_search_and_requires_review(ops, plan, reason):
    app, client = ops
    run = ok(action(client, create(client, **plan), auto_gate=True))
    drain(app)
    done = read(client, run)
    assert done["state"] == "review" and reason in done["reason"]
    assert done["automation"]["status"] == "completed"
    assert done["automation"]["message"] == done["reason"]
    assert done["used"] <= done["config"]["max_replays"]
    assert len(done["rounds"]) <= done["config"]["max_rounds"]
    assert action(client, done, auto_gate=True).status_code == 409
    assert done["target"]["pct"] == 0


def test_expired_deadline_after_downtime_does_not_refresh(ops, monkeypatch):
    app, client = ops
    run = ok(action(client, create(client), auto_gate=True))
    monkeypatch.setattr(opt.engine, "now", lambda: "9999-01-01")
    drain(app)
    done = read(client, run)
    assert done["state"] == "review" and "截止" in done["reason"]
    assert done["used"] == 0 and not done["rounds"]


def test_authorization_and_holdout_rechecked_just_before_gate(ops):
    app, client = ops
    run = create(client, strategy="strict")
    assert action(client_for(app, "approver"), run).status_code == 403
    io = client_for(app, tenant="hl")
    assert action(io, create(io)).status_code == 403
    assert action(client, run, tenant="hl").status_code == 422
    assert action(client, run, auto_gate="yes").status_code == 422
    assert action(client, run, approve=True).status_code == 422
    ok(action(client, run, auto_gate=True))
    assert tick(app)
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',json('true'))
                      WHERE tenant='jc' AND id='MC-02'""")
    drain(app)
    hidden = read(client, run)
    assert hidden["restricted"] and hidden["automation"]["status"] == "failed"
    assert all(k not in hidden for k in ["rounds", "snapshot", "winner", "gate"])
    assert "MC-02" not in str(hidden)
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE users SET active=0 WHERE id='fde'",
        "UPDATE memberships SET role='expert' WHERE tenant='jc' AND user_id='fde'",
        "UPDATE tenants SET mode='io' WHERE id='jc'",
        "UPDATE opt_runs SET data=json_set(data,'$.config.max_errors',5)",
        "UPDATE opt_runs SET data=json_set(data,'$.snapshot[0].status','CONFIRMED')",
    ],
)
def test_permission_or_input_drift_blocks_next_dispatch(ops, sql):
    app, client = ops
    auditor = client_for(app, "auditor")
    run = ok(action(client, create(client), auto_gate=True))
    with app.state.connect(write=True) as db:
        db.execute(sql)
    drain(app)
    failed = read(auditor, run)
    assert failed["automation"]["status"] == "failed"
    assert failed["state"] == "review" and not failed["rounds"]
    assert "gate" not in failed and failed["target"]["pct"] == 0
    assert failed["history"][0]["action"] == "auto_failed"


def test_interrupted_gate_rolls_back_side_effect_and_records_safe_failure(
    ops, monkeypatch
):
    app, client = ops
    run = ok(action(client, create(client, strategy="strict"), auto_gate=True))
    assert tick(app)
    real_gate = opt.engine.acceptance

    def interrupted(db, tenant, r):
        real_gate(db, tenant, r)
        raise RuntimeError("hidden details should stay out of API and history")

    monkeypatch.setattr(opt.engine, "acceptance", interrupted)
    drain(app)
    failed = read(client, run)
    assert failed["automation"]["status"] == "failed"
    assert failed["state"] == "review" and "gate" not in failed
    assert "hidden details" not in str(failed)
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0


def test_concurrent_workers_and_loss_of_process_before_commit(ops, monkeypatch):
    app, client = ops
    run = ok(action(client, create(client, strategy="strict"), auto_gate=True))
    assert tick(app)
    real_gate = opt.engine.acceptance

    def crash(db, tenant, r):
        real_gate(db, tenant, r)
        raise SystemExit()

    with monkeypatch.context() as mp:
        mp.setattr(opt.engine, "acceptance", crash)
        with pytest.raises(SystemExit):
            tick(app)
    assert read(client, run)["state"] == "candidate"
    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(tick, [app] * 8))
    assert sum(results) == 1
    assert read(client, run)["state"] == "approval"
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 1


def test_background_worker_drains_queue_without_browser(ops):
    app, client = ops
    run = ok(action(client, create(client), auto_gate=True))

    async def exercise():
        worker = asyncio.create_task(opt.automation_worker(app.state.connect))
        try:
            async with asyncio.timeout(5):
                while (await asyncio.to_thread(read, client, run))[
                    "state"
                ] != "approval":
                    await asyncio.sleep(0.03)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(exercise())
    assert not tick(app)


def test_atomic_creation_operation_retry_and_blocked_states(ops):
    app, client = ops
    path = URL + "/automated-runs"
    body = {"operation": "request-01", "plan": {}, "auto_gate": True}
    run = ok(client.post(path, json=body))
    assert run["automation"]["status"] == "queued"
    assert ok(client.post(path, json=body)) == run
    assert client.post(path, json={**body, "auto_gate": False}).status_code == 409
    assert client.post(path, json={**body, "plan": {"pct": 10}}).status_code == 409
    drain(app)
    assert ok(client.post(path, json=body))["state"] == "approval"
    assert ok(client.get(URL))["summary"]["runs"] == 1
    for sid, state in [("LC-07", "handoff"), ("MC-03", "stable")]:
        no_job = {**body, "operation": "no-job-" + sid, "plan": {"sample_ids": [sid]}}
        stopped = ok(client.post(path, json=no_job))
        assert stopped["state"] == state and stopped["automation"] is None
        assert ok(client.post(path, json=no_job)) == stopped
    assert not tick(app)
    assert client.post(path, json={**body, "operation": "short"}).status_code == 422
    assert client_for(app, "approver").post(path, json=body).status_code == 403
    assert client_for(app, tenant="hl").post(path, json=body).status_code == 403


def test_atomic_creation_discards_partial_run_when_queue_fails(ops):
    app, client = ops
    with app.state.connect(write=True) as db:
        db.execute("""CREATE TRIGGER interrupted BEFORE INSERT ON opt_automations
                      BEGIN SELECT RAISE(ABORT, 'queue failure'); END""")
    path = URL + "/automated-runs"
    payload = {"operation": "request-01", "plan": {}}
    assert client.post(path, json=payload).status_code == 409
    assert ok(client.get(URL))["summary"]["runs"] == 0
    with app.state.connect(write=True) as db:
        db.execute("DROP TRIGGER interrupted")
    assert ok(client.post(path, json=payload))["automation"]["status"] == "queued"


def test_creation_receipt_survives_restart_and_is_read_only(ops):
    app, client = ops
    create_path = URL + "/automated-runs"
    op = "creation-recovery-01"
    lookup = create_path + "/receipt/" + op
    body = {"operation": op, "plan": {}, "auto_gate": False}
    missing = {"operation": op, "actor": "fde", "tenant": "jc", "run_id": None}
    assert ok(client.get(lookup)) == missing
    created = ok(client.post(create_path, json=body))
    expected = dict(missing, run_id=created["id"])
    assert ok(client.get(lookup)) == expected
    assert (
        client.post(
            URL + "/creation-receipt", json={"operation": op, "recover": True}
        ).status_code
        == 409
    )
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as again:
        assert ok(again.get(lookup)) == expected
        assert ok(again.post(create_path, json=body))["id"] == created["id"]
        assert (
            again.post(create_path, json=dict(body, auto_gate=True)).status_code == 409
        )
        drain(restarted)
        assert ok(again.get(lookup)) == expected
        run = read(again, created)
        assert run["used"] == 9 and len(run["rounds"]) == 2
        assert run["state"] == "candidate"
        with restarted.state.connect() as db:
            for table in ("opt_runs", "opt_run_requests", "opt_automations"):
                assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
        other = ok(again.post(create_path, json=dict(body, operation="explicit-new")))
        assert other["id"] != created["id"]


def test_creation_receipt_is_scoped_and_does_not_guess_legacy_kind(ops):
    app, client = ops
    path = URL + "/automated-runs"
    lookup = path + "/receipt/"
    op = "typed-automatic"
    body = {"operation": op, "plan": {"sample_ids": ["MC-03"]}}
    first = ok(client.post(path, json=body))
    assert first["automation"] is None
    assert ok(client.get(lookup + op))["run_id"] == first["id"]
    assert client.get(lookup + "short").status_code == 422
    with client_for(app, "auditor") as auditor, client_for(app, tenant="hl") as other:
        assert auditor.get(lookup + op).status_code == 403
        assert other.get(lookup + op).status_code == 403
    create(client, operation="manual-only-01")
    assert client.get(lookup + "manual-only-01").status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_run_requests SET digest=substr(digest,-64) WHERE operation=?",
            (op,),
        )
    # A legacy digest can only be matched against the complete, unchanged request.
    assert client.get(lookup + op).status_code == 409
    assert ok(client.post(path, json=body))["id"] == first["id"]
    assert client.post(path, json=dict(body, plan={})).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_run_requests SET actor='other-fde' WHERE operation=?", (op,)
        )
    assert ok(client.get(lookup + op))["run_id"] is None


def test_newly_restricted_snapshot_rejected_before_enqueue(ops):
    app, client = ops
    run = create(client)
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',json('true'))
                      WHERE tenant='jc' AND id='MC-03'""")
    assert action(client, run, auto_gate=True).status_code == 409
    assert not tick(app)
    assert read(client, run)["automation"] is None


def test_invalid_preexisting_candidate_never_reaches_gate(ops):
    app, client = ops
    run = ok(action(client, create(client), "search"))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.winner.digest','changed')"
        )
    ok(action(client, run, auto_gate=True))
    drain(app)
    failed = read(client, run)
    assert failed["automation"]["status"] == "failed"
    assert "候选摘要" in failed["reason"] and "gate" not in failed


def test_transient_storage_error_retries_same_round_without_budget_loss(
    ops, monkeypatch
):
    app, client = ops
    run = ok(action(client, create(client), auto_gate=True))
    real_search = opt.engine.search
    calls = 0

    def fail_once(run, automatic):
        nonlocal calls
        calls += 1
        real_search(run, automatic)
        if calls == 1:
            raise sqlite3.OperationalError("database temporarily unavailable")

    monkeypatch.setattr(opt.engine, "search", fail_once)

    async def exercise():
        worker = asyncio.create_task(opt.automation_worker(app.state.connect))
        try:
            async with asyncio.timeout(5):
                while (await asyncio.to_thread(read, client, run))[
                    "state"
                ] != "approval":
                    await asyncio.sleep(0.05)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)

    asyncio.run(exercise())
    finished = read(client, run)
    assert calls == 3 and finished["used"] == 9 and len(finished["rounds"]) == 2


def catalog_run(client, run):
    return next(r for r in ok(client.get(URL))["runs"] if r["id"] == run["id"])


@pytest.mark.parametrize("during_gate", [False, True])
def test_record_conflict_rolls_back_whole_step_and_releases_queue(ops, during_gate):
    app, client = ops
    first = ok(action(client, create(client, strategy="strict"), auto_gate=True))
    if during_gate:
        assert tick(app)
    before = read(client, first)
    other = ok(action(client, create(client), auto_gate=True))
    # Fail the final write, after the new history, audit and optional gate.
    with app.state.connect(write=True) as db:
        db.execute(f"""CREATE TRIGGER fail_checkpoint BEFORE UPDATE ON opt_automations
            WHEN NEW.run_id='{first["id"]}' AND json_extract(NEW.payload,'$.status')!='failed'
            BEGIN SELECT RAISE(ABORT, 'private record conflict'); END""")
    drain(app)
    failed = read(client, first)
    assert failed["state"] == "review" and failed["automation"]["status"] == "failed"
    assert failed["history"][0]["action"] == "auto_failed"
    assert failed["history"][1:] == before["history"]
    assert failed["used"] == before["used"] and failed["rounds"] == before["rounds"]
    assert "gate" not in failed and "private record conflict" not in str(failed)
    assert read(client, other)["state"] == "approval"
    with app.state.connect() as db:
        assert [r[0] for r in db.execute("SELECT run_id FROM opt_gates")] == [
            other["id"]
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE resource=? AND action=?",
                (
                    first["id"],
                    "optimization.auto_gate"
                    if during_gate
                    else "optimization.auto_step",
                ),
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM delivery_work WHERE origin=? AND kind='review'",
                (first["id"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("stop", [False, True])
def test_failed_review_receipt_survives_restart_without_reexecuting(
    ops, monkeypatch, stop
):
    app, client = ops
    first = ok(action(client, create(client, strategy="strict"), auto_gate=True))
    assert tick(app)
    before = read(client, first)
    other = ok(action(client, create(client), auto_gate=True))
    with app.state.connect(write=True) as db:
        db.execute(f"""CREATE TRIGGER fail_review BEFORE INSERT ON delivery_work
            WHEN NEW.origin='{first["id"]}' AND NEW.kind='review'
            BEGIN SELECT RAISE(ABORT, 'private review conflict'); END""")

    real = opt.engine.acceptance

    def interrupted(db, tenant, run):
        real(db, tenant, run)
        raise RuntimeError("internal test details")

    with monkeypatch.context() as patch:
        patch.setattr(opt.engine, "acceptance", interrupted)
        assert tick(app)
    waiting = read(client, first)
    retry = waiting.pop("storage_retry")
    assert waiting == before
    assert retry["review_only"] is True and retry["attempts"] == 1 and retry["next_at"]
    assert catalog_run(client, first)["storage_retry"] == retry
    assert "private" not in str(retry) and "internal" not in str(retry)
    with app.state.connect(write=True) as db:
        assert not db.execute("SELECT 1 FROM opt_gates").fetchone()
        db.execute("UPDATE opt_retries SET next_at='2000-01-01'")

    restarted = create_app(
        Path(app.state.tmpdir.name) / "test.sqlite3", testing=True, workers=False
    )
    assert tick(restarted)
    assert read(client, first)["storage_retry"]["attempts"] == 2
    drain(restarted)
    assert read(client, other)["state"] == "approval"
    if stop:
        ok(action(client, before, "stop"))
    with app.state.connect(write=True) as db:
        db.execute("DROP TRIGGER fail_review")
        db.execute("UPDATE opt_retries SET next_at='2000-01-01'")
    with ThreadPoolExecutor(max_workers=3) as pool:
        assert sum(pool.map(tick, [app, restarted, app])) == int(not stop)
    result = read(client, first)
    assert result["state"] == ("stopped" if stop else "review")
    assert result["automation"]["status"] == ("cancelled" if stop else "failed")
    assert result["history"][1:] == before["history"]
    assert result["used"] == before["used"] and "gate" not in result
    assert "storage_retry" not in result and "storage_retry" not in catalog_run(
        client, first
    )
    with app.state.connect() as db:
        assert not db.execute("SELECT 1 FROM opt_retries").fetchone()
        assert [r[0] for r in db.execute("SELECT run_id FROM opt_gates")] == [
            other["id"]
        ]
        assert db.execute(
            "SELECT count(*) FROM delivery_work WHERE origin=? AND kind='review'",
            (first["id"],),
        ).fetchone()[0] == int(not stop)


def test_legacy_storage_retry_keeps_schedule_and_scope_on_upgrade(ops, monkeypatch):
    app, client = ops
    first = ok(action(client, create(client), auto_gate=True))
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE opt_retries")
        db.execute("""CREATE TABLE opt_retries (
            tenant TEXT,run_id TEXT,version INTEGER,attempts INTEGER NOT NULL,next_at TEXT NOT NULL,
            PRIMARY KEY (tenant,run_id,version),
            FOREIGN KEY (tenant,run_id,version) REFERENCES opt_automations(tenant,run_id,version))""")
        db.execute(
            "INSERT INTO opt_retries VALUES ('jc',?,?,1,'2099-01-01')",
            (first["id"], first["automation"]["version"]),
        )
    restarted = create_app(
        Path(app.state.tmpdir.name) / "test.sqlite3", testing=True, workers=False
    )
    assert not tick(restarted)
    expected = {"attempts": 1, "next_at": "2099-01-01"}
    assert read(client, first)["storage_retry"] == expected
    assert catalog_run(client, first)["storage_retry"] == expected
    with app.state.connect(write=True) as db:
        original = db.execute(
            "SELECT meta FROM samples WHERE tenant='jc' AND id='MC-01'"
        ).fetchone()[0]
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    assert "storage_retry" not in read(client, first)
    assert "storage_retry" not in catalog_run(client, first)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=? WHERE tenant='jc' AND id='MC-01'", (original,)
        )
        db.execute("UPDATE opt_retries SET next_at='2000-01-01'")
    with monkeypatch.context() as patch:

        def conflict(*args, **kwargs):
            raise sqlite3.OperationalError("temporary")

        patch.setattr(opt.engine, "search", conflict)
        assert tick(restarted)
    assert read(client, first)["storage_retry"]["attempts"] == 2
    assert (
        catalog_run(client, first)["storage_retry"]
        == read(client, first)["storage_retry"]
    )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_retries SET next_at='2000-01-01'")
    drain(restarted)
    assert read(client, first)["state"] == "approval"
    assert "storage_retry" not in catalog_run(client, first)


def test_parallel_atomic_creation_request_creates_one_run(ops):
    app, client = ops
    payload = {"operation": "same-request", "plan": {}, "auto_gate": True}

    def start(_):
        return ok(client.post(URL + "/automated-runs", json=payload))["id"]

    with ThreadPoolExecutor(max_workers=4) as pool:
        ids = set(pool.map(start, range(6)))
    assert len(ids) == 1
    assert ok(client.get(URL))["summary"]["runs"] == 1
    drain(app)
    assert ok(client.get(URL))["summary"]["waiting"] == 1


def test_selected_snapshot_and_recheck_only_visit_selected_rows_and_holdouts(ops):
    app, _ = ops
    with app.state.connect(write=True) as db:
        db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<2000)
            INSERT INTO samples SELECT tenant,'sample-'||i,title,turns,score,uncertainty,tags,
            chat,outputs,trace,json_set(meta,'$.family','family-'||i,'$.holdout',i=5),
            revision,created_at FROM samples,n WHERE tenant='jc' AND id='LC-07'""")
        # Bound SQLite virtual machine work, independent of wall-clock speed. A tenant
        # scan would visit over 2,000 rows even though this run only references two.
        db.set_progress_handler(lambda: 1, 10000)
        try:
            rows = opt.engine.snapshot(
                db, {"tenant": "jc", "mode": "full"}, ["MC-01", "MC-02"]
            )
            run = {"snapshot": rows}
            assert len(rows) == 2 and not opt.engine.restricted(db, "jc", run)
            db.execute("""UPDATE samples SET meta=json_set(meta,'$.family','family-5')
                          WHERE tenant='jc' AND id='MC-01'""")
            assert opt.engine.restricted(db, "jc", run)
        finally:
            db.set_progress_handler(None, 0)
