"""Non-blind A2UI review: source binding, identity boundaries and an atomic receipt."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from datetime import datetime, timezone
import pytest

from tests.support import fresh_app, client_for

API = "/api/compare-surfaces/MC-01"
ACTIONS = API + "/actions"


@pytest.fixture
def env():
    app = fresh_app()
    return app, client_for(app)


def action(c):
    info = c.get(API).json()
    s = info["message"]["createSurface"]
    assert not s["sendDataModel"] and info["receipt"] is None
    nodes = {x["id"]: x for x in s["components"]}
    assert nodes["left"]["text"].endswith("改到周日，还是上午九点。")
    assert nodes["right"]["text"].endswith("往后推一天，还是这个点。")
    assert (
        "[0, 5) 往后推一天" in nodes["evidence"]["text"]
        and "[6, 11) 还是这个点" in nodes["evidence"]["text"]
    )
    event = nodes["submitReview"]["action"]["event"]
    assert s["dataModel"] == {"draft": {"weekday": "", "time": "", "reason": ""}}
    return {
        "version": "1.0",
        "action": {
            "name": event["name"],
            "surfaceId": s["surfaceId"],
            "sourceComponentId": "submitReview",
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "context": {
                **event["context"],
                "weekday": "周日",
                "time": "09:00",
                "reason": "第一轮时刻保持不变。",
            },
        },
    }


def test_exact_pair_scope_and_no_hidden_gold_or_trace(env):
    app, c = env
    request = action(c)
    for who in (
        "expert1",
        "expert2",
        "admin",
        "arbiter",
        "approver",
        "owner",
        "auditor",
    ):
        other = client_for(app, who)
        assert other.get(API).status_code == 403
        assert other.post(ACTIONS, json=request).status_code == 403
    assert client_for(app, tenant="hl").get(API).status_code == 404
    assert client_for(app, tenant="hl").post(ACTIONS, json=request).status_code == 404
    assert c.get(API.replace("MC-01", "MC-02")).status_code == 404
    assert c.get("/api/compare-surfaces/pending").status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-01' AND tenant='jc'"
        )
    assert c.get(API).status_code == 404
    assert c.post(ACTIONS, json=request).status_code == 404


def test_submit_repeat_is_one_pending_item_no_gold_and_no_reopening(env):
    app, c = env
    payload = action(c)
    before = c.get("/api/samples/MC-01").json()["gold"]
    with ThreadPoolExecutor(max_workers=3) as pool:
        results = list(pool.map(lambda _: c.post(ACTIONS, json=payload), range(3)))
    assert all(r.status_code == 200 for r in results), [r.text for r in results]
    body = results[0].json()
    assert results[1].json() == results[2].json() == body
    receipt = body["receipt"]
    assert (
        receipt["status"] == "pending_review" and receipt["normalized_weekday"] == "SUN"
    )
    assert body["messages"][0]["updateDataModel"]["value"] == receipt
    patch = body["messages"][1]["updateComponents"]["components"]
    assert [n["id"] for n in patch] == ["root", "receipt"]
    assert "submitReview" not in str(patch)
    assert c.get("/api/samples/MC-01").json()["gold"] == before
    closed = c.get(API).json()
    assert (
        closed["receipt"] == receipt
        and "TextField" not in str(closed)
        and "submitReview" not in str(closed)
    )
    payload["action"]["context"]["time"] = "10:00"
    assert c.post(ACTIONS, json=payload).status_code == 409
    pending = (
        client_for(app, "owner").get("/api/compare-surfaces/pending").json()["items"]
    )
    assert (
        len(pending) == 1
        and pending[0]["receipt"] == receipt
        and not pending[0]["stale"]
    )
    assert (
        client_for(app, "owner", tenant="hl")
        .get("/api/compare-surfaces/pending")
        .json()["items"]
        == []
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='compare.review.submit'"
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM compare_submissions").fetchone()[0] == 1


def test_reject_malformed_context_scope_and_timestamp_before_storage(env):
    app, c = env
    request = action(c)
    for key, value in [
        ("name", "freezeGold"),
        ("timestamp", "2026-02-30T12:00:00Z"),
        ("sourceComponentId", "other"),
    ]:
        invalid = deepcopy(request)
        invalid["action"][key] = value
        assert c.post(ACTIONS, json=invalid).status_code == 422
    for key, value, status in [
        ("sample_id", "MC-02", 422),
        ("revision", 1, 409),
        ("operationId", "unknown", 409),
        ("weekday", "明天", 422),
        ("time", "24:99", 422),
        ("reason", "", 422),
        ("revision", True, 422),
    ]:
        invalid = deepcopy(request)
        invalid["action"]["context"][key] = value
        assert c.post(ACTIONS, json=invalid).status_code == status
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM compare_submissions").fetchone()[0] == 0


@pytest.mark.parametrize("change", ["revision", "anchor", "rule"])
def test_reject_drifted_source_and_rules(env, change):
    app, c = env
    payload = action(c)
    if change == "rule":
        r = client_for(app, "owner").post(
            "/api/rubrics",
            json={
                "previous": 0,
                "method": "exact",
                "field": "日期",
                "rationale": "规范日期比较方式。",
            },
        )
        assert r.status_code == 200
    else:
        with app.state.connect(write=True) as db:
            update = (
                "revision=revision+1"
                if change == "revision"
                else "chat=json_set(chat,'$[2].text','换到周一。')"
            )
            db.execute(f"UPDATE samples SET {update} WHERE tenant='jc' AND id='MC-01'")
    assert c.post(ACTIONS, json=payload).status_code == 409
