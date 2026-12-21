"""Independent acceptance checks with only disposable tenant-local state."""

from copy import deepcopy
from uuid import uuid4

from fastapi.testclient import TestClient
import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import commit, request_body
from tests.test_reviews import (
    ROOT,
    answer,
    first_task,
    invitation,
    ok,
    plan,
    publish,
    sheet,
    submit_all,
)


@pytest.fixture()
def app():
    a = fresh_app()
    yield a
    a.state.tmpdir.cleanup()


def test_s01_search_rule_snapshot_repeated_dispatch(app):
    f = client_for(app)
    filters = {"q": "往后推一天", "tag": "指代", "min_turns": 4}
    result = ok(f.get(ROOT + "/candidates", params=filters))["items"]
    assert len(result) == 1
    hits = [
        {"kind": "search", "query": "往后推一天"},
        {"kind": "rule", "tag": "指代", "min_turns": 4},
    ]
    assert result[0]["selection"]["origins"] == hits
    body = plan(samples=["MC-01", "MC-01"], selection=filters)
    preview = ok(f.post(ROOT + "/preview", json=body))
    assert len(preview["items"]) == 1
    assert preview["items"][0]["selection"]["origins"] == hits
    payload = {**body, "digest": preview["digest"], "operation": str(uuid4())}
    url = ROOT + "/campaigns"
    assert ok(f.post(url, json=payload)) == ok(f.post(url, json=payload))
    assert (
        f.post(
            url,
            json={
                **payload,
                "operation": str(uuid4()),
                "experts": ["expert3", "expert4"],
            },
        ).status_code
        == 409
    )
    (c,) = ok(f.get(url))["items"]
    assert c["items"][0]["selection"]["origins"] == hits and c["required"] == 2
    assert not ok(client_for(app, tenant="hl").get(url))["items"]
    e = client_for(app, "expert1")
    claim = ok(e.post(invitation(c["packets"][0]) + "/claim"))
    assert "selection" not in str(claim) and "origins" not in str(claim)
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                      WHERE tenant='jc' AND id='MC-01'""")
    assert not ok(f.get(url))["items"]


def long_sample():
    chat = []
    for i in range(1, 127):
        text = {3: "我选滨江店。", 91: "改到下周，地点保持。", 126: "最终回访"}.get(
            i, f"第{i}次核对"
        )
        chat.extend(
            [
                {"turn": i, "role": "user", "text": text},
                {"turn": i, "role": "assistant", "text": f"确认记录第{i}次"},
            ]
        )
    return {
        "id": "FULL-126",
        "title": "独立长程验收",
        "chat": chat,
        "turns": 126,
        "score": 97,
        "uncertainty": 0.82,
        "meta": {
            "cutoff": 91,
            "fields": ["门店"],
            "question": "应选择哪家门店？",
            "family": "LC-FULL",
        },
    }


def test_s02_import_full_126_turns_and_cut_at_input(app):
    f = client_for(app)
    sid = commit(f, dict(request_body(long_sample()), format="dialogue"))[
        "first_sample"
    ]
    source = ok(f.get(ROOT + "/samples/" + sid))
    assert (
        len(source["messages"]) == 252 and source["messages"][-2]["text"] == "最终回访"
    )
    assert len(ok(f.get(ROOT + "/samples/LC-07"))["messages"]) == 4
    c = publish(f, samples=[sid])
    e = client_for(app, "expert1")
    q = ok(e.post(invitation(c["packets"][0]) + "/claim"))["questions"][0]
    assert len(q["messages"]) == 181 and q["messages"][-1]["speaker"] == "user"
    assert (
        q["messages"][-1]["turn"] == 91 and max(m["turn"] for m in q["messages"]) == 91
    )
    assert any(m["key"] in q["focus"] and "滨江店" in m["text"] for m in q["messages"])
    assert "确认记录第91次" not in str(q) and "最终回访" not in str(q)


@pytest.mark.parametrize("started", [False, True])
def test_s06_waiting_then_new_arbiter_decides_independently(app, started):
    f = client_for(app)
    admin = client_for(app, "admin")
    if not started:
        ok(admin.delete("/api/members/arbiter"))
    c = publish(f)
    submit_all(app, c, disagreement=True)
    if started:
        first = client_for(app, "arbiter")
        url = ROOT + "/items/" + first_task(first)["id"]
        original = answer(ok(first.get(url))["question"])
        original["reason"] = "初判不应向下一人泄露"
        ok(
            first.post(
                url + "/decision", json={"action": "independent", "answer": original}
            )
        )
        assert "answers" in ok(first.get(url))
        ok(admin.delete("/api/members/arbiter"))
        assert first.get(url).status_code == 401
    item = ok(f.get(ROOT + "/campaigns"))["items"][0]["items"][0]
    assert (
        item["state"] == ("arbitrating" if started else "disputed")
        and item["awaiting_arbiter"]
    )
    claim = ROOT + "/campaigns/" + c["id"] + "/items/" + item["id"] + "/assign-arbiter"
    decision = ROOT + "/items/" + item["id"] + "/decision"
    owner = client_for(app, "owner")
    assert owner.post(decision, json={"action": "freeze"}).status_code == 404
    assert f.post(claim).status_code == 409
    user = ok(
        admin.post(
            "/api/members",
            json={"username": "newarb", "name": "候补仲裁", "role": "arbiter"},
        )
    )
    a = TestClient(app)
    session = ok(
        a.post(
            "/api/login",
            json={
                "username": "newarb",
                "password": user["initial_password"],
                "tenant": "jc",
            },
        )
    )
    a.headers.update({"X-CSRF-Token": session["csrf"], "X-Tenant": "jc"})
    assert not ok(a.get(ROOT + "/tasks"))["items"]
    assert client_for(app, tenant="hl").post(claim).status_code == 404
    assert ok(f.post(claim))["revision"] == 1
    assert f.post(claim).status_code == 409
    url = ROOT + "/items/" + first_task(a)["id"]
    q = ok(a.get(url))
    assert "answers" not in q and "independent" not in q and "初判不应" not in str(q)
    if started:
        ok(
            admin.post(
                "/api/members",
                json={"username": "arbiter", "role": "arbiter", "existing": True},
            )
        )
        assert not ok(client_for(app, "arbiter").get(ROOT + "/tasks"))["items"]
        with app.state.connect() as db:
            assert (
                "初判不应"
                in db.execute(
                    "SELECT prior_judgement FROM rev_arbiter_history"
                ).fetchone()[0]
            )
    body = {"answer": answer(q["question"]), "reason": "原日期顺延一天。"}
    assert a.post(decision, json={**body, "action": "resolve"}).status_code == 409
    ok(a.post(decision, json={**body, "action": "independent"}))
    assert len(ok(a.get(url))["answers"]) == 2
    ok(a.post(decision, json={**body, "action": "resolve"}))
    assert ok(owner.post(decision, json={"action": "freeze"}))["state"] == "frozen"


def test_s08_explicit_score_source_repair_and_missing_u(app):
    f = client_for(app)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET uncertainty=NULL,score=105 WHERE tenant='jc' AND id='MC-01'"
        )
    cand = ROOT + "/candidates"
    assert ok(f.get(cand, params={"q": "MC-01"}))["items"][0]["blocked"] == [
        "score",
        "uncertainty",
    ]
    assert ok(f.get(cand, params={"q": "MC-01", "source": "business"}))["items"][0][
        "blocked"
    ] == ["direction", "score", "uncertainty"]
    sel = {
        "source": "business",
        "corrections": {
            "MC-01": {
                "revision": 1,
                "score": 18,
                "uncertainty": 0.60,
                "reason": "核对业务质检报表",
            }
        },
    }
    assert f.post(ROOT + "/preview", json=plan(selection=sel)).status_code == 422
    sel["direction"] = "lower"
    path = ROOT + "/samples/MC-01/check-score"
    row = ok(f.post(path, json={"selection": sel}))
    assert row["count"] == 2 and row["score"] == 82 and not row["blocked"]
    frozen = publish(f, selection=sel)["items"][0]["selection"]
    assert (
        frozen["direction"] == "lower"
        and frozen["raw"] == 18
        and frozen["priority"] == 82
    )
    assert ok(f.get(cand, params={"q": "MC-01"}))["items"][0]["blocked"] == [
        "score",
        "uncertainty",
    ]
    assert (
        client_for(app, "expert1").post(path, json={"selection": sel}).status_code
        == 403
    )


def test_l01_two_cross_turn_fields_roundtrip_and_branch_guard(app):
    f = client_for(app)
    c = publish(f)
    for p in c["packets"]:
        e = client_for(app, p["expert"])
        url = invitation(p)
        doc = ok(e.post(url + "/claim"))
        q = doc["questions"][0]
        body = sheet(doc)
        text = q["messages"][-1]["text"]
        anchors = body["answers"][q["id"]]["anchors"] = [
            {
                "key": "m2",
                "start": i,
                "end": j,
                "quote": text[i:j],
                "reference": {"key": "m0", "field": field, "relation": rel},
            }
            for i, j, field, rel in [
                (0, 5, "日期", "relative"),
                (6, 11, "时刻", "keep"),
            ]
        ]
        for invalid in [
            {"key": "other:m0"},
            {"key": "m2"},
            {"field": "隐藏字段"},
            {"branch": "A"},
        ]:
            tamper = deepcopy(body)
            tamper["answers"][q["id"]]["anchors"][0]["reference"].update(invalid)
            assert e.put(url + "/draft", json=tamper).status_code == 422
        body["revision"] = ok(e.put(url + "/draft", json=body))["revision"]
        assert ok(e.get(url))["questions"][0]["draft"]["anchors"] == anchors
        ok(e.post(url + "/submit", json=body))
    owner = client_for(app, "owner")
    ok(
        owner.post(
            ROOT + "/items/" + first_task(owner)["id"] + "/decision",
            json={"action": "freeze"},
        )
    )
    evidence = ok(f.get("/api/samples/MC-01"))["gold"][0]["evidence"]
    assert [a["reference"] for a in evidence] == [a["reference"] for a in anchors]
    assert [a["quote"] for a in evidence] == ["往后推一天", "还是这个点"]


def test_s08_valid_values_cannot_be_overridden_and_stale_revision_rejected(app):
    f = client_for(app)
    path = ROOT + "/samples/MC-01/check-score"
    for correction, status in [
        ({"score": 100}, 422),
        ({"uncertainty": 0}, 422),
        ({"score": -1}, 422),
        ({"score": 1, "revision": 2}, 409),
    ]:
        fix = {"revision": 1, "reason": "测试保护", **correction}
        assert (
            f.post(
                path, json={"selection": {"corrections": {"MC-01": fix}}}
            ).status_code
            == status
        )


def test_history_before_selection_metadata_remains_readable(app):
    f = client_for(app)
    c = publish(f)
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM rev_selection WHERE tenant='jc'")
    record = ok(f.get(ROOT + "/campaigns"))["items"][0]
    assert record["items"][0]["selection"] is None
    submit_all(app, c)
    owner = client_for(app, "owner")
    assert first_task(owner)["state"] == "ready"
