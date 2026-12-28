"""Durable original -> follow-up -> independently verifiable successor receipts."""

from uuid import uuid4

from tests import test_debug_workspace as debug
from tests import test_voice_assessment_workflows as voice
from tests.support import client_for
from tests.test_automation import drain, read
from tests.test_delivery_contracts import API, post
from tests.test_delivery_contracts import team as team
from tests.test_optimization import URL, act, ok, start

WORK = API + "/work"


def items(c, kind):
    return [i for i in ok(c.get(WORK))["items"] if i["kind"] == kind]


def handle(c, item, action, expected=200, **payload):
    return post(
        c,
        WORK + "/" + item["id"],
        expected,
        revision=item["revision"],
        action=action,
        note="核对来源及范围",
        **payload,
    )


def test_budget_requires_independent_approval_and_replay_does_not_duplicate(team):
    app, c, ap = team
    stable = start(c, sample_ids=["MC-03"])
    assert stable["state"] == "stable" and not ok(c.get(WORK))["items"]
    run = act(c, start(c, max_replays=1), "automate", auto_gate=True)
    drain(app)
    old = read(c, run)
    assert old["state"] == "review"
    (item,) = items(c, "budget")
    path = WORK + "/" + item["id"]
    adjustment = {"max_replays": 100}
    preview = ok(c.post(path + "/preview", json=adjustment))
    assert preview["requires_review"] and preview["increase"]
    assert c.post(path + "/preview", json={}).status_code == 409
    assert not items(ap, "budget")
    assert ok(ap.get(WORK + "?summary=true")) == {"items": [], "open": 0}
    handle(
        c, item, "rebuild", adjustment=adjustment, confirmation=preview["confirmation"]
    )
    (decision,) = items(ap, "budget")
    summary = ok(ap.get(WORK + "?summary=true"))
    assert summary["open"] == 1
    assert summary["items"] == [
        {k: decision[k] for k in ("id", "reason", "status", "owner", "due", "overdue")}
    ]
    assert (
        decision["payload"]["requested"]["max_replays"] == 100
        and "adjustment" not in decision["payload"]
    )
    handle(c, decision, "authorize", 403)
    op = uuid4().hex
    result = handle(ap, decision, "authorize", operation=op)
    assert handle(ap, decision, "authorize", operation=op) == result
    new = ok(c.get(URL + "/" + result["successor"]))
    assert new["config"]["max_replays"] == 100 and new["used"] == 0
    assert new["predecessor"]["run_id"] == old["id"] and new["state"] == "ready"
    assert read(c, run) == old
    assert items(c, "budget")[0]["status"] == "linked"
    remaining = ok(c.get(WORK + "?summary=true"))
    assert remaining["open"] == ok(c.get(WORK))["open"] == 1
    assert remaining["items"][0]["id"] == items(c, "evidence")[0]["id"]
    with client_for(app, tenant="hl") as other:
        assert other.get(path).status_code == 404


def test_evidence_rebuild_confirm_exact_revised_input(team):
    app, c, _ = team
    run = start(c, sample_ids=["LC-07"])
    (item,) = items(c, "evidence")
    assert item["origin"] == run["id"] and run["state"] == "handoff"
    path = WORK + "/" + item["id"]
    assert c.post(path + "/preview", json={}).status_code == 409
    request = ok(c.get(path))["run"]["requests"][0]
    proof = dict(
        sample_id=request["sample_id"],
        request_id=request["request_id"],
        revision=request["revision"],
        occurred_at="2025-05-10T10:00:00+08:00",
        visible_at="2025-05-10T10:02:00+08:00",
        replied_at="2025-05-10T10:05:00+08:00",
        status="PENDING",
        reference="合成回执01",
        claim=False,
    )
    assert (
        c.post(
            path + "/preview",
            json={"supplements": [dict(proof, visible_at="2025-05-11T10:00:00+08:00")]},
        ).status_code
        == 422
    )
    adjustment = {"supplements": [proof]}
    preview = ok(c.post(path + "/preview", json=adjustment))
    assert preview["changed"] and not preview["missing"] and preview["requires_review"]
    handle(c, item, "rebuild", 409, confirmation="wrong", adjustment=adjustment)
    handle(
        c, item, "rebuild", confirmation=preview["confirmation"], adjustment=adjustment
    )
    with client_for(app, "approver") as reviewer:
        (pending,) = items(reviewer, "evidence")
        result = handle(reviewer, pending, "authorize")
    new = ok(c.get(URL + "/" + result["successor"]))
    assert act(c, new, "search")["state"] == "candidate"
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT json_extract(meta,'$.complete') FROM samples WHERE id='LC-07' AND tenant='jc'"
            ).fetchone()[0]
            == 0
        )
    assert (
        ok(c.get(URL + "/" + result["successor"]))["snapshot_digest"]
        != run["snapshot_digest"]
    )
    assert ok(c.get(path))["status"] == "linked"
    assert not read(c, run).get("gate")


