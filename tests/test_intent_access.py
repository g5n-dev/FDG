"""Intent checks are a role-scoped projection of a frozen optimization run."""

import pytest

from fdg.optimization import run_automation_once
from tests.support import client_for, fresh_app


URL = "/api/optimization"


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


@pytest.fixture
def first_round():
    app = fresh_app()
    fde = client_for(app)
    run = ok(fde.post(URL, json={}))
    path = f"{URL}/{run['id']}"
    ok(fde.post(f"{path}/step", json={"version": run["version"]}))
    return app, fde, path


def test_intent_check_scopes_evidence_to_fde(first_round):
    app, fde, path = first_round
    report = ok(fde.get(path))["intent_check"]
    assert report["total"] == report["flagged"] == len(report["items"]) == 2
    evidence = [e for item in report["items"] for e in item["evidence"]]
    assert all(set(e) == {"id", "status", "verdict"} for e in evidence)
    assert {(e["id"], e["status"]) for e in evidence} == {
        ("MC-01", "PENDING"),
        ("MC-02", "REJECTED"),
    }
    for item in report["items"]:
        del item["evidence"]
    for role in ("approver", "auditor"):
        assert ok(client_for(app, role).get(path))["intent_check"] == report
    for role in ("admin", "expert1"):
        assert client_for(app, role).get(path).status_code == 403


def test_intent_check_tenant_isolation_and_io_handoff(first_round):
    app, fde, path = first_round
    io = client_for(app, tenant="hl")
    assert io.get(path).status_code == 404
    run = ok(io.post(URL, json={}))
    assert run["state"] == "handoff"
    assert "intent_check" not in ok(io.get(f"{URL}/{run['id']}"))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    downgraded = ok(fde.get(path))
    assert downgraded["restricted"] and "intent_check" not in downgraded
    assert "snapshot" not in downgraded and "leader" not in downgraded
    assert not downgraded.get("rounds") and "excess_errors" not in str(downgraded)
    assert "intent_summary" not in ok(fde.get(URL))["runs"][0]


def test_intent_check_is_hidden_when_sibling_becomes_holdout(first_round):
    app, fde, path = first_round
    assert ok(fde.get(path))["intent_check"]["items"]
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO samples
               SELECT tenant,'held-sibling',title,turns,score,uncertainty,tags,chat,
                      outputs,trace,json_set(meta,'$.holdout',json('true'),'$.family','MC-01'),
                      revision,created_at
               FROM samples WHERE tenant='jc' AND id='MC-01'"""
        )
    for client in (fde, client_for(app, "approver"), client_for(app, "auditor")):
        restricted = ok(client.get(path))
        assert restricted["restricted"] and "intent_check" not in restricted


def test_intent_check_uses_frozen_evidence(first_round):
    app, fde, path = first_round
    report = ok(fde.get(path))["intent_check"]
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET revision=revision+1,
                   meta=json_set(meta,'$.status','CONFIRMED')
               WHERE tenant='jc' AND id IN ('MC-01','MC-02')"""
        )
    assert ok(fde.get(path))["intent_check"] == report


def test_intent_reads_preserve_queued_work_and_budget():
    app = fresh_app()
    fde = client_for(app)
    run = ok(fde.post(URL, json={}))
    path = f"{URL}/{run['id']}"
    ok(fde.post(f"{path}/automate", json={"version": run["version"]}))
    assert run_automation_once(app.state.connect)

    def persisted():
        with app.state.connect() as db:
            return tuple(
                db.execute(
                    """SELECT r.version,r.data,a.payload,a.checkpoint
                       FROM opt_runs r JOIN opt_automations a
                         ON a.tenant=r.tenant AND a.run_id=r.id
                       WHERE r.tenant='jc' AND r.id=?""",
                    (run["id"],),
                ).fetchone()
            )

    before = persisted()
    assert before[3] is not None and '"intent_check"' not in before[1]
    first = ok(fde.get(path))
    assert first["intent_check"]["total"] == 2
    assert first["version"] == before[0] and first["used"] == 6
    assert ok(fde.get(path)) == first
    assert persisted() == before
    assert run_automation_once(app.state.connect)
    done = ok(fde.get(path))
    assert done["state"] == "candidate" and done["used"] == 9
    assert done["intent_check"]["total"] == 3


def test_catalog_summarizes_only_visible_iterations(first_round):
    app, fde, path = first_round
    run = ok(fde.get(path))
    done = ok(fde.post(path + "/search", json={"version": run["version"]}))
    other = ok(fde.post(URL, json={"sample_ids": ["MC-02"], "strategy": "strict"}))
    ok(fde.post(f"{URL}/{other['id']}/search", json={"version": other["version"]}))

    def catalog():
        return {r["id"]: r for r in ok(fde.get(URL))["runs"]}

    result = catalog()
    expected = {k: v for k, v in done["intent_check"].items() if k != "items"}
    assert result[run["id"]]["intent_summary"] == expected
    assert result[other["id"]]["intent_summary"]["flagged_rounds"] == []
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                      WHERE tenant='jc' AND id='MC-01'""")
    result = catalog()
    assert "intent_summary" not in result[run["id"]]
    assert result[other["id"]]["intent_summary"]["total"] == 1
    io = client_for(app, tenant="hl")
    ok(io.post(URL, json={}))
    assert "intent_summary" not in ok(io.get(URL))["runs"][0]
