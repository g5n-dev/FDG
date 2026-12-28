"""Exercise recovery of existing synthetic leases only. Never launch a rollout."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from fdg.core import dump
from fdg.opt_rules import BASELINE
from fdg.opt_target import deadline
from tests.support import client_for, fresh_app
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok


@pytest.fixture
def observed():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c, past_observations(app, c)
    finally:
        app.state.tmpdir.cleanup()


def lose_receipt(app):
    with app.state.connect(write=True) as db:
        assert db.execute("DELETE FROM opt_targets WHERE tenant='jc'").rowcount == 1


def recover_receipt(app):
    with app.state.connect(write=True) as db:
        db.execute(
            "INSERT INTO opt_targets (tenant,baseline) VALUES ('jc',?)",
            (dump(BASELINE),),
        )


@pytest.mark.parametrize("action", ["finish", "stop"])
def test_missing_target_does_not_prove_recovery(observed, action):
    app, c, run = observed
    lose_receipt(app)
    result = act(c, run, action)
    assert result["state"] == "reconcile", result["restore"]
    assert result["restore"]["verified"] is False
    assert result["restore"]["pct"] is None and result["restore"]["digest"] is None
    assert (
        result["target"]["pct"] is None and result["target"]["baseline_digest"] is None
    )
    assert ok(c.get(URL))["target"] == result["target"]
    assert result["outcome"] == "interrupted" and "proposal" not in result
    path = URL + "/" + run["id"]
    assert ok(c.get(path))["restore"] == result["restore"]
    assert c.post(path + "/stop", json={"version": run["version"]}).status_code == 409
    recover_receipt(app)
    done = act(c, result, "stop")
    assert done["state"] == "restored" and done["restore"]["verified"]
    assert (
        done["restore"]["pct"] == 0
        and done["restore"]["digest"] == run["baseline_digest"]
    )
    assert done["excluded_observations"] == 60
    assert not done["metrics"] and "proposal" not in done
    assert ok(c.get(path))["version"] == run["version"] + 2


@pytest.mark.parametrize(
    "retained", ["candidate", "expires", "operation_id", "owner_run"]
)
def test_unowned_or_foreign_residue_cannot_be_certified(observed, retained):
    app, c, run = observed
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE opt_targets SET owner_run=NULL, pct=0, candidate=NULL,
                candidate_digest=NULL, operation_id=NULL, expires=NULL WHERE tenant='jc'"""
        )
        db.execute(
            f"UPDATE opt_targets SET {retained}=? WHERE tenant='jc'",
            (dump(["CONFIRMED"]) if retained == "candidate" else "elsewhere",),
        )
    result = act(c, run, "stop")
    assert result["state"] == "reconcile" and not result["restore"]["verified"]
    assert result["outcome"] == "interrupted" and "proposal" not in result
    with app.state.connect() as db:
        assert db.execute(
            f"SELECT {retained} FROM opt_targets WHERE tenant='jc'"
        ).fetchone()[0]


def test_finish_and_stop_same_version_one_winner(observed):
    app, c, run = observed
    path = URL + "/" + run["id"]
    barrier = Barrier(2, timeout=10)

    def submit(client, action):
        barrier.wait()
        return client.post(path + "/" + action, json={"version": run["version"]})

    with client_for(app, "approver") as other, ThreadPoolExecutor(2) as pool:
        requests = [
            pool.submit(submit, c, "finish"),
            pool.submit(submit, other, "stop"),
        ]
        replies = [request.result() for request in requests]
    assert sorted(x.status_code for x in replies) == [200, 409]
    result = ok(c.get(path))
    winner = "finish" if replies[0].status_code == 200 else "stop"
    assert result["version"] == run["version"] + 1
    assert result["history"][0]["action"] == winner
    assert result["restore"]["verified"] and not result["target"]["owner_run"]
    assert result["target"]["pct"] == 0
    assert result["outcome"] == ("improved" if winner == "finish" else "interrupted")
    assert ("proposal" in result) == (winner == "finish")
    assert ok(c.get(URL))["summary"]["active"] == 0
    assert (
        c.post(path + "/stop", json={"version": result["version"]}).status_code == 409
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
                (run["id"],),
            ).fetchone()[0]
            == 60
        )
        assert (
            db.execute(
                "SELECT count(*) FROM opt_history WHERE tenant='jc' AND run_id=? AND action IN ('finish','stop')",
                (run["id"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize(
    "when", ["before", "future", "expires", "missing", "invalid", "start"]
)
def test_only_observations_within_verified_window_can_count(observed, when):
    app, c, run = observed
    path = URL + "/" + run["id"]
    window = ok(c.get(path))["verified"]
    stamp = {
        "before": deadline(-600),
        "future": deadline(1200),
        "expires": window["expires"],
        "missing": None,
        "invalid": "未知",
        "start": window["at"],
    }[when]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_exposures SET at=? WHERE tenant='jc' AND run_id=? AND request_id='control-1'",
                (stamp, run["id"]),
            ).rowcount
            == 1
        )
    result = act(c, run, "finish")
    assert result["restore"]["verified"] and not result["target"]["owner_run"]
    if when == "start":
        assert result["outcome"] == "improved" and not result["proposal"]["published"]
    else:
        assert result["outcome"] == "interrupted" and result["state"] == "restored"
        assert result["excluded_observations"] == 60 and not result["metrics"]
        assert "proposal" not in result
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT at FROM opt_exposures WHERE tenant='jc' AND run_id=? AND request_id='control-1'",
                (run["id"],),
            ).fetchone()[0]
            == stamp
        )


