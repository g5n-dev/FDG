"""A former grant is not the current assignee. Reading a queue never routes a case."""

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager
from tests.test_service_closure import form, go, issue, ok, passing


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with (
            client_for(app) as first,
            client_for(app, "second-fde") as peer,
            client_for(app, "admin") as admin,
            TestClient(app) as visitor,
        ):
            yield app, first, peer, admin, visitor
    finally:
        app.state.tmpdir.cleanup()


def queue(client, **params):
    return ok(client.get("/api/cases", params={"handoff": True, **params}))


def change(admin, grant=False):
    roles = ["fde", "fde_summary"]
    ok(
        admin.post(
            "/api/members/fde/fde-scope",
            json={"previous": roles[int(grant)], "role": roles[int(not grant)]},
        )
    )


@pytest.mark.parametrize("departure", ["summary", "removed", "inactive"])
def test_existing_cases_need_handoff_only_after_losing_the_original_grant(
    desk, departure
):
    app, first, peer, admin, visitor = desk
    closed = passing((app, first, visitor))
    ok(go(first, closed, 3, "closed"))
    url = issue(first)
    fid = ok(visitor.post(url, json=form(separate=True)))["receipt"]
    [customer] = ok(first.get("/api/cases", params={"q": fid}))
    cid = customer["id"]
    ok(go(first, cid, 1, "diagnosis"))
    staff = ok(
        first.post(
            "/api/cases",
            json={"sample_id": "MC-02", "title": "独立核实", "reason": "需要交接"},
        )
    )["id"]
    ok(visitor.post(issue(peer, "MC-03"), json=form()))
    assert len(ok(peer.get("/api/cases"))) == 4
    assert queue(peer) == []
    if departure == "summary":
        change(admin)
    elif departure == "removed":
        ok(admin.delete("/api/members/fde"))
    else:
        with app.state.connect(write=True) as db:
            db.execute("UPDATE users SET active=0 WHERE id='fde'")
    waiting = queue(peer)
    assert {row["id"] for row in waiting} == {cid, staff}
    assert queue(peer, state="closed") == []
    assert queue(peer, state="diagnosis", q=fid) == queue(peer, id=cid)
    assert queue(peer, offset=1, limit=1) == waiting[1:]
    assert all(r["needs_handoff"] and r["owner"] == "fde" for r in waiting)
    assert ok(visitor.get(url))["progress"] == "核实中"
    if departure != "inactive":
        with client_for(app, tenant="hl") as other:
            ok(visitor.post(issue(other), json=form()))
            assert queue(other) == []
        if departure == "summary":
            with client_for(app) as downgraded:
                assert downgraded.get("/api/cases?handoff=true").status_code == 403
            change(admin, grant=True)
        else:
            ok(
                admin.post(
                    "/api/members",
                    json={"username": "fde", "existing": True, "role": "fde"},
                )
            )
        assert queue(peer) == waiting, "重新授权不能悄悄接回旧单"
    with app.state.connect() as db:
        assert tuple(
            db.execute(
                "SELECT owner,version,state FROM cases WHERE tenant='jc' AND id=?",
                (cid,),
            ).fetchone()
        ) == ("fde", 2, "diagnosis")
    ok(go(peer, cid, 2, "evidence"))
    assert go(peer, cid, 2, "verification").status_code == 409
    assert [r["id"] for r in queue(peer)] == [staff]
    [taken] = ok(peer.get("/api/cases", params={"q": fid}))
    assert (taken["owner"], taken["version"], taken["needs_handoff"]) == (
        "second-fde",
        3,
        False,
    )
    assert ok(visitor.get(url))["progress"] == "待补充证据"
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-02'"
        )
    assert queue(peer) == []


def test_old_service_link_and_previous_owner_do_not_inherit_a_new_grant(desk):
    _, first, peer, admin, visitor = desk
    ok(visitor.post(issue(first), json=form()))
    [original] = ok(peer.get("/api/cases"))
    url = issue(first)
    change(admin)
    change(admin, grant=True)
    receipt = ok(visitor.post(url, json=form()))
    [updated] = ok(peer.get("/api/cases"))
    assert updated["id"] == original["id"] and updated["version"] == 2
    assert updated["owner"] == "服务跟进队列"
    assert queue(peer, q=receipt["receipt"]) == [updated]
    ok(visitor.post(issue(peer), json=form()))
    [assigned] = ok(peer.get("/api/cases"))
    assert assigned["owner"] == "second-fde" and assigned["version"] == 3
    assert queue(peer) == []
