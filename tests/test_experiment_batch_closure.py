"""Recover the caller's own batch, including after a newer feed has landed."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_experiment_history_closure import control_request
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok, start


@pytest.fixture
def experiment():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c, past_observations(app, c)
    finally:
        app.state.tmpdir.cleanup()


def test_later_observation_pages_require_the_original_version(experiment):
    _, c, run = experiment
    path = URL + "/" + run["id"] + "/observations"
    arm = {"arm": "control"}
    first = ok(c.get(path, params=arm))
    latest = act(c, run, "feed", items=[control_request(run, 1)])
    params = dict(arm, offset=30)
    unbound = c.get(path, params=params)
    assert unbound.status_code == 422, (
        first["items"][-1]["request_id"],
        unbound.json()["items"][0]["request_id"],
    )
    assert c.get(path, params=dict(params, version=first["version"])).status_code == 409
    assert (
        len(ok(c.get(path, params=dict(params, version=latest["version"])))["items"])
        == 1
    )


def test_feed_receipt_is_bound_to_the_actor_run_and_batch(experiment):
    app, c, run = experiment
    path = URL + "/" + run["id"]
    other = start(c)
    operation = {"feed_operation": "obs-first-2026"}
    assert ok(c.get(path, params=operation))["feed_receipt"] is None
    first = act(
        c, run, "feed", **operation, items=[control_request(run, i) for i in range(4)]
    )
    second = act(
        c, first, "feed", items=[control_request(run, i) for i in range(4, 11)]
    )
    own = ok(c.get(path, params=operation))
    assert (
        own["feed_receipt"]
        == first["last_batch"]
        == first["history"][0]["detail"]["batch"]
    )
    assert own["last_batch"] == second["last_batch"] and own["feed_receipt"]["new"] == 4
    assert ok(c.get(URL + "/" + other["id"], params=operation))["feed_receipt"] is None
    assert (
        c.post(
            path + "/feed", json=dict(operation, count=7, version=second["version"])
        ).status_code
        == 409
    )
    assert ok(c.get(path))["version"] == second["version"]
    with client_for(app, "auditor") as reviewer, client_for(app, tenant="hl") as hl:
        assert reviewer.get(path, params=operation).status_code == 403
        assert hl.get(path, params=operation).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert c.get(path, params=operation).status_code == 403


def test_same_business_request_and_operation_are_independent_between_runs(experiment):
    app, c, first = experiment
    item = control_request(first, 42)
    payload = dict(items=[item, item], feed_operation="batch-aabbcc")
    a = act(c, first, "feed", **payload)
    # Rotate only the temporary synthetic target. No approval or rollout API.
    act(c, a, "stop")
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM opt_targets WHERE tenant='jc' AND owner_run IS NULL")
    second = past_observations(app, c)
    b = act(c, second, "feed", **payload)
    assert a["id"] != b["id"]
    for run in (a, b):
        row = run["last_batch"]
        assert (row["new"], row["duplicates"]) == (1, 1)
        assert sum(m["total"] for m in run["metrics"].values()) == 61
        assert (
            ok(
                c.get(
                    URL + "/" + run["id"],
                    params={"feed_operation": payload["feed_operation"]},
                )
            )["feed_receipt"]
            == row
        )
    with app.state.connect() as db:
        rows = db.execute(
            "SELECT run_id, subject_hash FROM opt_exposures WHERE tenant='jc' AND request_id=?",
            (item["request_id"],),
        ).fetchall()
    assert {x[0] for x in rows} == {a["id"], b["id"]} and len({x[1] for x in rows}) == 2
