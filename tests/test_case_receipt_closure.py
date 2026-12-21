"""An interrupted progress write is distinct from a fresh close or a peer's update."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fdg.main import create_app
from tests.support import client_for
from tests.test_case_verification_closure import desk, open_case, read
from tests.test_dashboard_review_closure import add_manager
from tests.test_measurement import BASE, RUN, SAMPLE, ok
from tests.test_review_partition import hold_out_family
from tests.test_service_closure import go

__all__ = ["desk"]


def prepare(c):
    cid = open_case(c)
    eid = ok(c.post(RUN, json={**BASE, "issue": {"id": cid, "version": 3}}))["id"]
    return "/api/cases/" + cid, dict(
        version=3,
        state="closed",
        note="合成核查已复验",
        evaluation_id=eid,
        operation_id="close-once-15",
    )


def test_case_close_ack_is_bound_to_the_exact_write_and_survives_restart(desk):
    app, c, _ = desk
    path, body = prepare(c)
    cid = path.split("/")[-1]
    lookup = path + "/receipt"
    assert ok(c.post(lookup, json=body)) == dict(
        recorded=False, current_version=3, current_state="verification"
    )
    assert read(c, cid)["version"] == 3
    with client_for(app) as peer, ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda m: ok(m.post(path, json=body)), [c, peer]))
    assert results == [dict(version=4, operation_id=body["operation_id"])] * 2
    for diff in [
        dict(note="内容不同"),
        dict(version=4),
        dict(state="diagnosis"),
        dict(evaluation_id=None),
    ]:
        for endpoint in [lookup, path]:
            assert c.post(endpoint, json={**body, **diff}).status_code == 409
    for endpoint in [lookup, path]:
        assert (
            c.post(
                endpoint, json={k: v for k, v in body.items() if k != "evaluation_id"}
            ).status_code
            == 409
        )
    assert ok(go(c, cid, 4, "diagnosis"))["version"] == 5
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as fresh:
        assert ok(fresh.post(path, json=body)) == results[0]
        ack = ok(fresh.post(lookup, json=body))
        assert ack == dict(
            recorded=True, current_version=5, current_state="diagnosis", **results[0]
        )
        assert read(fresh, cid)["state"] == "diagnosis"
        with restarted.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='case.closed' AND resource=?",
                    (cid,),
                ).fetchone()[0]
                == 1
            )
            assert (
                db.execute(
                    "SELECT count(*) FROM case_updates WHERE state='closed' AND case_id=?",
                    (cid,),
                ).fetchone()[0]
                == 1
            )


def test_same_note_by_a_peer_cannot_acknowledge_my_lost_request(desk):
    app, c, _ = desk
    path, body = prepare(c)
    with app.state.connect(write=True) as db:
        add_manager(db)
    with client_for(app, "second-fde") as peer, client_for(app, tenant="hl") as other:
        ok(peer.post(path, json=body))
        assert ok(c.post(path + "/receipt", json=body)) == dict(
            recorded=False, current_version=4, current_state="closed"
        )
        assert c.post(path, json=body).status_code == 409
        assert other.post(path + "/receipt", json=body).status_code == 404
        with client_for(app, "expert1") as expert:
            assert expert.post(path + "/receipt", json=body).status_code == 403
        hold_out_family(app, "MC-01")
        assert peer.post(path + "/receipt", json=body).status_code == 404
        assert peer.post(path, json=body).status_code == 404


def test_closure_proof_is_pinned_beyond_history_limit_and_respects_current_scope(desk):
    app, c, _ = desk
    path, body = prepare(c)
    cid = path.split("/")[-1]
    ok(c.post(path, json={k: v for k, v in body.items() if k != "operation_id"}))
    for _ in range(26):
        ok(c.post(RUN, json=BASE))
    assert body["evaluation_id"] not in [
        row["id"] for row in ok(c.get(SAMPLE))["history"]
    ]
    endpoint = path + "/history/4/evaluation"
    saved = ok(c.get(endpoint))
    assert saved["id"] == body["evaluation_id"] and saved["report"]["passed"] == 3
    assert (
        saved["revision"] == saved["gold_version"] == 1
        and saved["sample_id"] == "MC-01"
    )
    assert c.get(path + "/history/3/evaluation").status_code == 404
    ok(go(c, cid, 4, "diagnosis"))
    assert ok(c.get(endpoint)) == saved
    with client_for(app, tenant="hl") as other:
        assert other.get(endpoint).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    assert c.get(endpoint).status_code == 404
    assert body["evaluation_id"] not in str(read(c, cid))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'")
    assert ok(c.get(endpoint)) == saved
    hold_out_family(app, "MC-01")
    assert c.get(endpoint).status_code == 404


def test_history_cannot_substitute_a_report_from_a_different_sample(desk):
    app, c, _ = desk
    path, body = prepare(c)
    cid = path.split("/")[-1]
    ok(c.post(path, json={k: v for k, v in body.items() if k != "operation_id"}))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE evaluations SET sample_id='MC-02' WHERE tenant='jc' AND id=?",
            (body["evaluation_id"],),
        )
    assert "evaluation_id" not in read(c, cid)["history"][0]
    assert c.get(path + "/history/4/evaluation").status_code == 404
