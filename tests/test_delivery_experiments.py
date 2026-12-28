"""Delivery decisions require a live basis and one attributable observation source."""

import pytest

from fdg import optimization
from tests.support import client_for, fresh_app
from tests.test_optimization import URL, act, ok, start


@pytest.fixture
def users():
    app = fresh_app()
    try:
        with client_for(app) as fde, client_for(app, "approver") as approver:
            yield app, fde, approver
    finally:
        app.state.tmpdir.cleanup()


def plan(fde, **config):
    return act(
        fde, act(fde, start(fde, pct=50, min_users=10, **config), "search"), "gate"
    )


def launch(fde, ap, **config):
    return act(
        fde, act(fde, act(ap, plan(fde, **config), "approve"), "stage"), "verify"
    )


@pytest.mark.parametrize("first", ["generated", "imported"])
def test_no_cross_source_dilution(users, first):
    app, fde, ap = users
    r = launch(fde, ap)
    batch = {
        "generated": {"count": 4000},
        "imported": {"items": [dict(request_id="req", user_id="one", status=None)]},
    }
    r = act(fde, r, "feed", **batch[first])
    url = URL + "/" + r["id"]
    other = next(k for k in batch if k != first)
    assert (
        fde.post(
            url + "/feed", json=dict(version=r["version"], **batch[other])
        ).status_code
        == 409
    )
    current = ok(fde.get(url))
    assert current == r and current["observation_source"] == first
    if first == "imported":
        closed = act(
            fde,
            r,
            "feed",
            items=[
                dict(request_id=str(i), user_id=str(i), status=None) for i in range(100)
            ],
        )
        assert closed["outcome"] == "guardrail_breached"
        assert (
            all(m["coverage"] == 0 for m in closed["metrics"].values())
            and "proposal" not in closed
        )


def test_plan_source_and_unattributed_history(users):
    app, fde, ap = users
    r = launch(fde, ap, observation_source="generated")
    path = URL + "/" + r["id"]
    assert (
        fde.post(
            path + "/feed",
            json=dict(
                version=r["version"],
                items=[dict(request_id="r", user_id="u", status=None)],
            ),
        ).status_code
        == 409
    )
    closed = act(fde, act(fde, r, "feed", count=4000), "finish")
    assert closed["outcome"] == "improved"
    with app.state.connect(write=True) as db:
        db.execute(
            "DELETE FROM opt_history WHERE run_id=? AND action='feed'", (r["id"],)
        )
    result = ok(fde.get(path))
    assert result["observation_source"] == "unverified" and "proposal" not in result
    assert ok(fde.get(URL))["runs"][0]["observation_mismatch"]


def test_eligibility_and_drift_maintenance(users):
    app, fde, ap = users
    stale = plan(fde)
    live = launch(fde, ap)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
        assert optimization.sweep(db) == 1 and optimization.sweep(db) == 0
    ended = ok(fde.get(URL + "/" + live["id"]))
    assert (
        ended["restore"]["verified"]
        and ended["target"]["pct"] == 0
        and "proposal" not in ended
    )
    assert ended["history"][0]["action"] == "drift"
    expired = plan(fde)
    fresh = plan(fde)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2001-01-01') WHERE id=?",
            (expired["id"],),
        )
        assert optimization.dashboard_summary(db, "jc")["waiting"] == 1
    index = ok(ap.get(URL))
    assert index["summary"]["waiting"] == 1
    for run, expected in [(stale, "stale"), (expired, "expired"), (fresh, "current")]:
        assert (
            next(x for x in index["runs"] if x["id"] == run["id"])["eligibility"]
            == expected
        )
        path = URL + "/" + run["id"]
        assert ok(ap.get(path))["eligibility"] == expected
        assert ap.post(
            path + "/approve", json={"version": run["version"]}
        ).status_code == (200 if expected == "current" else 409)
    assert ok(fde.get(URL))["summary"]["waiting"] == 0


def test_retry_isolated_and_bounded_without_spending_budget(users, monkeypatch):
    import sqlite3

    from tests.test_automation import drain, tick

    app, fde, _ = users
    a, b = [act(fde, start(fde), "automate", auto_gate=True) for _ in range(2)]
    original = optimization.engine.search

    def fail_one(run, automatic):
        original(run, automatic)
        if run["id"] == a["id"]:
            raise sqlite3.OperationalError("injected fixture")

    monkeypatch.setattr(optimization.engine, "search", fail_one)
    assert tick(app)
    deferred = ok(fde.get(URL + "/" + a["id"]))
    assert deferred["storage_retry"]["attempts"] == 1 and not deferred["rounds"]
    drain(app)
    assert ok(fde.get(URL + "/" + b["id"]))["state"] == "approval"
    for _ in range(3):
        with app.state.connect(write=True) as db:
            db.execute("UPDATE opt_retries SET next_at='2000-01-01'")
        tick(app)
    result = ok(fde.get(URL + "/" + a["id"]))
    assert result["automation"]["status"] == "failed" and result["state"] == "review"
    assert (
        result["used"] == 0 and not result["rounds"] and "storage_retry" not in result
    )


def test_revoked_approval_and_incomplete_deadline_cannot_drive_traffic(users):
    app, fde, ap = users
    r = plan(fde)
    url = URL + "/" + r["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2099-01-01') WHERE id=?",
            (r["id"],),
        )
    assert ok(ap.get(url))["eligibility"] == "unverified"
    assert ap.post(url + "/approve", json={"version": r["version"]}).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline',?) WHERE id=?",
            (r["approval_deadline"], r["id"]),
        )
    approved = act(ap, r, "approve")
    live = act(fde, act(fde, approved, "stage"), "verify")
    assert live["traffic_verified"]
    with app.state.connect(write=True) as db:
        db.execute(
            "DELETE FROM memberships WHERE user_id=? AND tenant='jc'",
            (approved["approved_by"],),
        )
        assert optimization.dashboard_summary(db, "jc")["active"] == 0
        assert optimization.sweep(db) == 1
        assert optimization.sweep(db) == 0
    stopped = ok(fde.get(url))
    assert stopped["state"] == "restored" and stopped["target"]["pct"] == 0


def test_stale_approval_alert_is_durable_and_rebuild_is_bound_to_new_inputs(users):
    from tests.test_delivery_work import WORK, items, handle
    from tests.test_delivery_contracts import post

    app, fde, ap = users
    original = plan(fde)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2001-01-01') WHERE id=?",
            (original["id"],),
        )
    post(ap, WORK + "/recheck", 403)
    post(fde, WORK + "/recheck")
    post(fde, WORK + "/recheck")
    (item,) = items(fde, "approval")
    assert item["revision"] == 1 and "过期" in item["reason"]
    preview = ok(fde.post(WORK + "/" + item["id"] + "/preview", json={}))
    replacement = handle(fde, item, "rebuild", confirmation=preview["confirmation"])
    assert (
        ok(fde.get(URL + "/" + replacement["successor"]))["predecessor"]["run_id"]
        == original["id"]
    )
    retired = ok(fde.get(URL + "/" + original["id"]))
    assert retired["approval_deadline"] == "2001-01-01"
    assert retired["eligibility"] == "superseded"
    post(fde, WORK + "/recheck")
    assert items(fde, "approval")[0]["status"] == "linked"
