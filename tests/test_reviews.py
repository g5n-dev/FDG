"""End-to-end, real SQLite and authenticated sessions. No outbound messages."""

from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch
from uuid import uuid4

import pytest
from fdg.core import dump, load
from fdg.reviews import summary
from fdg.review_forms import canonical, classify, route
from tests.support import client_for, fresh_app

ROOT = "/api/reviews"


@pytest.fixture()
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def plan(**attrs):
    return {
        "title": "会话质检",
        "samples": ["MC-01"],
        "experts": ["expert1", "expert2"],
        "kind": "label",
        "hours": 24,
        **attrs,
    }


def publish(fde, **attrs):
    body = plan(**attrs)
    preview = ok(fde.post(ROOT + "/preview", json=body))
    request = {**body, "digest": preview["digest"], "operation": str(uuid4())}
    result = ok(fde.post(ROOT + "/campaigns", json=request))
    assert ok(fde.post(ROOT + "/campaigns", json=request)) == result
    rows = ok(fde.get(ROOT + "/campaigns"))["items"]
    return next(row for row in rows if row["id"] == result["id"])


def invitation(p):
    return ROOT + "/invite/" + p["token"]


def answer(q, expected="周日"):
    m = q["messages"][-1]
    anchor = {"key": m["key"], "quote": m["text"][:2], "start": 0, "end": 2}
    ans = {"anchors": [anchor], "reason": "前文指定的时段不变，顺延一天。"}
    if q.get("outputs"):
        # Synthetic opposing preferences test item weighting, independent of the
        # randomized left/right presentation. They are not factual gold labels.
        preferred = {"周日上午九点，还未提交。", "已预约成功。"}
        assert len(preferred.intersection(q["outputs"])) == 1
        first = q["outputs"][0] in preferred
        ans.update(
            preference="left" if first else "right",
            scores=[5, 5, 5, 1, 1, 1] if first else [1, 1, 1, 5, 5, 5],
        )
    else:
        ans["expected"] = {
            field: "09:00" if field == "时刻" else expected for field in q["fields"]
        }
    return ans


def sheet(doc, expected="周日"):
    return {
        "revision": doc["revision"],
        "operation": str(uuid4()),
        "answers": {q["id"]: answer(q, expected) for q in doc["questions"]},
    }


def submit_all(app, campaign, disagreement=False):
    for i, p in enumerate(campaign["packets"]):
        c = client_for(app, p["expert"])
        url = invitation(p)
        doc = ok(c.post(url + "/claim"))
        body = sheet(doc, "周六" if disagreement and i else "周日")
        ok(c.post(url + "/submit", json=body))


def first_task(c):
    return ok(c.get(ROOT + "/tasks"))["items"][0]


