"""An observation total must still refer to the original requests at decision time."""

import pytest

from fdg.core import dump, load
from tests.support import client_for, fresh_app
from tests.test_experiment_history_closure import control_request
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok


@pytest.fixture
def observed():
    app = fresh_app()
    try:
        with client_for(app) as c:
            run = past_observations(app, c)
            row = control_request(run, 33)
            batch = act(
                c, run, "feed", items=[row, row], feed_operation="shared-obs-33"
            )
            assert (batch["last_batch"]["new"], batch["last_batch"]["duplicates"]) == (
                1,
                1,
            )
            yield app, c, batch, row
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("change", ["missing", "replaced", "unchanged"])
@pytest.mark.parametrize("action", ["feed", "finish"])
def test_observation_snapshot_must_survive_until_next_batch_or_finish(
    observed, change, action
):
    app, c, run, row = observed
    rid = run["id"]
    if change != "unchanged":
        with app.state.connect(write=True) as db:
            sql = (
                "DELETE FROM opt_exposures"
                if change == "missing"
                else "UPDATE opt_exposures SET request_id='different-source'"
            )
            assert (
                db.execute(
                    sql + " WHERE tenant='jc' AND run_id=? AND request_id=?",
                    (rid, row["request_id"]),
                ).rowcount
                == 1
            )
    result = act(
        c,
        run,
        action,
        **(
            {"items": [control_request(run, i) for i in range(80, 83)]}
            if action == "feed"
            else {}
        ),
    )
    current = ok(c.get(URL + "/" + rid))
    assert current["state"] == result["state"]
    if change == "unchanged":
        if action == "feed":
            assert result["last_batch"]["new"] == 3 and result["state"] == "running"
        else:
            assert (
                result["outcome"] == "improved" and not result["proposal"]["published"]
            )
        return
    assert current["state"] == "restored" and current["outcome"] == "interrupted", (
        current["state"],
        current.get("outcome"),
    )
    assert current["restore"]["verified"] and current["target"]["pct"] == 0
    assert "proposal" not in current and not current["metrics"]
    assert "观测" in current["reason"] and "依据" in current["reason"]
    assert current["excluded_observations"] == (60 if change == "missing" else 61)
    assert "batch" not in current["history"][0]["detail"]
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
                (rid,),
            ).fetchone()[0]
            == current["excluded_observations"]
        )


def test_same_operation_and_version_cannot_lend_a_receipt_to_different_run(observed):
    app, c, first, row = observed
    act(c, first, "stop")
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM opt_targets WHERE tenant='jc' AND owner_run IS NULL")
    run = past_observations(app, c, source="generated")
    op = {"feed_operation": "shared-obs-33"}
    second = act(c, run, "feed", count=4, **op)
    assert second["version"] == first["version"] and second["id"] != first["id"]
    path = URL + "/" + second["id"]
    assert ok(c.get(path, params=op))["feed_receipt"] == second["last_batch"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_history SET detail=? WHERE tenant='jc' AND run_id=? AND version=?",
                (dump(first["history"][0]["detail"]), second["id"], second["version"]),
            ).rowcount
            == 1
        )
    mismatch = c.get(path, params=op)
    assert mismatch.status_code == 409, mismatch.json().get("feed_receipt")
    assert (
        ok(c.get(URL + "/" + first["id"], params=op))["feed_receipt"]
        == first["last_batch"]
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_history SET detail=? WHERE tenant='jc' AND run_id=? AND version=?",
            (dump(second["history"][0]["detail"]), second["id"], second["version"]),
        )
    assert ok(c.get(path, params=op))["feed_receipt"] == second["last_batch"]


def test_old_batch_without_request_snapshot_still_checks_persisted_group_totals(
    observed,
):
    app, c, run, row = observed
    with app.state.connect(write=True) as db:
        record = load(
            db.execute(
                "SELECT data FROM opt_runs WHERE tenant='jc' AND id=?", (run["id"],)
            ).fetchone()[0]
        )
        record.pop("observation_snapshot", None)
        db.execute(
            "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=?",
            (dump(record), run["id"]),
        )
        db.execute(
            "DELETE FROM opt_exposures WHERE tenant='jc' AND run_id=? AND request_id=?",
            (run["id"], row["request_id"]),
        )
    result = act(c, run, "finish")
    assert result["outcome"] == "interrupted" and "proposal" not in result


def test_reloading_an_incomplete_running_batch_cannot_certify_its_totals(observed):
    app, c, run, row = observed
    path = URL + "/" + run["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_exposures SET request_id='other' WHERE tenant='jc' AND run_id=? AND request_id=?",
            (run["id"], row["request_id"]),
        )
    damaged = ok(c.get(path))
    assert damaged.get("observation_mismatch") and not damaged["metrics"]
    assert damaged["state"] == "running" and damaged["version"] == run["version"]
    assert c.get(path + "/observations").status_code == 409
    assert c.get(path, params={"feed_operation": "shared-obs-33"}).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_exposures SET request_id=? WHERE tenant='jc' AND run_id=? AND request_id='other'",
            (row["request_id"], run["id"]),
        )
    restored = ok(c.get(path, params={"feed_operation": "shared-obs-33"}))
    assert restored["metrics"] == run["metrics"] and not restored.get(
        "observation_mismatch"
    )
    assert (
        restored["feed_receipt"] == run["last_batch"]
        and restored["version"] == run["version"]
    )


@pytest.mark.parametrize("missing", [True, False])
def test_restored_json_order_is_irrelevant_but_missing_lease_is_not(observed, missing):
    import json

    app, c, run, _ = observed
    path = URL + "/" + run["id"]
    with app.state.connect(write=True) as db:
        raw = db.execute(
            "SELECT data FROM opt_runs WHERE tenant='jc' AND id=?", (run["id"],)
        ).fetchone()[0]
        state = load(raw)
        if missing:
            state.pop("verified")
        db.execute(
            "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=?",
            (json.dumps(state, sort_keys=True), run["id"]),
        )
    current = ok(c.get(path))
    assert bool(current.get("observation_mismatch")) is missing
    result = act(c, run, "finish")
    assert result["outcome"] == ("interrupted" if missing else "improved")
