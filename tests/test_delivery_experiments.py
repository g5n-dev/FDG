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


def shift_source(app, delta):
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+? WHERE tenant='jc' AND id='MC-01'",
            (delta,),
        )


def test_recovered_approval_retires_only_its_alert_and_can_drift_again(users):
    from fdg import delivery
    from tests.test_delivery_contracts import post
    from tests.test_delivery_work import WORK, handle, items

    app, fde, approver = users
    run = plan(fde)
    (evidence,) = items(fde, "evidence")
    shift_source(app, 1)
    post(fde, WORK + "/recheck")
    (original,) = items(fde, "approval")
    path = WORK + "/" + original["id"]
    preview = ok(fde.post(path + "/preview", json={}))
    shift_source(app, -1)
    # Re-read eligibility on write, even before the next maintenance sweep.
    assert fde.post(path + "/preview", json={}).status_code == 409
    handle(fde, original, "rebuild", 409, confirmation=preview["confirmation"])
    with app.state.connect(write=True) as db:
        delivery.reconcile(db)
        delivery.reconcile(db)
    returned = ok(fde.get(path))
    assert returned["status"] == "linked" and returned["revision"] == 2
    assert "恢复" in returned["reason"] and "successor" not in returned["payload"]
    assert returned["events"][0]["actor"] == "system"
    assert ok(fde.get(WORK))["open"] == 1 and items(fde, "evidence") == [evidence]
    assert ok(fde.get(URL))["summary"]["waiting"] == 1
    assert ok(fde.get(URL + "/" + run["id"])) == run

    shift_source(app, 1)
    post(fde, WORK + "/recheck")
    post(fde, WORK + "/recheck")
    (again,) = items(fde, "approval")
    assert again["id"] == original["id"] and again["revision"] == 3
    assert again["status"] == "open" and "变化" in again["reason"]
    assert ok(fde.get(WORK))["open"] == 2
    handle(fde, original, "rebuild", 409, confirmation=preview["confirmation"])
    shift_source(app, -1)
    act(approver, run, "approve")
    assert ok(fde.get(path))["status"] == "linked"
    assert items(fde, "evidence") == [evidence]
    assert len(ok(fde.get(URL))["runs"]) == 1


@pytest.mark.parametrize("action", ["stop", "reject"])
def test_obsolete_approval_request_cannot_survive_original_decision(users, action):
    from tests.test_delivery_contracts import post
    from tests.test_delivery_work import WORK, handle, items

    app, fde, reviewer = users
    run = plan(fde, max_replays=100)
    shift_source(app, 1)
    post(fde, WORK + "/recheck")
    (alert,) = items(fde, "approval")
    path = WORK + "/" + alert["id"]
    adjustment = {"max_replays": 200}
    preview = ok(fde.post(path + "/preview", json=adjustment))
    handle(
        fde,
        alert,
        "rebuild",
        adjustment=adjustment,
        confirmation=preview["confirmation"],
    )
    (pending,) = items(reviewer, "approval")
    act(fde if action == "stop" else reviewer, run, action)
    assert not items(reviewer, "approval")
    handle(reviewer, pending, "authorize", 404)
    post(fde, WORK + "/recheck")
    closed = ok(fde.get(path))
    assert closed["status"] == "linked" and not closed["payload"].get("requested")
    assert closed["revision"] == pending["revision"] + 1
    assert fde.post(path + "/preview", json={}).status_code == 409
    assert len(ok(fde.get(URL))["runs"]) == 1


@pytest.mark.parametrize("payload", [None, "[]"])
def test_incomplete_approval_alert_cannot_block_stop(users, payload):
    from fdg import delivery_work
    from tests.test_delivery_work import WORK, items

    app, fde, _ = users
    run = plan(fde)
    shift_source(app, 1)
    with app.state.connect(write=True) as db:
        delivery_work.approval_alerts(db)
    (alert,) = items(fde, "approval")
    path = WORK + "/" + alert["id"]
    original = ok(fde.get(path))["events"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE delivery_work SET payload=? WHERE tenant='jc' AND id=?",
            (payload, alert["id"]),
        )
    assert act(fde, run, "stop")["state"] == "stopped"
    with app.state.connect(write=True) as db:
        delivery_work.approval_alerts(db)
    closed = ok(fde.get(path))
    assert closed["status"] == "linked" and closed["revision"] == 2
    assert not closed["payload"].get("requested")
    assert "附加信息" in closed["events"][0]["detail"]["note"]
    assert closed["events"][1:] == original
    assert fde.post(path + "/preview", json={}).status_code == 409


def test_approval_alert_tracks_expiry_without_undoing_manual_decisions(users):
    from tests.test_delivery_contracts import post
    from tests.test_delivery_work import WORK, handle, items

    app, fde, _ = users
    run = plan(fde)
    shift_source(app, 1)
    post(fde, WORK + "/recheck")
    (alert,) = items(fde, "approval")
    handle(fde, alert, "observe", due="2099-01-01")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2001-01-01') WHERE id=?",
            (run["id"],),
        )
    post(fde, WORK + "/recheck")
    post(fde, WORK + "/recheck")
    (expired,) = items(fde, "approval")
    assert expired["id"] == alert["id"] and expired["revision"] == 3
    assert "过期" in expired["reason"] and expired["status"] == "observing"
    assert expired["due"] == "2099-01-01"
    handle(fde, expired, "dismiss")
    post(fde, WORK + "/recheck")
    assert items(fde, "approval")[0]["status"] == "dismissed"


def test_orphaned_approval_from_upgrade_closes_without_scanning_history(
    users, monkeypatch
):
    from fdg import delivery_hooks, delivery_work
    from tests.test_delivery_work import items

    app, fde, _ = users
    run = plan(fde)
    shift_source(app, 1)
    with app.state.connect(write=True) as db:
        delivery_work.approval_alerts(db)
    (alert,) = items(fde, "approval")
    # An older worker stopped the plan without closing its approval alert.
    with monkeypatch.context() as patch:
        patch.setattr(delivery_hooks, "optimization", lambda *args: None)
        act(fde, run, "stop")
    with app.state.connect(write=True) as db:
        db.execute("""WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<5000)
            INSERT INTO delivery_work(tenant,id,scope,source,origin,kind,status)
            SELECT 'jc','archive-'||i,'scope-'||i,'optimization','old-'||i,
                   CASE WHEN i%2 THEN 'approval' ELSE 'evidence' END,'linked' FROM n""")
        db.set_progress_handler(lambda: 1, 10000)
        try:
            delivery_work.approval_alerts(db)
            delivery_work.approval_alerts(db)
        finally:
            db.set_progress_handler(None, 0)
        row = db.execute(
            "SELECT status,revision FROM delivery_work WHERE tenant='jc' AND id=?",
            (alert["id"],),
        ).fetchone()
        assert tuple(row) == ("linked", 2)
