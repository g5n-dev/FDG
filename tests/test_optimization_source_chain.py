"""The same request may be imported twice. Only its own batch can feed a run."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_automation import URL, action, ok, read, tick
from tests.test_capabilities import ROOT, commit, preview
from tests.test_domain_closure import request


@pytest.fixture
def chain():
    app = fresh_app()
    try:
        with closing(client_for(app)) as c:
            original = commit(c, request("ORIGIN-29"))
            other = commit(c, request("ORIGIN-29", reply="还在核对。"))
            assert original["id"] != other["id"]
            yield app, c, original, other
    finally:
        app.state.tmpdir.cleanup()


def plan(c, one):
    sid = one["first_sample"]
    row = next(x for x in ok(c.get(URL))["samples"] if x["id"] == sid)
    return {"sample_ids": [sid], "sample_bindings": {sid: row["selection_key"]}}


def change(app, one, other, fault):
    with app.state.connect(write=True) as db:
        if fault == "link":
            cur = db.execute(
                "UPDATE cap_links SET sample=? WHERE tenant='jc' AND batch=?",
                (other["first_sample"], one["id"]),
            )
        elif fault == "batch":
            cur = db.execute(
                "UPDATE cap_imports SET target='service' WHERE tenant='jc' AND id=?",
                (one["id"],),
            )
        elif fault == "request":
            cur = db.execute(
                "UPDATE cap_links SET request_id='DIFFERENT' WHERE tenant='jc' AND batch=?",
                (one["id"],),
            )
        elif fault == "environment":
            cur = db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.environment','prod') WHERE tenant='jc' AND id=?",
                (one["first_sample"],),
            )
        elif fault == "rebind":
            cur = db.execute(
                """UPDATE targets SET config=json_set(config,'$.source','new-synthetic-source') WHERE tenant='jc' AND id='booking'"""
            )
        else:
            assert fault == "revoke"
            cur = db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
            )
        assert cur.rowcount == 1


@pytest.mark.parametrize(
    "fault", ["link", "batch", "request", "rebind", "revoke", "environment"]
)
def test_worker_rechecks_import_identity_before_recovering_a_queued_run(chain, fault):
    app, c, one, two = chain
    data = {"operation": "worker-source-29", "plan": plan(c, one), "auto_gate": False}
    queued = ok(c.post(URL + "/automated-runs", json=data))
    assert queued["automation"]["status"] == "queued" and queued["used"] == 0
    change(app, one, two, fault)
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with (
        closing(client_for(restarted)) as recovered,
        ThreadPoolExecutor(max_workers=4) as pool,
    ):
        assert sum(pool.map(tick, [restarted] * 4)) == 1
        done = read(recovered, queued)
        assert done["state"] == "review" and done["automation"]["status"] == "failed", (
            done["state"],
            done["automation"],
        )
        assert done["restricted"] and "snapshot" not in done
        assert (
            "来源" in done["automation"]["message"]
            and "留出" not in done["automation"]["message"]
        )
        assert done["history"][0]["action"] == "auto_failed"
        assert done["history"][0]["detail"]["replays"] == 0
        assert "intent_summary" not in ok(recovered.get(URL))["runs"][0]
        assert (
            ok(recovered.post(URL + "/automated-runs", json=data))["id"] == done["id"]
        )
        assert not tick(restarted)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_automations WHERE checkpoint IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0


@pytest.mark.parametrize("fault", ["link", "request", "batch", "rebind"])
def test_preview_freeze_sandbox_and_date_handoff_recheck_the_original_source(
    chain, fault
):
    app, c, one, two = chain
    cfg = plan(c, one)
    r = ok(c.post(URL, json=cfg))
    date = ok(c.post(URL, json=dict(cfg, objective="dialogue.date")))
    assert date["state"] == "handoff" and not date["automation"]
    change(app, one, two, fault)
    items = ok(c.get(URL))["samples"]
    assert one["first_sample"] not in {row["id"] for row in items}
    assert c.post(URL, json=cfg).status_code == 409
    assert c.post(URL, json={"sample_ids": cfg["sample_ids"]}).status_code == 422
    assert action(c, r, "search").status_code == 409
    assert action(c, r).status_code == 409
    assert (
        c.post(
            URL + "/" + r["id"] + "/replay", json={"allow": ["CONFIRMED"]}
        ).status_code
        == 409
    )
    assert read(c, date)["restricted"] and "objective_checks" not in read(c, date)
    assert ok(action(c, r, "stop"))["state"] == "stopped"
    if fault != "rebind":
        assert two["first_sample"] in {row["id"] for row in items}
        assert ok(c.post(URL, json=plan(c, two)))["id"] != r["id"]


def test_replaced_source_requires_a_fresh_preview_and_separate_batch(chain):
    app, c, one, two = chain
    body = request("ORIGIN-29")
    token = preview(c, body)["preview_digest"]
    change(app, one, two, "rebind")
    stale = c.post(
        ROOT + "/imports/commit",
        json=dict(body, confirmed_mapping=True, preview_digest=token),
    )
    assert stale.status_code == 409
    fresh = commit(c, body)
    assert fresh["id"] != one["id"] and not fresh["duplicate"]
    assert commit(c, body)["id"] == fresh["id"]
    r = ok(c.post(URL, json=plan(c, fresh)))
    assert ok(action(c, r, "search"))["state"] == "candidate"


def test_legacy_import_retry_keeps_batch_but_rechecks_the_preview(chain):
    from fdg.capabilities import ImportBody, _prepare, _target
    from fdg.cap_alignment import digest

    app, c, one, two = chain
    body = request("ORIGIN-29")
    with app.state.connect(write=True) as db:
        args = ImportBody(**body)
        prepared, cases = _prepare(args, {"tenant": "jc", "mode": "full"}, db, True)
        old = digest(
            [
                "jc",
                _target(db, "jc", "booking"),
                prepared["mapping"],
                args.status_map,
                cases,
                "booking@1",
            ]
        )
        assert (
            db.execute(
                """UPDATE cap_imports SET fingerprint=?,mapping=json_remove(mapping,'$.target_digest')
                          WHERE tenant='jc' AND id=?""",
                (old, one["id"]),
            ).rowcount
            == 1
        )
    assert commit(c, body)["id"] == one["id"]
    cfg = plan(c, one)
    queued = ok(
        c.post(
            URL + "/automated-runs", json={"operation": "legacy-source-29", "plan": cfg}
        )
    )
    token = preview(c, body)["preview_digest"]
    change(app, one, two, "rebind")
    assert (
        c.post(
            ROOT + "/imports/commit",
            json=dict(body, confirmed_mapping=True, preview_digest=token),
        ).status_code
        == 409
    )
    assert c.post(URL, json=cfg).status_code == 409
    assert tick(app) and not tick(app)
    failed = read(c, queued)
    assert failed["restricted"] and failed["automation"]["status"] == "failed"


def test_old_snapshot_without_scope_still_needs_its_original_request(chain):
    app, c, one, two = chain
    r = ok(c.post(URL, json=plan(c, one)))
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE opt_runs SET data=json_remove(data,'$.source_scopes',
               '$.snapshot[0].source_target','$.snapshot[0].source_mode',
               '$.snapshot[0].source_binding','$.snapshot[0].source_environment')
               WHERE tenant='jc' AND id=?""",
            (r["id"],),
        )
    assert read(c, r)["snapshot"][0]["id"] == one["first_sample"]
    change(app, one, two, "link")
    assert read(c, r)["restricted"]
    assert "intent_summary" not in ok(c.get(URL))["runs"][0]