def test_expiry_and_late_stop_leave_one_receipt_in_own_tenant(observed):
    from fdg.optimization import sweep

    app, c, run = observed
    path = URL + "/" + run["id"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_targets SET expires=? WHERE tenant='jc' AND owner_run=?",
                (deadline(-60), run["id"]),
            ).rowcount
            == 1
        )
        db.execute(
            "INSERT INTO opt_targets (tenant,owner_run,baseline,operation_id,expires) VALUES(?,?,?,?,?)",
            ("hl", run["id"], dump(BASELINE), "other-tenant", deadline(300)),
        )
        assert sweep(db) == 1
        assert sweep(db) == 0
    for action in ("stop", "finish"):
        assert (
            c.post(path + "/" + action, json={"version": run["version"]}).status_code
            == 409
        )
    latest = ok(c.get(path))
    assert latest["version"] == run["version"] + 1
    assert latest["history"][0]["action"] == "expiry"
    assert latest["history"][0]["actor"] == "system"
    assert latest["restore"]["verified"] and latest["outcome"] == "interrupted"
    assert latest["excluded_observations"] == 60 and "proposal" not in latest
    with app.state.connect() as db:
        assert tuple(
            db.execute(
                "SELECT owner_run,operation_id FROM opt_targets WHERE tenant='hl'"
            ).fetchone()
        ) == (run["id"], "other-tenant")
        assert (
            db.execute(
                "SELECT COUNT(*) FROM opt_history WHERE tenant='hl' AND run_id=?",
                (run["id"],),
            ).fetchone()[0]
            == 0
        )


def traffic_snapshot(app):
    with app.state.connect() as db:
        return {
            table: [
                tuple(row)
                for row in db.execute(f"SELECT * FROM {table} ORDER BY rowid")
            ]
            for table in (
                "opt_targets",
                "opt_runs",
                "opt_history",
                "opt_exposures",
                "events",
            )
        }


def check_traffic(c, rid, verified):
    board = {t["id"]: t for t in ok(c.get("/api/dashboard"))["portfolio"]}
    assert board["jc"]["active"] == int(verified)
    assert board["jc"]["traffic_pending"] == int(not verified)
    assert board["hl"]["active"] == board["hl"]["traffic_pending"] == 0
    index = ok(c.get(URL))
    assert index["summary"] == {"active": int(verified), "waiting": 0, "runs": 1}
    assert len(index["runs"]) == 1
    item = index["runs"][0]
    detail = ok(c.get(URL + "/" + rid))
    assert item["id"] == detail["id"] == rid
    assert item["state"] == detail["state"] == "running"
    assert item["version"] == detail["version"]
    assert item["traffic_verified"] is detail["traffic_verified"] is verified


