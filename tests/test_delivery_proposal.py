"""No local receipt can act as a production release or close a case."""

from datetime import datetime, timedelta, timezone

from fdg import delivery_promotion
from tests.test_delivery_contracts import API, post
from tests.test_delivery_contracts import team as team
from tests.test_delivery_experiments import launch
from tests.test_experiment_return_closure import issue, past_observations
from tests.test_optimization import URL, act, ok


def proposals(r):
    return API + "/proposals/" + r["id"]


def decide(client, p, action, expected=200, **extra):
    return post(
        client,
        API + "/proposals/" + p["run"],
        expected,
        revision=p["revision"],
        action=action,
        note="独立核验",
        **extra,
    )


def test_release_verification_window_regression_rollback(team, monkeypatch):
    app, c, ap = team
    run = act(c, past_observations(app, c), "finish")
    p = ok(c.get(proposals(run)))
    assert p["valid"] and p["status"] == "pending" and not p["published"]
    decide(c, p, "adopt", 403)
    p = decide(ap, p, "defer", due="2099-01-02")
    p = decide(ap, p, "adopt", hours=1)
    clock = datetime.now(timezone.utc) + timedelta(minutes=1)
    monkeypatch.setattr(delivery_promotion, "now", lambda: clock.isoformat())
    release = dict(
        at=clock.isoformat(), version="R3", reference="ref-1", external_approval="Q1"
    )
    sent = decide(c, p, "receipt", operation="release-five", **release)
    assert decide(c, p, "receipt", operation="release-five", **release) == sent
    assert not sent["mature"] and not sent["published"]
    early = ok(ap.get(proposals(run)))
    assert not early["overdue"] and "verify" not in early["actions"]
    from fdg import delivery_work

    monkeypatch.setattr(delivery_work, "now", lambda: clock.isoformat())
    monkeypatch.setattr(delivery_work, "today", lambda: early["due"])
    with app.state.connect(write=True) as db:
        delivery_work.revisit(db)
    assert (
        next(i for i in ok(c.get(API + "/work"))["items"] if i["kind"] == "promotion")[
            "status"
        ]
        == "observing"
    )
    cohort = dict(total=100, known=100, errors=3, lost=0, users=70)
    proof = dict(
        version="R3",
        reference="audit-2",
        control=cohort,
        treatment=dict(cohort, errors=1),
    )
    decide(ap, sent, "verify", 409, at=clock.isoformat(), **proof)
    clock += timedelta(hours=2)
    assert "verify" in ok(ap.get(proposals(run)))["actions"]
    with app.state.connect(write=True) as db:
        delivery_work.revisit(db)
        delivery_work.revisit(db)
    due = next(i for i in ok(c.get(API + "/work"))["items"] if i["kind"] == "promotion")
    assert due["status"] == "open"
    assert (
        sum(
            e["action"] == "due"
            for e in ok(c.get(API + "/work/" + due["id"]))["events"]
        )
        == 1
    )
    p = decide(ap, sent, "verify", at=clock.isoformat(), **proof)
    assert p["status"] == "confirmed" and p["mature"] and not p["published"]
    from tests.test_delivery_contracts import accept, attach_recent, path

    assigned = accept(ap, attach_recent(c, "promotion", run["id"]), 1)
    assert assigned["progress"]["weight"] == 10
    clock += timedelta(hours=1)
    decide(ap, p, "verify", 409, at=clock.isoformat(), **proof)
    p = decide(
        ap,
        p,
        "verify",
        at=clock.isoformat(),
        **dict(proof, reference="audit-3", treatment=cohort),
    )
    assert p["status"] == "regressed"
    assert ok(c.get(path(assigned)))["progress"]["weight"] == 0
    assert any(r["kind"] == "rollback" for r in ok(c.get(API + "/work"))["items"])
    p = decide(
        c, p, "rollback", version="R2", reference="audit-4", at=clock.isoformat()
    )
    p = decide(ap, p, "confirm_rollback")
    assert p["status"] == "rolled_back" and not p["actions"]
    history = ok(c.get(URL + "/" + run["id"]))
    assert not history["proposal"]["published"]
    assert (
        history["state"] == "pending_promotion"
        and history["disposition"] == "rolled_back"
    )


def test_simulation_only_and_original_case_has_own_lifecycle(team):
    _, c, ap = team
    cid = issue(c, "原问题单")
    r = launch(
        c, ap, objective="reply.success.condition", issue=dict(id=cid, version=1)
    )
    done = act(c, act(c, r, "feed", count=2000), "finish")
    p = ok(c.get(proposals(done)))
    p = decide(ap, p, "adopt")
    assert p["status"] == "trial" and not p["published"]
    assert ok(c.get(URL + "/" + done["id"]))["disposition"] == "trial"
    assert ok(ap.get(URL))["runs"][0]["disposition"] == "trial"
    decide(c, p, "receipt", 409)
    original = ok(c.get("/api/cases"))[0]
    assert original["state"] == "new" and original["delivery_requests"][0]["current"]
    ok(
        c.post(
            "/api/cases/" + cid,
            json={"version": 1, "state": "diagnosis", "note": "新增正式依据"},
        )
    )
    latest = ok(c.get("/api/cases"))[0]
    assert latest["version"] == 2 and not latest["delivery_requests"][0]["current"]
    assert not ok(c.get(proposals(done)))["valid"]
    assert ok(c.get(URL + "/" + done["id"]))["disposition"] == "stale"
