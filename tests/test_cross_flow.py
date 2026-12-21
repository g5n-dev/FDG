"""Repeatable cross-module acceptance tests against an isolated SQLite database."""

from uuid import uuid4

import pytest

from tests.support import client_for, fresh_app

REVIEWS = "/api/reviews"
SAMPLE = "/api/samples/MC-01"


@pytest.fixture()
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def launch(fde):
    payload = {
        "title": "改期语义独立复核",
        "samples": ["MC-01"],
        "kind": "label",
        "experts": ["expert1", "expert2"],
    }
    preview = ok(fde.post(REVIEWS + "/preview", json=payload))
    assert preview["items"][0]["assigned"] == ["expert1", "expert2"]
    created = ok(
        fde.post(
            REVIEWS + "/campaigns",
            json={
                **payload,
                "digest": preview["digest"],
                "operation": str(uuid4()),
            },
        )
    )
    return next(
        row
        for row in ok(fde.get(REVIEWS + "/campaigns"))["items"]
        if row["id"] == created["id"]
    )


def assessment(question, day):
    msg = question["messages"][-1]
    assert msg["text"] == "往后推一天，还是这个点。"
    return {
        "reason": "以第一轮的周六上午九点为参照，日期顺延，时刻继承。",
        "expected": {"日期": day, "时刻": "09:00"},
        "anchors": [
            {
                "key": msg["key"],
                "start": start,
                "end": end,
                "quote": msg["text"][start:end],
            }
            for start, end in [(0, 5), (6, 11)]
        ],
    }


def evaluate(fde, version, mode="full"):
    return ok(
        fde.post(
            SAMPLE + "/evaluate",
            json={
                "gold_version": version,
                "sample_revision": 1,
                "mode": mode,
            },
        )
    )


def test_blind_questionnaire_through_gold_evaluation_and_insights(app):
    fde = client_for(app, "fde")
    owner = client_for(app, "owner")
    arbiter = client_for(app, "arbiter")
    initial = ok(fde.get(SAMPLE))
    assert initial["sample"]["revision"] == 1
    assert [g["revision"] for g in initial["gold"]] == [1]
    baseline = evaluate(fde, 1)
    campaign = launch(fde)

    for index, packet in enumerate(campaign["packets"]):
        expert = client_for(app, packet["expert"])
        inbox = ok(expert.get(REVIEWS + "/tasks"))["items"]
        assert len(inbox) == 1 and inbox[0]["token"] == packet["token"]
        url = REVIEWS + "/invite/" + packet["token"]
        sheet = ok(expert.post(url + "/claim"))
        question = sheet["questions"][0]
        assert "outputs" not in question and question["draft"] == {}
        assert not any("周日" in m["text"] for m in question["messages"])
        assert expert.get(SAMPLE).status_code == 403
        submission = {
            "revision": sheet["revision"],
            "operation": str(uuid4()),
            "answers": {
                question["id"]: assessment(question, "周日" if index == 0 else "周六")
            },
        }
        receipt = ok(expert.post(url + "/submit", json=submission))
        assert receipt["receipt"] and receipt["status"] == "submitted"
        assert ok(expert.post(url + "/submit", json=submission)) == receipt
        if index == 0:
            assert not ok(arbiter.get(REVIEWS + "/tasks"))["items"]

    assert not ok(owner.get(REVIEWS + "/tasks"))["items"]
    assert ok(fde.get(SAMPLE))["gold"] == initial["gold"]
    item = ok(arbiter.get(REVIEWS + "/tasks"))["items"][0]
    path = REVIEWS + "/items/" + item["id"]
    assert item["state"] == "disputed"
    before = ok(arbiter.get(path))
    assert "answers" not in before
    assert owner.post(path + "/decision", json={"action": "freeze"}).status_code == 404
    decision = assessment(before["question"], "周日")
    ok(
        arbiter.post(
            path + "/decision", json={"action": "independent", "answer": decision}
        )
    )
    assert len(ok(arbiter.get(path))["answers"]) == 2
    ok(
        arbiter.post(
            path + "/decision",
            json={
                "action": "resolve",
                "answer": decision,
                "reason": "原日历日顺延一天，本地时刻保持。",
            },
        )
    )
    assert ok(owner.get(path))["state"] == "adjudicated"
    assert (
        ok(owner.post(path + "/decision", json={"action": "freeze"}))["state"]
        == "frozen"
    )

    current = ok(fde.get(SAMPLE))
    assert current["gold"][1:] == initial["gold"]
    gold = current["gold"][0]
    assert (gold["source"], gold["revision"]) == (campaign["id"], 2)
    assert gold["expectation"] == decision["expected"]
    assert [a["quote"] for a in gold["evidence"]] == ["往后推一天", "还是这个点"]
    full, visible = evaluate(fde, 2), evaluate(fde, 2, "io")
    assert [(c["turn"], c["result"]) for c in full["report"]["checks"]] == [
        (2, "fail"),
        (3, "fail"),
        (4, "pass"),
    ]
    assert full["report"]["gold"] == 2 and full["report"]["known"] == 3
    assert [c["result"] for c in visible["report"]["checks"]] == [
        "unknown",
        "fail",
        "pass",
    ]
    assert visible["report"]["total"] == 3 and visible["report"]["known"] == 2
    assert evaluate(fde, 1)["report"] == baseline["report"]
    insights = ok(fde.get("/api/insights"))
    runs = {row["id"]: row for row in insights["runs"]}
    for expected in [baseline, full, visible]:
        actual = runs[expected["id"]]
        assert actual["report"] == expected["report"]
        assert actual["gold_version"] == expected["report"]["gold"]
    assert [g["id"] for g in insights["gold"] if g["source"] == campaign["id"]] == [
        gold["id"]
    ]
    other = client_for(app, "fde", "hl")
    assert len(ok(other.get(SAMPLE))["gold"]) == 1
    assert ok(other.get("/api/insights"))["runs"] == []