@pytest.mark.parametrize(
    "fault",
    [
        "absent",
        "owner",
        "operation",
        "baseline",
        "candidate",
        "digest",
        "pct",
        "extended",
        "expired",
        "invalid_time",
        "future_start",
        "source",
        "holdout",
        "approval",
    ],
)
def test_traffic_readback_reconciles_dashboard_list_and_detail_without_writes(
    observed, fault
):
    app, c, run = observed
    rid = run["id"]
    with app.state.connect(write=True) as db:
        original = tuple(
            db.execute("SELECT * FROM opt_targets WHERE tenant='jc'").fetchone()
        )
        saved = db.execute(
            "SELECT data FROM opt_runs WHERE tenant='jc' AND id=?", (rid,)
        ).fetchone()[0]
        sample = db.execute(
            "SELECT revision,meta FROM samples WHERE tenant='jc' AND id='MC-01'"
        ).fetchone()
        if fault == "absent":
            db.execute("DELETE FROM opt_targets WHERE tenant='jc'")
            # A same-ID target in another tenant must not be mistaken for this one.
            db.execute(
                "INSERT INTO opt_targets VALUES(?,?,?,?,?,?,?,?)", ("hl", *original[1:])
            )
        elif fault in ("expired", "invalid_time"):
            expiry = deadline(-10) if fault == "expired" else "not-a-date"
            db.execute("UPDATE opt_targets SET expires=? WHERE tenant='jc'", (expiry,))
            db.execute(
                "UPDATE opt_runs SET data=json_set(data,'$.verified.expires',?) WHERE tenant='jc'",
                (expiry,),
            )
        elif fault == "future_start":
            db.execute(
                "UPDATE opt_runs SET data=json_set(data,'$.verified.at',?) WHERE tenant='jc'",
                (deadline(90),),
            )
        elif fault == "source":
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            )
        elif fault == "holdout":
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            )
        elif fault == "approval":
            db.execute(
                "UPDATE opt_runs SET data=json_remove(data,'$.approval') WHERE tenant='jc'"
            )
        else:
            field, value = {
                "owner": ("owner_run", "another-run"),
                "operation": ("operation_id", "different-operation"),
                "baseline": ("baseline", dump([])),
                "candidate": ("candidate", dump(BASELINE)),
                "digest": ("candidate_digest", "different-policy"),
                "pct": ("pct", 1),
                "extended": ("expires", deadline(7200)),
            }[fault]
            db.execute(f"UPDATE opt_targets SET {field}=? WHERE tenant='jc'", (value,))
    changed = traffic_snapshot(app)
    check_traffic(c, rid, False)
    assert traffic_snapshot(app) == changed
    with app.state.connect(write=True) as db:
        db.execute(
            "INSERT OR REPLACE INTO opt_targets VALUES(?,?,?,?,?,?,?,?)", original
        )
        db.execute(
            "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=?", (saved, rid)
        )
        db.execute(
            "UPDATE samples SET revision=?,meta=? WHERE tenant='jc' AND id='MC-01'",
            tuple(sample),
        )
    restored = traffic_snapshot(app)
    check_traffic(c, rid, True)
    assert traffic_snapshot(app) == restored


def test_traffic_readback_does_not_count_queued_approvals_or_stale_running_copies(
    observed,
):
    app, c, run = observed
    rid = run["id"]
    with app.state.connect(write=True) as db:
        for other, state in (("opt_duplicate", "running"), ("opt_pending", "approval")):
            db.execute(
                """INSERT INTO opt_runs
                          SELECT tenant,?, ?,version,created_at,updated_at,
                              json_set(data, '$.id', ?, '$.state', ?)
                          FROM opt_runs WHERE tenant='jc' AND id=?""",
                (other, state, other, state, rid),
            )
    before = traffic_snapshot(app)
    board = next(t for t in ok(c.get("/api/dashboard"))["portfolio"] if t["id"] == "jc")
    # A copied gate cannot authorize a different run.
    assert (board["runs"], board["waiting"], board["active"]) == (3, 0, 1)
    assert board["traffic_pending"] == 1
    with client_for(app, "auditor") as audit:
        for client in (c, audit):
            index = ok(client.get(URL))
            assert index["summary"] == {"runs": 3, "waiting": 0, "active": 1}
            items = {item["id"]: item for item in index["runs"]}
            assert items["opt_pending"]["eligibility"] == "unverified"
            assert "traffic_verified" not in items["opt_pending"]
            for key in ("opt_duplicate", rid):
                detail = ok(client.get(URL + "/" + key))
                assert (
                    detail["traffic_verified"]
                    is items[key]["traffic_verified"]
                    is (key == rid)
                )
    after = traffic_snapshot(app)
    # Logging a test auditor in and out can append account events.
    for table in ("opt_targets", "opt_runs", "opt_history", "opt_exposures"):
        assert before[table] == after[table]


def test_unconfirmed_traffic_is_a_dashboard_metric_only(observed):
    from fdg.workbench import stats

    app, c, run = observed
    with app.state.connect() as db:
        modules = app.state.modules
        dashboard = stats(db, "jc", modules, with_distributions=True)
        assert dashboard["active"] == 1 and dashboard["traffic_pending"] == 0
        assert "traffic_pending" not in stats(db, "jc", modules)
        absent = stats(db, "jc", {}, with_distributions=True)
        assert "traffic_pending" not in absent and "active" not in absent
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    check_traffic(c, run["id"], False)
    assert ok(c.get(URL + "/" + run["id"]))["restricted"]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    check_traffic(c, run["id"], True)
