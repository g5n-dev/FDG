"""Keep the selected inputs, queue and issue tied to one deliberate freeze."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_automation import drain, tick
from tests.test_capabilities import PENDING, commit, request_body, sample
from tests.test_optimization import URL, ok


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def plan(c, ids=None):
    selected = [s for s in ok(c.get(URL))["samples"] if not ids or s["id"] in ids]
    assert selected
    return {
        "sample_ids": [s["id"] for s in selected],
        "sample_bindings": {s["id"]: s["selection_key"] for s in selected},
    }


def alter(
    app, sql="UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
):
    with app.state.connect(write=True) as db:
        assert db.execute(sql).rowcount == 1


@pytest.mark.parametrize(
    "sql",
    [
        "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'",
        "UPDATE samples SET meta=json_set(meta,'$.status','CONFIRMED') WHERE tenant='jc' AND id='MC-01'",
        "UPDATE samples SET meta=json_set(meta,'$.environment','test-v2') WHERE tenant='jc' AND id='MC-01'",
        "UPDATE gold SET expectation='{}' WHERE tenant='jc' AND sample_id='MC-01' AND revision=1",
        "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'",
    ],
)
def test_stale_selection_never_creates_run_or_automation(workspace, sql):
    app, c = workspace
    p = plan(c, ["MC-01"])
    alter(app, sql)
    for path, body in (
        (URL, p),
        (URL + "/automated-runs", {"operation": "stale-001", "plan": p}),
    ):
        r = c.post(path, json=body)
        assert r.status_code == 409 and "冻结依据已变化" in r.text
    with app.state.connect() as db:
        for table in ("opt_runs", "opt_run_requests", "opt_automations", "opt_history"):
            assert db.execute("SELECT COUNT(*) FROM " + table).fetchone()[0] == 0


@pytest.mark.parametrize("when", ["before", "between", "manual", "enqueue"])
def test_evidence_changed_after_freeze_cannot_complete_or_dispatch_stale_search(
    workspace, when
):
    app, c = workspace
    if when in ("manual", "enqueue"):
        run = ok(c.post(URL, json={}))
    else:
        run = ok(
            c.post(
                URL + "/automated-runs",
                json={"operation": "queue-001", "plan": {}, "auto_gate": False},
            )
        )
        if when == "between":
            assert tick(app)
    alter(app)
    path = URL + "/" + run["id"]
    if when in ("manual", "enqueue"):
        action = "search" if when == "manual" else "automate"
        r = c.post(path + "/" + action, json={"version": run["version"]})
        assert r.status_code == 409
        assert ok(c.get(path))["automation"] is None
    else:
        drain(app)
        after = ok(c.get(path))
        assert after["automation"]["status"] == "failed"
        assert after["state"] == "review" and len(after["rounds"]) == int(
            when == "between"
        )
        assert "winner" not in after and "gate" not in after
    replay = ok(c.post(path + "/replay", json={"allow": ["CONFIRMED"]}))
    assert replay["snapshot_digest"] == run["snapshot_digest"]


def test_manual_freeze_retry_recovers_only_the_original_operation_after_restart(
    workspace,
):
    app, c = workspace
    p = dict(plan(c), operation="freeze-1801")
    receipt = URL + "/creation-receipt"
    assert ok(c.post(receipt, json=p)) == {"operation": p["operation"], "run_id": None}

    def create(_):
        with client_for(app) as other:
            return ok(other.post(URL, json=p))

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(create, range(2))
    assert one["id"] == two["id"] and "sample_bindings" not in one["config"]
    alter(app)
    restored = create_app(app.state.tmpdir.name + "/test.sqlite3", testing=True)
    with client_for(restored) as again:
        assert ok(again.post(receipt, json=p)) == {
            "operation": p["operation"],
            "run_id": one["id"],
        }
        assert ok(again.post(URL, json=p))["id"] == one["id"]
        for route in (receipt, URL):
            assert again.post(route, json=dict(p, name="另一项任务")).status_code == 409
        assert (
            again.post(
                URL + "/automated-runs", json={"operation": p["operation"], "plan": {}}
            ).status_code
            == 409
        )
    with client_for(app, tenant="hl") as other:
        assert ok(other.post(receipt, json=p))["run_id"] is None
    with client_for(app, "auditor") as auditor:
        assert auditor.post(receipt, json=p).status_code == 403
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM opt_history").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0


def test_reimport_and_unselected_drift_do_not_duplicate_or_retarget_a_freeze(workspace):
    app, c = workspace
    b = request_body(sample("R18-ORDER", events=[PENDING], environment="test"))
    base = commit(c, b)
    p = plan(c, [base["first_sample"]])
    duplicate = commit(c, b)
    assert duplicate["duplicate"] and duplicate["id"] == base["id"]
    alter(app)
    run = ok(c.post(URL, json=p))
    assert len(run["snapshot"]) == 1 and run["snapshot"][0]["request_id"] == "R18-ORDER"
    assert run["snapshot"][0]["source"] == base["id"]
    assert run["baseline"]["known"] == 1
    mismatch = c.post(URL, json=dict(p, sample_ids=["MC-01"]))
    assert mismatch.status_code == 409
    assert len(ok(c.get(URL))["runs"]) == 1
