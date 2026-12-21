"""The catalog, planner and invoker must agree after upgrading a local snapshot tool."""

import json
from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_capabilities import ROOT, commit, preview, request_body, sample
from tests.test_optimization import ok
from tests.test_plugin_contract_closure import compose, invoke, metadata
from tests.test_workflow_binding_closure import PLANS, body


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def portfolio(c):
    return next(x for x in ok(c.get("/api/dashboard"))["portfolio"] if x["id"] == "jc")[
        "tools"
    ]


@pytest.mark.parametrize(
    "fault", ["missing", "null", "source", "turn_source", "malformed", "bad_dependency"]
)
def test_unverified_composite_is_excluded_from_replay_planning_and_totals_after_restart(
    workspace, fault
):
    app, c = workspace
    ident = ok(compose(c, "receipts"))["id"]
    flow = body(c, ident)
    assert portfolio(c) == 4
    with app.state.connect(write=True) as db:
        if fault in ("source", "turn_source"):
            db.execute(
                """UPDATE targets SET config=json_set(config,'$.source','synthetic-rebound')
                WHERE tenant='jc' AND id=?""",
                ("booking" if fault == "source" else "service",),
            )
        else:
            manifest = json.loads(
                db.execute(
                    "SELECT manifest FROM cap_registry WHERE tenant='jc' AND id=?",
                    (ident,),
                ).fetchone()[0]
            )
            if fault == "missing":
                manifest.pop("bindings")
            elif fault == "null":
                manifest["bindings"] = None
            elif fault == "bad_dependency":
                manifest["dependencies"] = [{}]
            elif fault == "malformed":
                manifest = []
            db.execute(
                "UPDATE cap_registry SET manifest=? WHERE tenant='jc' AND id=?",
                (json.dumps(manifest), ident),
            )
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as resumed:
        row = metadata(resumed, ident)
        assert (
            not row["ready"] and not row["can_enable"] and "重新提取" in row["reason"]
        )
        assert portfolio(resumed) == 3
        assert not ok(resumed.get(PLANS + "/catalog"))["evidence_tools"]
        assert resumed.post(PLANS + "/validate", json=flow).status_code == 409
        assert invoke(resumed, ident, "MC-01").status_code == 409
        ok(resumed.post(ROOT + "/plugins/" + ident + "/status", json={"active": False}))
        assert (
            resumed.post(
                ROOT + "/plugins/" + ident + "/status", json={"active": True}
            ).status_code
            == 409
        )
        replacement = ok(
            resumed.post(
                ROOT + "/tools",
                json={
                    "name": "历史核验",
                    "revision": "1.0.1",
                    "dependencies": ["turns", "receipts", "alignment"],
                },
            )
        )["id"]
        assert replacement != ident and portfolio(resumed) == 4
        assert [
            t["id"] for t in ok(resumed.get(PLANS + "/catalog"))["evidence_tools"]
        ] == [replacement]
        assert ok(invoke(resumed, replacement, "MC-01"))["recording"] == "missing"


def test_disabled_dependency_does_not_inflate_dashboard_or_require_reextraction(
    workspace,
):
    app, c = workspace
    ident = ok(compose(c, "receipts"))["id"]
    ok(c.post(ROOT + "/plugins/receipts/status", json={"active": False}))
    assert not metadata(c, ident)["ready"]
    assert portfolio(c) == 2
    ok(c.post(ROOT + "/plugins/receipts/status", json={"active": True}))
    assert metadata(c, ident)["ready"] and portfolio(c) == 4


@pytest.mark.parametrize("fault", ["missing_link", "wrong_sample", "wrong_target"])
def test_duplicate_import_rechecks_every_request_before_returning_batch_receipt(
    workspace, fault
):
    app, c = workspace
    records = request_body(sample("R1", events=[]), sample("R2"))
    old = commit(c, records)
    original = preview(c, records)
    with app.state.connect(write=True) as db:
        if fault == "missing_link":
            db.execute(
                "DELETE FROM cap_links WHERE tenant='jc' AND batch=? AND request_id='R2'",
                (old["id"],),
            )
        elif fault == "wrong_sample":
            db.execute(
                "UPDATE cap_links SET sample=? WHERE tenant='jc' AND batch=? AND request_id='R2'",
                (old["first_sample"], old["id"]),
            )
        else:
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.target_id','service') WHERE tenant='jc' AND meta ->> '$.request_id'='R2'"""
            )
    response = c.post(
        ROOT + "/imports/commit",
        json=dict(
            records, preview_digest=original["preview_digest"], confirmed_mapping=True
        ),
    )
    assert response.status_code == 409 and "关联" in response.text
    with app.state.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM cap_imports WHERE tenant='jc'").fetchone()[
                0
            ]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='snapshot.import'"
            ).fetchone()[0]
            == 1
        )


def test_reextraction_rechecks_the_source_selected_before_a_same_id_rebinding(
    workspace,
):
    app, c = workspace
    tools = {t["id"]: t for t in ok(c.get(ROOT + "/catalog"))["plugins"]}
    ids = ["turns", "receipts", "alignment"]
    assert all(tools[k].get("binding_digest") for k in ids)
    request = {
        "name": "核对当前版本",
        "dependencies": ids,
        "expected_bindings": [tools[k]["binding_digest"] for k in ids],
    }
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET config=json_set(config,'$.source','rebound-after-selection') WHERE tenant='jc' AND id='booking'"
        )
    assert c.post(ROOT + "/tools", json=request).status_code == 409
    assert portfolio(c) == 3
    tools = {t["id"]: t for t in ok(c.get(ROOT + "/catalog"))["plugins"]}
    request["expected_bindings"] = [tools[k]["binding_digest"] for k in ids]
    assert ok(c.post(ROOT + "/tools", json=request))["id"]
    assert portfolio(c) == 4


@pytest.mark.parametrize(
    ("target", "kind", "tool"),
    [("service", "business", "turns"), ("booking", "service", "receipts")],
)
def test_rebound_target_kind_cannot_be_mistaken_for_the_original_adapter(
    workspace, target, kind, tool
):
    app, c = workspace
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET kind=? WHERE tenant='jc' AND id=?", (kind, target)
        )
    assert not metadata(c, tool)["ready"]
    assert invoke(c, tool, "MC-01").status_code == 409
    assert compose(c, "receipts").status_code == 409
    assert portfolio(c) == 2