def test_selection_and_snapshot(app):
    fde = client_for(app)
    items = ok(fde.get(ROOT + "/candidates"))["items"]
    assert [i["count"] for i in items] == [2, 2, 1, 0]
    assert (
        len(ok(fde.get(ROOT + "/candidates", params={"q": "往后推一天"}))["items"]) == 1
    )
    assert ok(fde.get(ROOT + "/candidates?min_turns=100"))["items"][0]["id"] == "LC-07"
    assert fde.post(ROOT + "/preview", json=plan(samples=["MC-03"])).status_code == 422
    assert (
        fde.post(ROOT + "/preview", json=plan(experts=["expert1"])).status_code == 409
    )
    assert (
        fde.post(ROOT + "/preview", json=plan(experts=["expert1", "fde"])).status_code
        == 422
    )
    assert fde.post(ROOT + "/preview", json=plan(tenant="hl")).status_code == 422
    body = plan(samples=["MC-01", "MC-01", "LC-07", "MC-02"])
    before = ok(fde.post(ROOT + "/preview", json=body))
    assert len(before["items"]) == 3
    assert not ok(fde.get(ROOT + "/campaigns"))["items"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    changed = {**body, "digest": before["digest"], "operation": str(uuid4())}
    assert fde.post(ROOT + "/campaigns", json=changed).status_code == 409
    campaign = publish(fde, **body)
    assert campaign["required"] == 5 and len(campaign["packets"]) == 2
    assert fde.post(ROOT + "/preview", json=body).status_code == 409
    with app.state.connect() as db:
        assert summary(db, "jc") == dict(
            campaigns=1, pending=5, submitted=0, conflicts=0
        )


def test_blind_draft_receipt_and_tenant_boundaries(app):
    fde = client_for(app)
    campaign = publish(fde)
    packet = campaign["packets"][0]
    first, other = [client_for(app, p["expert"]) for p in campaign["packets"]]
    url = invitation(packet)
    assert fde.get(url).status_code == 403
    assert other.get(url).status_code == 404
    assert client_for(app, packet["expert"], "hl").get(url).status_code == 404
    assert client_for(app, "admin").get(ROOT + "/campaigns").status_code == 403
    assert "questions" not in ok(first.get(url))
    doc = ok(first.post(url + "/claim"))
    q = doc["questions"][0]
    assert q["messages"][-1]["text"] == "往后推一天，还是这个点。"
    assert not any(
        s in dump(doc)
        for s in ["周日", "先核对", "MC-01", "trace", "uncertainty", "priority_score"]
    )
    body = sheet(doc)
    ans = body["answers"][q["id"]]
    ans["anchors"][0]["quote"] = "篡改"
    assert first.put(url + "/draft", json=body).status_code == 422
    body = sheet(doc)
    ok(first.put(url + "/draft", json=body))
    assert first.put(url + "/draft", json=body).status_code == 409
    newer = ok(first.get(url))
    assert newer["questions"][0]["draft"]["expected"]["日期"] == "周日"
    assert "周日" not in dump(
        ok(other.post(invitation(campaign["packets"][1]) + "/claim"))
    )
    body["revision"] = newer["revision"]
    r = ok(first.post(url + "/submit", json=body))
    assert r["status"] == "submitted" and r["receipt"] and "questions" not in r
    assert ok(first.post(url + "/submit", json=body)) == r
    assert first.put(url + "/draft", json=body).status_code == 409
    assert first.post(url + "/submit", json={**body, "answers": {}}).status_code == 409
    report = ok(fde.get(ROOT + "/campaigns"))["items"][0]
    assert report["received"] == 1 and "周日" not in dump(report)
    assert not ok(client_for(app, "owner").get(ROOT + "/tasks"))["items"]


def test_arbitration_then_owner_freeze(app):
    fde, arb, owner = (client_for(app, role) for role in ("fde", "arbiter", "owner"))
    c = publish(fde)
    submit_all(app, c, disagreement=True)
    i = first_task(arb)
    url = ROOT + "/items/" + i["id"]
    assert i["state"] == "disputed" and fde.get(url).status_code == 403
    assert owner.post(url + "/decision", json={"action": "freeze"}).status_code == 404
    orig = ok(arb.get(url))
    assert "answers" not in orig
    body = {
        "action": "resolve",
        "reason": "按原句的相对日期折算",
        "answer": answer(orig["question"]),
    }
    assert arb.post(url + "/decision", json=body).status_code == 409
    ok(arb.post(url + "/decision", json={**body, "action": "independent"}))
    assert len(ok(arb.get(url))["answers"]) == 2
    ok(arb.post(url + "/decision", json=body))
    assert first_task(owner)["state"] == "adjudicated"
    assert (
        ok(owner.post(url + "/decision", json={"action": "freeze"}))["state"]
        == "frozen"
    )
    assert owner.post(url + "/decision", json={"action": "freeze"}).status_code == 404
    with app.state.connect() as db:
        row = db.execute(
            "SELECT * FROM gold WHERE tenant='jc' AND source=?", (c["id"],)
        ).fetchone()
        assert row["revision"] == 2 and load(row["expectation"]) == {
            "日期": "周日",
            "时刻": "09:00",
        }
        assert load(row["evidence"])[0]["source_revision"] == 1
        assert summary(db, "jc")["conflicts"] == 0


def test_rating_keeps_identity_blind_not_gold(app):
    fde, owner = client_for(app), client_for(app, "owner")
    c = publish(fde, kind="rating")
    submit_all(app, c)
    i = first_task(owner)
    assert i["state"] == "ready"
    url = ROOT + "/items/" + i["id"] + "/decision"
    assert owner.post(url, json={"action": "freeze"}).status_code == 409
    assert ok(owner.post(url, json={"action": "accept"}))["state"] == "accepted"
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (c["id"],)
            ).fetchone()[0]
            == 0
        )


def test_reassign_revoke_reminders_and_deadline(app):
    fde = client_for(app)
    c = publish(fde)
    path = ROOT + "/campaigns/" + c["id"] + "/actions"
    p = c["packets"][0]
    expert = client_for(app, p["expert"])
    doc = ok(expert.post(invitation(p) + "/claim"))
    ok(expert.put(invitation(p) + "/draft", json=sheet(doc)))
    assert ok(fde.post(path, json={"action": "remind"}))["count"] == 2
    assert ok(fde.post(path, json={"action": "remind"}))["count"] == 0
    assert first_task(expert)["reminder_at"]
    ok(
        fde.post(
            path, json={"action": "reassign", "packet": p["id"], "expert": "expert3"}
        )
    )
    assert expert.get(invitation(p)).status_code == 404
    replacement = client_for(app, "expert3")
    url = invitation(first_task(replacement))
    assert not ok(replacement.post(url + "/claim"))["questions"][0]["draft"]
    other = c["packets"][1]
    ok(fde.post(path, json={"action": "revoke", "packet": other["id"]}))
    assert client_for(app, other["expert"]).get(invitation(other)).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE rev_campaigns SET expires_at='2020-01-01' WHERE id=?", (c["id"],)
        )
    assert replacement.get(url).status_code == 404
    assert first_task(replacement)["status"] == "expired"


