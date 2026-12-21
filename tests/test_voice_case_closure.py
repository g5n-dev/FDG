"""Call-level issues may inform triage but never stand in for order or cycle evidence."""

from tests import test_voice_work
from tests.support import client_for
from tests.test_voice_cycles import call, cycles, ok, proposal
from tests.test_voice_work import INTENT, publish, work

setup = test_voice_work.setup


def issue(client, sample):
    return ok(
        client.post(
            "/api/cases",
            json={
                "sample_id": sample,
                "title": "相同标题",
                "reason": "仅供问题单核对的原文",
            },
        )
    )["id"]


def counts(client):
    return {x["state"]: x["n"] for x in ok(client.get("/api/insights"))["states"]}


def test_cases_follow_exact_call_without_changing_cycle_work_or_evidence(setup):
    app, client, contract, base = setup
    publish(client, base)
    one = call(client, contract, "source", False)
    url = cycles(contract)
    started = ok(client.post(url, json=proposal()))
    two = call(client, contract, "unrelated", False)
    snapshot = ok(client.get(url))["items"][0]
    assert snapshot["id"] == started["id"] and snapshot["observation"]["total"] == 1
    before = work(client, base)
    assert before["total"] == 2
    initial = counts(client)
    sid = one["sample_id"]
    first, sibling = issue(client, sid), issue(client, sid)
    other = issue(client, two["sample_id"])
    ok(
        client.post(
            "/api/cases/" + first,
            json={"version": 1, "state": "diagnosis", "note": "核对范围"},
        )
    )
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO cases SELECT 'hl', 'BC_foreign', sample_id, title,
               reason, state, owner, version, created_at, updated_at
               FROM cases WHERE tenant='jc' AND id=?""",
            (first,),
        )
    assert counts(client) == {
        **initial,
        "new": initial.get("new", 0) + 2,
        "diagnosis": initial.get("diagnosis", 0) + 1,
    }
    with (
        client_for(app, "expert1") as expert,
        client_for(app, "fde", "hl") as other_tenant,
    ):
        for peer, status in ((expert, 403), (other_tenant, 404)):
            response = peer.get(base + "/work", params={"intent": INTENT})
            assert response.status_code == status and first not in response.text
    linked = work(client, base, offset=1, limit=1)
    assert linked["total"] == 2 and len(linked["items"]) == 1
    item = linked["items"][0]
    assert item["id"] == one["id"] and item.get("sample_id") == sid
    assert sorted(item["cases"], key=lambda x: x["version"]) == [
        {"id": sibling, "state": "new", "version": 1},
        {"id": first, "state": "diagnosis", "version": 2},
    ]
    assert item["result"] == before["items"][1]["result"]
    assert item["result"]["status"] == "waiting" and not item["facts"]
    assert "仅供问题单核对的原文" not in str(linked)
    assert work(client, base, limit=1)["items"][0]["cases"] == [
        {"id": other, "state": "new", "version": 1}
    ]
    assert ok(client.get(url))["items"] == [snapshot]
    with app.state.connect(write=True) as db:
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 0
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (sid,),
        )
    hidden = work(client, base)
    assert hidden["total"] == 1 and hidden["items"][0]["id"] == two["id"]
    assert first not in str(hidden) and sibling not in str(hidden)
    assert counts(client) == {**initial, "new": initial.get("new", 0) + 1}
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_remove(meta,'$.holdout') WHERE tenant='jc' AND id=?",
            (sid,),
        )
    assert work(client, base, offset=1, limit=1) == linked
