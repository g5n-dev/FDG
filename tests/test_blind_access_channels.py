"""S-05 probes only existing review / agent routes, with synthetic answer markers."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import uid
from fdg.main import create_app
from tests.browser.conftest import browser, fdg_url  # noqa: F401
from tests.browser.test_review_browser import claim, launch, login, seal  # noqa: F401
from tests.support import client_for
from tests.test_reviews import ROOT, invitation, ok, publish, sheet

MARKER = "首位判断专用标记Z7Q1"
STRATEGY = "内部策略版本X4K8"


@pytest.fixture
def pair(tmp_path):
    app = create_app(tmp_path / "blind.sqlite3", testing=True)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.policy_id',?,'$.model',?) WHERE tenant='jc' AND id='MC-01'",
            (STRATEGY, STRATEGY),
        )
    fde = client_for(app)
    campaign = publish(fde, kind="rating", title=STRATEGY)
    packets = {p["expert"]: p for p in campaign["packets"]}
    first = client_for(app, "expert1")
    second = client_for(app, "expert2")
    first_url = invitation(packets["expert1"])
    own_url = invitation(packets["expert2"])
    doc = ok(first.post(first_url + "/claim"))
    payload = sheet(doc)
    next(iter(payload["answers"].values()))["reason"] = MARKER
    ok(first.put(first_url + "/draft", json=payload))
    draft = ok(first.get(first_url))
    assert draft["questions"][0]["draft"]["reason"] == MARKER
    payload["revision"] = draft["revision"]
    return app, fde, campaign, packets, first, second, first_url, own_url, payload


def private(response, *secrets):
    text = json.dumps(response, ensure_ascii=False)
    assert all(x not in text for x in (MARKER, STRATEGY, *secrets))


def denials(app):
    with app.state.connect() as db:
        rows = db.execute(
            "SELECT actor,resource,detail FROM events WHERE tenant='jc' AND action='access.denied' AND actor='expert2' ORDER BY id"
        ).fetchall()
    assert all(r["resource"] == "expert2" for r in rows)
    return [json.loads(r["detail"]) for r in rows]


def test_peer_draft_and_sealed_receipt_are_inaccessible(pair):
    app, fde, campaign, packets, first, second, foreign, own, payload = pair
    foreign_token = packets["expert1"]["token"]
    # A real invitation exists. The assigned expert can read it in the same state.
    assert ok(first.get(foreign + "/status"))["status"] == "started"
    assert ok(second.get(own))["status"] == "invited"
    tasks = ok(second.get(ROOT + "/tasks"))["items"]
    assert [t["token"] for t in tasks] == [packets["expert2"]["token"]]
    own_doc = ok(second.post(own + "/claim"))
    question = own_doc["questions"][0]
    assert not question["draft"] and len(question["outputs"]) == 2
    private(
        [tasks, own_doc],
        foreign_token,
        "expert1",
        "flipped",
        "model",
        "policy_id",
        "MC-01",
    )
    assert second.get(foreign).status_code == 404
    assert (
        second.post(ROOT + "/locate", json={"token": foreign_token}).status_code == 404
    )
    receipt = ok(first.post(foreign + "/submit", json=payload))["receipt"]
    assert ok(first.get(foreign))["receipt"] == receipt
    for response in [
        second.get(foreign),
        second.get(foreign + "/status"),
        second.post(foreign + "/claim"),
    ]:
        assert response.status_code == 404
        private(response.json(), receipt, foreign_token)
    item = campaign["items"][0]["id"]
    assert second.get(ROOT + "/items/" + item).status_code == 403
    reopened = ok(second.get(own))
    assert not reopened["questions"][0]["draft"]
    private(
        [reopened, ok(second.get(ROOT + "/tasks"))], receipt, foreign_token, "expert1"
    )
    report = ok(fde.get(ROOT + "/campaigns"))["items"][0]
    assert report["received"] == 1 and report["review_report"] is None
    logs = denials(app)
    assert [x["status"] for x in logs] == [404, 404, 404, 404, 404, 403]
    assert {x["route"] for x in logs} == {
        ROOT + "/invite/{token}",
        ROOT + "/locate",
        ROOT + "/invite/{token}/status",
        ROOT + "/invite/{token}/claim",
        ROOT + "/items/{iid}",
    }
    private(logs, receipt, foreign_token, item)


def test_expert_cannot_read_peer_through_ai_or_content_negotiation(pair):
    app, fde, campaign, packets, first, second, foreign, own, payload = pair
    receipt = ok(first.post(foreign + "/submit", json=payload))["receipt"]
    token = packets["expert1"]["token"]
    csv = {"Accept": "text/csv"}
    # These are actual report and form resources, not hypothetical export URLs.
    authorized = fde.get(ROOT + "/campaigns", headers=csv)
    assert authorized.status_code == 200 and authorized.headers[
        "content-type"
    ].startswith("application/json")
    assert authorized.json()["items"][0]["id"] == campaign["id"]
    assert second.get(ROOT + "/campaigns", headers=csv).status_code == 403
    assert second.get(foreign, headers=csv).status_code == 404
    own_doc = ok(second.post(own + "/claim"))
    private(own_doc, receipt, token)
    own_csv = second.get(own, headers=csv)
    assert ok(own_csv) == own_doc and "content-disposition" not in own_csv.headers
    assert second.get("/api/agent/tools").status_code == 403
    op = {
        "tool": "surface.propose",
        "operation_id": uid(),
        "arguments": {"sample_id": "MC-01", "fields": ["/sample/title", "/answers"]},
    }
    batch = {
        "operations": [
            {
                "tool": "sample.list",
                "operation_id": uid(),
                "arguments": {"format": "csv"},
            },
            op,
        ]
    }
    for path, body in [("invoke", op), ("batch", batch)]:
        denied = second.post("/api/agent/" + path, json=body)
        assert denied.status_code == 403
        private(denied.json(), receipt, token)
    logs = denials(app)
    assert [(x["route"], x["status"]) for x in logs] == [
        (ROOT + "/campaigns", 403),
        (ROOT + "/invite/{token}", 404),
        ("/api/agent/tools", 403),
        ("/api/agent/invoke", 403),
        ("/api/agent/batch", 403),
    ]
    assert all(x["reason"] == "missing_scope" for x in logs[-2:])
    private(logs, token, receipt, "/answers", "MC-01")
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM agent_ops WHERE caller='expert2'"
            ).fetchone()[0]
            == 0
        )


@pytest.fixture
def native(monkeypatch):
    monkeypatch.setenv("FDG_TEST_FRONTEND", "native")


def test_actual_second_rating_dom_and_response_remain_anonymous(native, login):  # noqa: F811
    fde = login("fde", "reviews/MC-01")
    campaign = launch(fde, rating=True)
    first = login("expert1")
    claim(first)
    first.locator("[data-cite]").first.click()
    first.locator("[data-reason]").fill(MARKER)
    for k, value in enumerate([5, 5, 5, 1, 1, 1]):
        first.locator(f'[data-score="{k}"]').select_option(str(value))
    first.locator("[data-pref]").select_option("left")
    seal(first)
    second = login("expert2", width=390)
    response = claim(second)
    question = response["questions"][0]
    assert not question["draft"]
    expect(second.locator(".rev-output .rev-quote")).to_have_text(question["outputs"])
    expect(second.locator(".rev-output")).to_contain_text("匿名回复 A")
    expect(second.locator(".rev-output")).to_contain_text("匿名回复 B")
    expect(second.locator("[data-reason]")).to_have_value("")
    assert second.locator("[data-score]").count() == 6
    assert second.locator("[data-score]").evaluate_all(
        "(els)=>els.every(el=>!el.value)"
    )
    expect(second.locator("[download], input[type=file]")).to_have_count(0)
    token = next(p["token"] for p in campaign["packets"] if p["expert"] == "expert1")
    private(
        [response, second.locator(".rev-paper").inner_html()],
        token,
        "expert1",
        "flipped",
        "model_id",
        "policy_id",
        "MC-01",
    )
    second.reload()
    expect(second.locator(".rev-output .rev-quote")).to_have_text(question["outputs"])
    private(second.locator(".rev-paper").inner_html(), token, "expert1")