def test_holdout_family_excluded_and_snapshot_invalidates(app):
    fde = client_for(app)
    c = publish(fde)
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1,'$.family','MC-01')
                      WHERE tenant='jc' AND id='MC-03'""")
    samples = ok(fde.get(ROOT + "/candidates"))["items"]
    assert {s["id"] for s in samples} == {"LC-07", "MC-02"}
    assert fde.get(ROOT + "/samples/MC-01").status_code == 404
    p = c["packets"][0]
    assert (
        client_for(app, p["expert"]).post(invitation(p) + "/claim").status_code == 409
    )


def test_thresholds_and_order_normalization():
    assert [
        route(score, u, 80)[0]
        for score, u in ((79.99, 0.99), (80, 0.599), (80, 0.6), (90, None))
    ] == [0, 1, 2, 0]
    a = {
        "preference": "left",
        "scores": [1, 2, 3, 4, 5, 5],
        "outcome": "answer",
        "anchors": [{"key": "output-0"}],
    }
    assert canonical(canonical(a, True), True) == a
    assert classify([a, canonical(a, True)], "rating") == "disputed"


def test_parallel_publish_is_idempotent(app):
    fdes = [client_for(app) for _ in range(2)]
    cfg = plan()
    pre = ok(fdes[0].post(ROOT + "/preview", json=cfg))
    body = {**cfg, "digest": pre["digest"], "operation": str(uuid4())}
    with ThreadPoolExecutor(2) as executor:
        results = list(
            executor.map(lambda c: ok(c.post(ROOT + "/campaigns", json=body)), fdes)
        )
    assert results[0] == results[1]
    assert len(ok(fdes[0].get(ROOT + "/campaigns"))["items"]) == 1


def test_invitation_locator_only_discloses_membership_to_assignee(app):
    fde = client_for(app, "fde", "hl")
    c = publish(fde)
    p = c["packets"][0]
    data = {"token": p["token"]}
    expert = client_for(app, p["expert"], "jc")
    assert ok(expert.post(ROOT + "/locate", json=data)) == {
        "tenant": "hl",
        "name": "智能质检中心",
    }
    assert expert.get(invitation(p)).status_code == 404
    assert (
        client_for(app, "expert6").post(ROOT + "/locate", json=data).status_code == 404
    )
    ok(fde.post(ROOT + "/campaigns/" + c["id"] + "/actions", json={"action": "revoke"}))
    assert expert.post(ROOT + "/locate", json=data).status_code == 404


def test_incomplete_material_can_be_assessed_but_not_frozen(app):
    fde = client_for(app)
    c = publish(fde, samples=["LC-07"])
    p = c["packets"][0]
    visible = ok(client_for(app, p["expert"]).post(invitation(p) + "/claim"))[
        "questions"
    ][0]
    assert not visible["complete"] and visible["cutoff"] == 91
    assert visible["messages"][0]["turn"] == 3 and visible["messages"][-1]["turn"] == 91
    assert "城西店" not in dump(visible)
    submit_all(app, c)
    row = ok(fde.get(ROOT + "/campaigns"))["items"][0]
    assert row["items"][0]["state"] == "needs_evidence"
    assert not ok(client_for(app, "owner").get(ROOT + "/tasks"))["items"]
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (c["id"],)
            ).fetchone()[0]
            == 0
        )


def test_removing_and_readding_member_does_not_revive_invitation(app):
    fde = client_for(app)
    p = publish(fde)["packets"][0]
    expert = client_for(app, p["expert"])
    ok(expert.post(invitation(p) + "/claim"))
    with app.state.connect(write=True) as db:
        db.execute(
            "DELETE FROM memberships WHERE tenant='jc' AND user_id=?", (p["expert"],)
        )
        db.execute("INSERT INTO memberships VALUES('jc',?,'expert')", (p["expert"],))
    assert expert.get(invitation(p)).status_code == 404
    assert expert.post(ROOT + "/locate", json={"token": p["token"]}).status_code == 404
    assert not ok(expert.get(ROOT + "/tasks"))["items"]


def test_sealed_item_survives_withdrawal_of_other_invites(app):
    fde = client_for(app)
    campaign = publish(
        fde, samples=["MC-02", "MC-01"], experts=["expert1", "expert2", "expert3"]
    )
    p = campaign["packets"][0]
    c = client_for(app, p["expert"])
    doc = ok(c.post(invitation(p) + "/claim"))
    assert doc["count"] == 1
    ok(c.post(invitation(p) + "/submit", json=sheet(doc)))
    ok(
        fde.post(
            ROOT + "/campaigns/" + campaign["id"] + "/actions",
            json={"action": "revoke"},
        )
    )
    assert first_task(client_for(app, "owner"))["state"] == "ready"
    with app.state.connect() as db:
        assert summary(db, "jc")["submitted"] == 1
        assert summary(db, "jc")["pending"] == 0


@pytest.mark.parametrize("single_flip", [0, 1])
def test_quality_report_only_after_whole_cohort_review(app, single_flip):
    fde, owner = client_for(app), client_for(app, "owner")
    # MC-01 gets two experts seeing opposite orders. MC-02 gets one expert.
    with patch("fdg.reviews.secrets.randbelow", side_effect=[0, 1, single_flip]):
        c = publish(
            fde,
            samples=["MC-01", "MC-02"],
            experts=["expert1", "expert2", "expert3"],
            kind="rating",
        )
    submit_all(app, c)

    def report():
        return ok(fde.get(ROOT + "/campaigns"))["items"][0]["review_report"]

    assert report() is None
    for i, item in enumerate(ok(owner.get(ROOT + "/tasks"))["items"]):
        detail = ok(owner.get(ROOT + "/items/" + item["id"]))
        expected = [5, 5, 5, 1, 1, 1] if item["required"] == 2 else [1, 1, 1, 5, 5, 5]
        assert [a["scores"] for a in detail["answers"]] == [expected] * item["required"]
        ok(
            owner.post(
                ROOT + "/items/" + item["id"] + "/decision", json={"action": "accept"}
            )
        )
        if not i:
            assert report() is None
    assert report() == {"sample_count": 2, "scores": [3.0] * 6}


def test_decline_partial_save_and_no_score_for_missing_material(app):
    fde = client_for(app)
    inspected = ok(fde.get(ROOT + "/samples/LC-07"))
    assert inspected["turns"] == 126 and inspected["cutoff"] == 91
    assert route(101, 0.8, 80) == (0, "待校验分数")
    assert classify([], "label") == "collecting"
    c = publish(fde, samples=["MC-01", "MC-02"])
    for n, p in enumerate(c["packets"]):
        client = client_for(app, p["expert"])
        url = invitation(p)
        if n == 1:
            assert ok(client.post(url + "/decline")) == {"status": "declined"}
            assert client.post(url + "/claim").status_code == 404
            continue
        doc = ok(client.post(url + "/claim"))
        assert doc["count"] == 2
        sheet_data = sheet(doc)
        single = {"outcome": "missing", "reason": "没有当前预约的回执"}
        sheet_data["answers"][doc["questions"][1]["id"]] = single
        patch = {"answers": {doc["questions"][1]["id"]: single}, "revision": 0}
        sheet_data["revision"] = ok(client.put(url + "/draft", json=patch))["revision"]
        ok(client.post(url + "/submit", json=sheet_data))
    report = ok(fde.get(ROOT + "/campaigns"))["items"][0]
    assert report["shortfall"] == 1
    assert [i["state"] for i in report["items"]] == ["collecting", "needs_evidence"]


def test_owner_can_request_evidence_and_incomparable_is_not_a_zero(app):
    fde, owner = client_for(app), client_for(app, "owner")
    c = publish(fde)
    submit_all(app, c)
    item = first_task(owner)
    path = ROOT + "/items/" + item["id"] + "/decision"
    assert owner.post(path, json={"action": "return"}).status_code == 422
    assert (
        ok(owner.post(path, json={"action": "return", "reason": "请补充关联依据"}))[
            "state"
        ]
        == "needs_evidence"
    )
    review = publish(fde, kind="rating", experts=["expert3", "expert4"])
    for p in review["packets"]:
        expert = client_for(app, p["expert"])
        url = invitation(p)
        doc = ok(expert.post(url + "/claim"))
        body = {
            "revision": doc["revision"],
            "operation": str(uuid4()),
            "answers": {
                doc["questions"][0]["id"]: {
                    "preference": "incomparable",
                    "reason": "目标不同",
                }
            },
        }
        ok(expert.post(url + "/submit", json=body))
    assert (
        ok(fde.get(ROOT + "/campaigns"))["items"][0]["items"][0]["state"]
        == "needs_evidence"
    )
    assert not ok(owner.get(ROOT + "/tasks"))["items"]