def test_revoked_roster_permissions_and_same_expert_in_other_tenant(app):
    fde, admin = client_for(app, "fde"), client_for(app, "admin")
    campaign = launch(fde)
    packet = campaign["packets"][0]
    expert_id = packet["expert"]
    actor = client_for(app, expert_id)
    other = client_for(app, expert_id, "hl")
    link = REVIEWS + "/invite/" + packet["token"]
    sheet = ok(actor.post(link + "/claim"))
    q = sheet["questions"][0]
    draft = {"revision": sheet["revision"], "answers": {q["id"]: assessment(q, "周日")}}
    rev = ok(actor.put(link + "/draft", json=draft))["revision"]
    assert other.get(link).status_code == 404
    ok(admin.delete("/api/members/" + expert_id))
    assert actor.get(link).status_code == 401
    assert (
        actor.post(
            link + "/submit", json={**draft, "revision": rev, "operation": str(uuid4())}
        ).status_code
        == 401
    )
    assert (
        other.post(REVIEWS + "/locate", json={"token": packet["token"]}).status_code
        == 404
    )
    assert ok(other.get(REVIEWS + "/tasks"))["items"] == []
    detail = ok(fde.get(REVIEWS + "/campaigns"))["items"][0]
    assert (
        detail["received"],
        detail["required"],
        detail["effective"],
        detail["shortfall"],
    ) == (0, 2, 1, 1)
    assert (
        next(p for p in detail["packets"] if p["expert"] == expert_id)["status"]
        == "revoked"
    )
    ok(
        fde.post(
            REVIEWS + "/campaigns/" + campaign["id"] + "/actions",
            json={
                "action": "reassign",
                "packet": packet["id"],
                "expert": "expert3",
            },
        )
    )
    replacement = client_for(app, "expert3")
    new = ok(replacement.get(REVIEWS + "/tasks"))["items"][0]
    assert new["token"] != packet["token"]
    assert not ok(replacement.post(REVIEWS + "/invite/" + new["token"] + "/claim"))[
        "questions"
    ][0]["draft"]
