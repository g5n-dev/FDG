"""Revoking evidence access also revokes per-request experiment observations."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_optimization import URL, act, ok, start


@pytest.fixture
def observations():
    app = fresh_app()
    try:
        fde = client_for(app)
        run = start(fde, sample_ids=["MC-01", "MC-02", "MC-03"])
        # A synthetic historical row exercises the read boundary without ever
        # approving a change, allocating traffic or invoking a target.
        with app.state.connect(write=True) as db:
            db.execute(
                """INSERT INTO opt_exposures
                   (tenant,run_id,request_id,subject_hash,arm,status,verdict,policy_digest,at)
                   VALUES('jc',?,'SYNTHETIC-EXPOSURE','private-subject','treatment',
                          'CONFIRMED','valid','synthetic-policy','2026-01-01')""",
                (run["id"],),
            )
        yield app, fde, run
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("change", ["io", "holdout", "held_sibling"])
def test_observations_follow_current_access_and_keep_stop_available(
    observations, change
):
    app, fde, run = observations
    path = URL + "/" + run["id"]
    endpoint = path + "/observations"
    staff = [fde, client_for(app, "approver"), client_for(app, "auditor")]
    for client in staff:
        (item,) = ok(client.get(endpoint))["items"]
        assert item["request_id"] == "SYNTHETIC-EXPOSURE"
        assert item["status"] == "CONFIRMED" and "private-subject" not in str(item)
        assert ok(client.get(endpoint, params={"arm": "control"}))["items"] == []
    assert client_for(app, "expert1").get(endpoint).status_code == 403
    assert client_for(app, tenant="hl").get(endpoint).status_code == 404

    with app.state.connect(write=True) as db:
        if change == "io":
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
        elif change == "holdout":
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                   WHERE tenant='jc' AND id='MC-02'"""
            )
        else:
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.holdout',1,'$.family','MC-02')
                   WHERE tenant='jc' AND id='LC-07'"""
            )
    for client in staff:
        assert ok(client.get(path))["restricted"]
        reply = client.get(endpoint)
        assert reply.status_code in (403, 404, 409)
        assert "SYNTHETIC-EXPOSURE" not in reply.text and "CONFIRMED" not in reply.text
    stopped = act(fde, run, "stop")
    assert stopped["state"] == "stopped" and stopped["restricted"]
    assert fde.get(endpoint).status_code in (403, 404, 409)