def test_voice_waiting_and_failed_metric_do_not_create_customer_case(team):
    app, c, ap = team
    contract = ok(c.post(voice.PROJECTS, json=voice.body()))
    url = voice.path(contract) + "/assessments"
    voice.plan(c, url)
    wf = url + "/evaluations/workflows"
    ok(c.post(wf, json=voice.workflow()))
    endpoint = wf + "/eval-wf/runs"
    voice.add(c, url, "s-left", voice.LEFT, "v1", "one")
    voice.add(c, url, "s-right", voice.RIGHT, "v2", "two", success=False)
    before = ok(c.get("/api/cases"))
    ok(c.post(endpoint, json={"id": "incomplete"}))
    waiting = voice.run_to_end(app, c, endpoint + "/incomplete")
    assert waiting["status"] == "waiting"
    (item,) = items(c, "voice_sample")
    assert not items(ap, "voice_sample")
    handle(c, item, "rerun", 409)
    handle(c, item, "watch")
    voice.add(c, url, "second-left", voice.LEFT, "v1", "two")
    (pending,) = items(c, "voice_sample")
    assert pending["status"] == "running"
    fresh = pending["payload"]["next"]
    completed = voice.run_to_end(app, c, endpoint + "/" + fresh)
    assert completed["status"] == "completed"
    (failed,) = items(c, "voice_metric")
    assert failed["payload"]["gate"] == "failed" and failed["payload"]["delta"] == -100
    assert failed["status"] == "open"
    handle(c, failed, "resolve", 409)
    assert ok(c.get(endpoint + "/incomplete")) == waiting
    assert ok(c.get("/api/cases")) == before
    assert items(c, "voice_sample")[0]["status"] == "verify"
    assert failed["payload"]["left_known"] == failed["payload"]["right_total"] == 1
    handle(c, failed, "watch")
    voice.add(c, url, "off-topic", voice.RIGHT, "v-other", "one")
    assert items(c, "voice_metric")[0]["status"] == "watch"
    voice.add(c, url, "new-pair", voice.RIGHT, "v2", "one")
    running = items(c, "voice_metric")[0]
    assert running["status"] == "running" and running["payload"]["next"] != fresh
    voice.add(c, url, "extra-sample", voice.RIGHT, "v2", "three")
    assert items(c, "voice_metric")[0] == running
    batch = voice.run_to_end(app, c, endpoint + "/" + running["payload"]["next"])
    assert batch["status"] == "completed"
    assert ok(c.get(endpoint + "/" + fresh)) == completed
    from tests.test_delivery_contracts import attach_recent

    baseline = attach_recent(
        c,
        "voice_job",
        fresh,
        voice=dict(project_id=contract["project_id"], version=contract["version"]),
        number=contract["contract_no"],
        start=contract["start_date"],
        end=contract["end_date"],
        clauses=[],
    )
    assert baseline["progress"]["submitted"] == 1
    # More than one contract must be readable on the same database connection.
    from tests.test_delivery_contracts import URL as CONTRACTS, definition

    post(c, CONTRACTS, definition=definition(number="C-02"))
    assert len(ok(c.get(API))["contracts"]) == 2


def test_debug_recurrence_tracks_direct_parent_only(team):
    app, c, ap = team
    base = debug.batch(c)
    rows = [
        {"单号": "1", "标准": 1.0, "原版": 1, "新版": 1.0},
        {"单号": "2", "标准": "复检", "原版": "复检", "新版": "出库"},
        {"单号": "3", "标准": "好", "原版": "坏", "新版": "坏"},
    ]
    parent = ok(c.post(debug.RUNS, json=dict(base, records=rows)))

    def rerun(p, v, first):
        changed = [
            {**x, "新版": a} for x, a in zip(rows, [first, "复检", "好"], strict=True)
        ]
        return ok(
            c.post(
                debug.RUNS,
                json=dict(
                    base, records=changed, parent_id=p["id"], candidate_version=v
                ),
            )
        )

    child = rerun(parent, "v3", 1)
    assert child["outcome"] == "improved" and child["vs_parent"]["regressed"] == 1
    (review,) = items(c, "debug")
    assert ok(c.get(WORK + "?summary=true"))["open"] == 1
    assert ok(ap.get(WORK + "?summary=true")) == {"open": 0, "items": []}
    assert ok(c.get(WORK + "/" + review["id"]))["case_id"] == "1"
    assert not items(ap, "debug")
    rerun(parent, "sibling", 1.0)
    assert items(c, "debug") == [review]
    restored = rerun(child, "v4", 1.0)
    (ready,) = items(c, "debug")
    assert ready["status"] == "verify"
    handle(c, ready, "resolve")
    stable = rerun(restored, "v5", 1.0)
    (kept,) = items(c, "debug")
    assert kept["status"] == "resolved" and kept["current"] == restored["id"]
    from tests.test_delivery_contracts import attach_recent, path

    assigned = attach_recent(c, "work", kept["id"])
    inspected = attach_recent(c, "debug", restored["id"], number="CT-Debug")
    assert assigned["progress"]["submitted"] == inspected["progress"]["submitted"] == 1
    rerun(stable, "v6", 1)
    (again,) = items(c, "debug")
    assert again["id"] == review["id"] and again["status"] == "open"
    assert ok(c.get(path(assigned)))["progress"]["invalid"] == ["T1"]
    assert ok(c.get(path(inspected)))["progress"]["submitted"] == 1
    assert ok(c.get(WORK + "/" + again["id"]))["events"][0]["action"] == "reopen"


