"""Recover a mixed sheet without moving old answers or retiring another question."""

import importlib
import json
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest

from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager, work
from tests.test_reviews import ROOT, invitation, ok, plan, publish, sheet

mock = importlib.import_module("manual.intent-audit.probe_feishu_depth")


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def change(app, sid):
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id=?",
                (sid,),
            ).rowcount
            == 1
        )


def current(c, cid):
    return next(x for x in mock.current(c) if x["id"] == cid)


def complete(app, packet):
    with client_for(app, packet["expert"]) as user:
        url = invitation(packet)
        doc = ok(user.post(url + "/claim"))
        assert all(q["draft"] == {} for q in doc["questions"])
        return ok(user.post(url + "/submit", json=sheet(doc)))["receipt"]


def prepare(app, c, changed, kind="label"):
    original = publish(c, samples=["MC-01", "MC-02"], kind=kind)
    cid = original["id"]
    pair, single = sorted(original["packets"], key=lambda x: -x["count"])
    assert [pair["count"], single["count"]] == [2, 1]
    receipt = complete(app, single)
    with client_for(app, pair["expert"]) as e:
        u = invitation(pair)
        doc = ok(e.post(u + "/claim"))
        draft = sheet(doc)
        ok(e.put(u + "/draft", json=draft))
        change(app, changed)
        assert e.post(u + "/submit", json=dict(draft, revision=1)).status_code == 409
    assert mock.prepare(c, mock.CHANNEL, mock.MEMBERS) == ([], "ready")
    items = {i["sample"]: i["id"] for i in original["items"]}
    active = items["MC-01" if changed == "MC-02" else "MC-02"]
    action = ROOT + "/campaigns/" + cid + "/actions"
    assert work(c)["shortfall"] == 2 and work(c)["submitted"] == 1
    ok(c.post(action, json={"action": "revoke", "packet": pair["id"]}))
    return cid, pair, single, receipt, action, items[changed], active


def replacement(old, sid, kind="label"):
    return plan(
        samples=[sid], kind=kind, experts=["expert3", "expert4"], reissue_item=old
    )


def move(pair, active):
    return dict(
        action="reassign",
        packet=pair["id"],
        expert="expert3",
        expected={pair["id"]: "revoked"},
        retained_items=[active],
    )


@pytest.mark.parametrize(
    "changed,kind", [("MC-01", "label"), ("MC-02", "label"), ("MC-01", "rating")]
)
def test_recover_mixed_sheet_and_reissue_only_changed_question(desk, changed, kind):
    app, c = desk
    cid, pair, single, receipt, action, old, active = prepare(app, c, changed, kind)
    original = current(c, cid)
    revoked = next(p for p in original["packets"] if p["id"] == pair["id"])
    assert revoked.get("recoverable_items") == [active], (
        "同卷中仍有效的题无接手入口，正常改派和重新发起均被拒绝"
    )
    assert next(i for i in original["items"] if i["id"] == old)["can_reissue"]
    assert (
        c.post(
            action, json=dict(action="reassign", packet=pair["id"], expert="expert3")
        ).status_code
        == 409
    )
    assert c.post(action, json=move(pair, old)).status_code == 409
    assert c.post(
        action, json={**move(pair, active), "expert": single["expert"]}
    ).status_code == (409 if changed == "MC-02" else 200)
    if changed == "MC-02":
        ok(c.post(action, json=move(pair, active)))
    assert c.post(action, json=move(pair, active)).status_code == 409
    assert (work(c)["shortfall"], work(c)["pending"]) == (1, 1)
    only = next(p for p in current(c, cid)["packets"] if p.get("token"))
    assert only["count"] == 1
    assert len(mock.prepare(c, mock.CHANNEL, mock.MEMBERS)[0]) == 1
    assert complete(app, only) != receipt
    assert work(c)["shortfall"] == 1 and work(c)["submitted"] == 2
    new = publish(c, **replacement(old, changed, kind))
    original = current(c, cid)
    assert (
        original["received"] == original["effective"] == 2 and original["required"] == 3
    )
    assert not original["revoked_at"] and original["shortfall"] == 0
    assert (
        next(i for i in original["items"] if i["id"] == old)["reissued_to"] == new["id"]
    )
    assert next(i for i in original["items"] if i["id"] == active)["state"] == "ready"
    assert work(c)["shortfall"] == 0 and work(c)["focus"] == new["id"]
    assert work(c)["pending"] == new["required"] and new["received"] == 0
    assert new["items"][0]["revision"] == 2 and len(new["items"]) == 1
    for packet in new["packets"]:
        complete(app, packet)
    with client_for(app, single["expert"]) as original_user:
        assert ok(original_user.get(invitation(single)))["receipt"] == receipt
    assert work(c)["submitted"] == 2 + new["required"] and work(c)["focus"] is None
    with client_for(app, "owner") as owner:
        assert {i["id"] for i in ok(owner.get(ROOT + "/tasks"))["items"]} == {
            active,
            new["items"][0]["id"],
        }
    assert mock.prepare(c, mock.CHANNEL, mock.MEMBERS) == ([], "ready")
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reissue_item' AND resource=?",
                (old,),
            ).fetchone()[0]
            == 1
        )


