"""History replay must not switch to generation or combine unrelated pages."""

import pytest

from fdg.opt_rules import assign_arm, fingerprint
from tests.support import client_for, fresh_app
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok


@pytest.fixture
def historical_run():
    app = fresh_app()
    try:
        with client_for(app) as fde:
            yield app, fde, past_observations(app, fde)
    finally:
        app.state.tmpdir.cleanup()


def control_request(run, number):
    user = next(
        name
        for i in range(1000)
        if assign_arm(
            run["id"],
            fingerprint(["jc", run["id"], (name := f"local-{number}-{i}")]),
            50,
        )
        == "control"
    )
    return {"request_id": f"import-{number}", "user_id": user, "status": "PENDING"}


@pytest.mark.parametrize(
    "data",
    [
        {"items": None},
        {"items": []},
        {"items": None, "count": 7},
        {"items": [{"request_id": "r1", "user_id": "u1", "status": None}], "count": 7},
        {
            "items": [{"request_id": "r1", "user_id": "u1", "status": None}],
            "missing_pct": 20,
        },
    ],
)
def test_empty_or_mixed_history_never_generates_synthetic_observations(
    historical_run, data
):
    app, c, run = historical_run
    path = URL + "/" + run["id"]
    response = c.post(path + "/feed", json={"version": run["version"], **data})
    with app.state.connect() as db:
        rows = db.execute(
            "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
            (run["id"],),
        ).fetchone()[0]
    current = ok(c.get(path))
    assert (response.status_code, rows, current["version"]) == (422, 60, run["version"])
    assert current["last_batch"] == run["last_batch"]
    assert [x for x in current["history"] if x["action"] == "feed"] == [
        run["history"][0]
    ]
    assert (
        c.post(
            path + "/feed", json=dict(version=run["version"], count=3, missing_pct=0)
        ).status_code
        == 409
    )
    imported = act(c, run, "feed", items=[control_request(run, i) for i in range(3)])
    assert (
        imported["last_batch"]["new"] == 3
        and imported["last_batch"]["source"] == "imported"
    )


def test_history_duplicates_and_group_pages_bind_the_same_run_version(historical_run):
    app, c, run = historical_run
    path = URL + "/" + run["id"]
    one, two = control_request(run, 1), control_request(run, 2)
    first = act(c, run, "feed", items=[one, one])
    assert first["metrics"]["control"]["total"] == 31
    old = ok(
        c.get(
            path + "/observations",
            params={"arm": "control", "version": first["version"]},
        )
    )
    assert len(old["items"]) == 30
    new = act(c, first, "feed", items=[one, two])
    assert new["metrics"]["control"]["total"] == 32
    stale = c.get(
        path + "/observations",
        params={"arm": "control", "version": first["version"], "offset": 30},
    )
    assert stale.status_code == 409, (
        old["items"][-1]["request_id"],
        stale.json()["items"][0]["request_id"],
    )
    assert new["last_batch"]["source"] == "imported"
    assert new["last_batch"]["version"] == new["version"]
    assert new["history"][0]["detail"]["batch"] == new["last_batch"]
    assert new["history"][1]["detail"]["batch"] == first["last_batch"]
    assert (new["last_batch"]["new"], new["last_batch"]["duplicates"]) == (1, 1)
    pages = [
        ok(
            c.get(
                path + "/observations",
                params={"arm": "control", "version": new["version"], "offset": n},
            )
        )
        for n in (0, 30)
    ]
    assert all(x["version"] == new["version"] for x in pages)
    assert len({i["request_id"] for x in pages for i in x["items"]}) == 32
    assert one["user_id"] not in str(pages)
    rejected = c.post(
        path + "/feed",
        json={
            "version": new["version"],
            "items": [control_request(run, 3), dict(one, status="CONFIRMED")],
        },
    )
    assert rejected.status_code == 409
    reread = ok(c.get(path))
    assert (
        reread["last_batch"] == new["last_batch"]
        and reread["version"] == new["version"]
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
                (run["id"],),
            ).fetchone()[0]
            == 62
        )