def test_upgrade_replays_relevant_events_once_and_due_items_reopen(team):
    from fdg import delivery, delivery_hooks
    from fdg.delivery_store import today

    app, c, reviewer = team
    missing = start(c, sample_ids=["LC-07"])
    stable = start(c, sample_ids=["MC-03"])
    with app.state.connect(write=True) as db:
        # Simulate a stored database from before the delivery module existed.
        for table in (
            "delivery_imports",
            "delivery_signals",
            "delivery_work",
            "delivery_events",
        ):
            db.execute(f"DELETE FROM {table}")
        delivery_hooks.prepare_history(db)
        delivery.reconcile(db)
        delivery.reconcile(db)
    all_items = ok(c.get(WORK))["items"]
    assert (
        len(all_items) == 1 and all_items[0]["origin"] == missing["id"] != stable["id"]
    )
    item = all_items[0]
    handle(c, item, "observe", due=today())
    with app.state.connect(write=True) as db:
        db.execute("UPDATE delivery_imports SET processed=0")
        delivery.reconcile(db)
        delivery.reconcile(db)
    reopened = ok(c.get(WORK + "/" + item["id"]))
    assert restored_actions(reopened) == ["due", "observe", "reported"]
    assert reopened["status"] == "open" and len(items(c, "evidence")) == 1
    assert not items(reviewer, "evidence")


def restored_actions(item):
    return [x["action"] for x in item["events"]]


def test_declining_or_cancelling_the_request_preserves_previous_authority(team):
    app, c, reviewer = team
    run = act(c, start(c, max_replays=1), "automate", auto_gate=True)
    drain(app)
    item = items(c, "budget")[0]
    path = WORK + "/" + item["id"]
    assert ok(c.get(path))["run"]["rounds"] == 3
    adjustment = {"max_replays": 50}
    for decision in ("deny", "cancel"):
        preview = ok(c.post(path + "/preview", json=adjustment))
        handle(
            c,
            item,
            "rebuild",
            confirmation=preview["confirmation"],
            adjustment=adjustment,
        )
        review = items(reviewer, "budget")[0]
        handle(reviewer if decision == "deny" else c, review, decision)
        handle(reviewer, review, "authorize", 404)
        item = ok(c.get(path))
        assert item["status"] == "open"
    assert not items(reviewer, "budget")
    assert read(c, run)["config"]["max_replays"] == 1
    handle(c, item, "dismiss")
    item = ok(c.get(path))
    handle(c, item, "reopen", 422, due="2025-99-11")
    handle(c, item, "reopen", due="2099-02-14")
    assert ok(c.get(path))["due"] == "2099-02-14"


def test_rebuilding_an_approval_retires_only_that_request(team):
    from fdg import delivery
    from tests.test_delivery_experiments import plan

    app, c, ap = team
    prior = plan(c)
    assert prior["eligibility"] == "current"
    item = next(t for t in items(c, "evidence") if t["origin"] == prior["id"])
    path = WORK + "/" + item["id"]
    request = next(
        r for r in ok(c.get(path))["run"]["requests"] if r["sample_id"] == "LC-07"
    )
    adjustment = dict(
        supplements=[
            dict(
                sample_id=request["sample_id"],
                request_id=request["request_id"],
                revision=request["revision"],
                occurred_at="2025-05-10T10:00:00+08:00",
                visible_at="2025-05-10T10:02:00+08:00",
                replied_at="2025-05-10T10:05:00+08:00",
                status="PENDING",
                reference="历史复核02",
                claim=False,
            )
        ]
    )
    preview = ok(c.post(path + "/preview", json=adjustment))
    handle(
        c, item, "rebuild", confirmation=preview["confirmation"], adjustment=adjustment
    )
    (pending,) = items(ap, "evidence")
    result = handle(ap, pending, "authorize")
    old_url = URL + "/" + prior["id"]
    assert ok(ap.get(old_url))["eligibility"] == "superseded"
    assert (
        ap.post(old_url + "/approve", json=dict(version=prior["version"])).status_code
        == 409
    )
    assert ok(c.get(URL))["summary"]["waiting"] == 0
    assert (
        ok(c.get(URL + "/" + result["successor"]))["predecessor"]["run_id"]
        == prior["id"]
    )
    with app.state.connect(write=True) as db:
        delivery.reconcile(db)
    assert not items(c, "approval")