def test_partial_reissue_is_scoped_versioned_and_atomic(desk):
    app, c = desk
    cid, pair, _, _, action, old, active = prepare(app, c, "MC-01")
    url = ROOT + "/preview"
    body = replacement(old, "MC-01")
    preview = ok(c.post(url, json=body))
    assert c.post(url, json=dict(body, reissue_item=active)).status_code == 409
    assert c.post(url, json=dict(body, kind="rating")).status_code == 409
    with (
        client_for(app, "second-fde") as other,
        client_for(app, tenant="hl") as foreign,
    ):
        for user in (other, foreign):
            assert user.post(url, json=body).status_code == 404
            assert user.post(action, json=move(pair, active)).status_code == 404
    change(app, "MC-01")
    req = dict(body, digest=preview["digest"], operation=str(uuid4()))
    assert c.post(ROOT + "/campaigns", json=req).status_code == 409
    assert work(c)["shortfall"] == 2
    req["digest"] = ok(c.post(url, json=body))["digest"]
    with client_for(app) as peer, ThreadPoolExecutor(2) as pool:
        ids = list(
            pool.map(
                lambda x: ok(x.post(ROOT + "/campaigns", json=req))["id"], [c, peer]
            )
        )
    assert ids[0] == ids[1] and len(mock.current(c)) == 2
    assert (
        c.post(ROOT + "/campaigns", json=dict(req, operation=str(uuid4()))).status_code
        == 409
    )
    assert work(c)["shortfall"] == 1
    change(app, "MC-02")
    assert c.post(action, json=move(pair, active)).status_code == 409
    assert not any(p.get("token") for p in current(c, cid)["packets"])


def test_partial_reissue_does_not_cancel_live_invites_or_cross_a_closed_campaign(desk):
    app, c = desk
    first = publish(c)
    cid = first["id"]
    old = first["items"][0]["id"]
    packet, other = first["packets"]
    receipt = complete(app, packet)
    action = ROOT + "/campaigns/" + cid + "/actions"
    body = replacement(old, "MC-01")
    change(app, "MC-01")
    assert c.post(ROOT + "/preview", json=body).status_code == 409
    assert "can_reissue" not in current(c, cid)["items"][0]
    ok(c.post(action, json=dict(action="revoke", packet=other["id"])))
    assert current(c, cid)["items"][0]["can_reissue"]
    seen = ok(c.post(ROOT + "/preview", json=body))
    assert (
        c.post(ROOT + "/preview", json=dict(body, evidence_for=old)).status_code == 409
    )
    ok(c.post(action, json=dict(action="revoke")))
    req = dict(body, digest=seen["digest"], operation=str(uuid4()))
    assert c.post(ROOT + "/campaigns", json=req).status_code == 409
    assert len(mock.current(c)) == 1 and work(c)["focus"] is None
    with client_for(app, packet["expert"]) as expert:
        assert ok(expert.get(invitation(packet)))["receipt"] == receipt


def test_remainder_cannot_change_between_confirmation_and_write_or_reappear_twice(desk):
    app, c = desk
    cid, pair, _, _, action, old, active = prepare(app, c, "MC-02")
    request = move(pair, active)
    assert c.post(action, json={**request, "expected": None}).status_code == 409
    assert (
        c.post(action, json={**request, "retained_items": [active, active]}).status_code
        == 409
    )
    assert (
        c.post(action, json={**request, "retained_items": [active, old]}).status_code
        == 409
    )
    with client_for(app) as peer, ThreadPoolExecutor(2) as pool:
        attempts = list(
            pool.map(
                lambda x: (
                    x[0].post(action, json=dict(request, expert=x[1])).status_code
                ),
                [(c, "expert3"), (peer, "expert4")],
            )
        )
    assert sorted(attempts) == [200, 409]
    assert len([p for p in current(c, cid)["packets"] if p.get("token")]) == 1
    assert work(c)["pending"] == work(c)["shortfall"] == 1
    with app.state.connect() as db:
        (row,) = db.execute(
            "SELECT detail FROM events WHERE tenant='jc' AND action='reviews.reassign'"
        ).fetchall()
        assert json.loads(row["detail"])["retained_items"] == [active]
