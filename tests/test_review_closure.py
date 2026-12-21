"""Invitation replacement and evidence agreement use the same review target."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_cross_flow import assessment
from tests.test_reviews import (
    ROOT,
    first_task,
    invitation,
    ok,
    publish,
    sheet,
    submit_all,
)


@pytest.fixture
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


def change(fde, campaign, packet, expert=None):
    action = {"action": "revoke", "packet": packet["id"]}
    if expert:
        action.update(action="reassign", expert=expert)
    return fde.post(f"{ROOT}/campaigns/{campaign['id']}/actions", json=action)


@pytest.mark.parametrize("finished", [False, True])
def test_superseded_packet_cannot_recreate_same_review(app, finished):
    fde = client_for(app)
    old = publish(fde)
    for packet in old["packets"]:
        ok(change(fde, old, packet))
    new = publish(fde, experts=["expert3", "expert4"])
    if finished:
        submit_all(app, new)
        owner = client_for(app, "owner")
        url = f"{ROOT}/items/{first_task(owner)['id']}/decision"
        ok(owner.post(url, json={"action": "freeze"}))
    for packet, replacement in zip(old["packets"], ["expert5", "expert6"]):
        assert change(fde, old, packet, replacement).status_code == 409
        assert not ok(client_for(app, replacement).get(ROOT + "/tasks"))["items"]
    rows = ok(fde.get(ROOT + "/campaigns"))["items"]
    assert {r["id"]: r["effective_packets"] for r in rows} == {
        old["id"]: 0,
        new["id"]: 2,
    }


def test_reassign_unsuperseded_packet_including_when_rating_exists(app):
    fde = client_for(app)
    campaign = publish(fde)
    packet = campaign["packets"][0]
    ok(change(fde, campaign, packet))
    publish(fde, kind="rating", experts=["expert3", "expert4"])
    assert ok(change(fde, campaign, packet, "expert5")) == {"count": 1}
    assert client_for(app, packet["expert"]).get(invitation(packet)).status_code == 404
    assert first_task(client_for(app, "expert5"))["kind"] == "label"


def test_multisample_packet_cannot_partially_revive_superseded_target(app):
    fde = client_for(app)
    old = publish(fde, samples=["MC-01", "MC-02"])
    packet = next(p for p in old["packets"] if p["count"] == 2)
    ok(change(fde, old, packet))
    publish(fde, samples=["MC-02"], experts=["expert3"])
    assert change(fde, old, packet, "expert4").status_code == 409
    assert not ok(client_for(app, "expert4").get(ROOT + "/tasks"))["items"]


def label(question, relation, *, wider=False):
    value = assessment(question, "周日")
    first, second = value["anchors"]
    first["reference"] = {"key": "m0", "field": "日期", "relation": "relative"}
    second["reference"] = {"key": "m0", "field": "时刻", "relation": relation}
    if wider:
        second.update(end=12, quote="还是这个点。")
        value["anchors"].reverse()
    return value


def submit_labels(app, campaign, relation):
    for index, packet in enumerate(campaign["packets"]):
        expert = client_for(app, packet["expert"])
        path = invitation(packet)
        doc = ok(expert.post(path + "/claim"))
        question = doc["questions"][0]
        request = sheet(doc)
        request["answers"][question["id"]] = label(
            question, relation if index else "keep", wider=bool(index)
        )
        ok(expert.post(path + "/submit", json=request))


def test_conflicting_reference_requires_arbitration_and_freezes_decision(app):
    fde, arbiter, owner = (
        client_for(app, role) for role in ("fde", "arbiter", "owner")
    )
    campaign = publish(fde)
    submit_labels(app, campaign, "negate")
    assert not ok(owner.get(ROOT + "/tasks"))["items"]
    task = first_task(arbiter)
    assert task["state"] == "disputed"
    url = ROOT + "/items/" + task["id"]
    initial = ok(arbiter.get(url))
    assert "answers" not in initial
    answer = label(initial["question"], "keep")
    ok(
        arbiter.post(
            url + "/decision", json={"action": "independent", "answer": answer}
        )
    )
    assert len(ok(arbiter.get(url))["answers"]) == 2
    ok(
        arbiter.post(
            url + "/decision",
            json={
                "action": "resolve",
                "answer": answer,
                "reason": "原请求要求保留时刻。",
            },
        )
    )
    ok(owner.post(url + "/decision", json={"action": "freeze"}))
    gold = ok(fde.get("/api/samples/MC-01"))["gold"][0]
    assert gold["revision"] == 2
    assert [a["reference"]["relation"] for a in gold["evidence"]] == [
        "relative",
        "keep",
    ]


def test_equal_references_ignore_anchor_order_and_quote_punctuation(app):
    fde = client_for(app)
    submit_labels(app, publish(fde), "keep")
    assert first_task(client_for(app, "owner"))["state"] == "ready"
    assert not ok(client_for(app, "arbiter").get(ROOT + "/tasks"))["items"]
