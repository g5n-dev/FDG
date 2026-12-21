"""Versioned transcript edits must never mutate the as-imported call."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, ok, project


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        client = client_for(app)
        original = call(
            client,
            project(client),
            "label-test",
            segments=[
                {"speaker": "agent", "start_ms": 0, "end_ms": 300, "text": "您好"},
                {
                    "speaker": "customer",
                    "start_ms": 400,
                    "end_ms": 850,
                    "text": "查物流",
                },
                {
                    "speaker": "agent",
                    "start_ms": 900,
                    "end_ms": 1600,
                    "text": "正在核对",
                },
                {
                    "speaker": "customer",
                    "start_ms": 1700,
                    "end_ms": 2400,
                    "text": "还有退货",
                },
            ],
        )
        url = "/api/voice/calls/" + original["id"] + "/labels"
        yield app, client, original, url
    finally:
        app.state.tmpdir.cleanup()


def edited(original, **overrides):
    segments = deepcopy(original["segments"])
    segments[1].update(intent="物流查询", tags=["业务"], text="查订单配送")
    segments[2].update(speaker="customer", start_ms=950, text="想看预计送达时间")
    segments[3].update(related_turns=[2], intent="退换货")
    return {
        "previous": original["revision"],
        "operation": "edit-label-001",
        "segments": segments,
        "tags": ["物流", "退换货"],
        "note": "已复核转写",
        **overrides,
    }


def test_revision_zero_history_replay_and_raw_call_remains_immutable(
    setup, monkeypatch
):
    app, client, original, url = setup
    zero = ok(client.get(url))
    assert zero == ok(client.get(url + "?revision=0"))
    assert zero["revision"] == 0 and zero["call_id"] == original["id"]
    assert [s["turn"] for s in zero["segments"]] == [1, 2, 2, 3]
    assert all(
        s["intent"] == "" and s["tags"] == [] and s["related_turns"] == []
        for s in zero["segments"]
    )
    assert [h["revision"] for h in zero["history"]] == [0]
    body = edited(zero)
    seen = []
    from fdg import voice_quality

    original_index = voice_quality.index_labels

    def index(db, u, call_id, labels):
        seen.append((call_id, labels["revision"]))
        return original_index(db, u, call_id, labels)

    monkeypatch.setattr(voice_quality, "index_labels", index)
    first = ok(client.post(url, json=body))
    assert first["revision"] == 1 and first["segments"] == body["segments"]
    assert first["note"] == body["note"] and first["tags"] == body["tags"]
    assert ok(client.post(url, json=body)) == first
    assert client.post(url, json={**body, "note": "新内容"}).status_code == 409
    assert (
        client.post(url, json={**body, "operation": "new-label-key"}).status_code == 409
    )
    second = ok(
        client.post(
            url, json=edited(first, operation="edit-label-002", note="二次核对")
        )
    )
    assert [h["revision"] for h in second["history"]] == [2, 1, 0]
    assert ok(client.get(url)) == second
    assert ok(client.get(url + "?revision=1"))["note"] == first["note"]
    assert ok(client.get(url + "?revision=0"))["segments"] == zero["segments"]
    assert ok(client.get(url.removesuffix("/labels"))) == original
    assert ok(client.post(url, json=body))["revision"] == 1
    assert seen == [(original["id"], 1), (original["id"], 2)]
    assert client.get(url + "?revision=-1").status_code == 422
    assert client.get(url + "?revision=5").status_code == 404
    with app.state.connect() as db:
        events = db.execute(
            """SELECT detail FROM events WHERE tenant='jc' AND action='voice.labels.save' AND resource=?""",
            (original["id"],),
        ).fetchall()
        assert len(events) == 2 and all("退换货" not in row[0] for row in events)


def test_boundaries_labels_turns_and_cross_turn_references(setup):
    _, client, _, url = setup
    data = ok(client.get(url))
    for position, change in [
        (0, {"end_ms": 0}),
        (0, {"start_ms": False}),
        (0, {"turn": 2}),
        (0, {"speaker": "other"}),
        (1, {"text": "   "}),
        (1, {"intent": "x" * 81}),
        (1, {"tags": ["物流", " 物流 "]}),
        (1, {"tags": ["x" * 41]}),
        (1, {"related_turns": [2]}),
        (1, {"related_turns": [3]}),
        (2, {"turn": 1}),
        (2, {"intent": "修改地址"}),
        (2, {"start_ms": 700}),
        (2, {"start_ms": 350}),
        (3, {"related_turns": [1, 1]}),
        (3, {"related_turns": [0]}),
        (3, {"turn": 4}),
        (3, {"end_ms": 6001}),
        (3, {"text": "x" * 4001}),
    ]:
        body = edited(data)
        body["segments"][position].update(change)
        assert client.post(url, json=body).status_code == 422, change
    for args in [
        {"previous": False},
        {"operation": "short"},
        {"tags": ["tag", "tag"]},
        {"note": "x" * 2001},
        {"segments": []},
        {"segments": data["segments"][:1]},
        {"segments": [{**data["segments"][1], "text": "测" * 4000}] * 21},
    ]:
        assert client.post(url, json=edited(data, **args)).status_code == 422
    assert ok(client.get(url)) == data
    body = edited(data)
    body["segments"][0]["end_ms"] = 600
    assert ok(client.post(url, json=body))["segments"] == body["segments"]


def test_recheck_visibility_on_replay_and_direct_reads(setup):
    app, client, raw, url = setup
    body = edited(ok(client.get(url)), note="联系 13812345678")
    body["segments"][2]["text"] = "发到 test@example.com"
    saved = ok(client.post(url, json=body))
    assert "13812345678" not in str(saved) and "test@example.com" not in str(saved)
    for other, status in (
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ):
        assert other.get(url).status_code == status
        assert other.post(url, json=body).status_code == status
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                    WHERE tenant='jc' AND id=?""",
            (raw["sample_id"],),
        )
    assert client.get(url).status_code == 404
    assert client.get(url + "?revision=0").status_code == 404
    assert client.post(url, json=body).status_code == 404


def test_index_failure_rolls_back_and_concurrent_saves_do_not_overwrite(
    setup, monkeypatch
):
    app, client, _, url = setup
    data = ok(client.get(url))
    body = edited(data)

    def failed_index(*_):
        raise RuntimeError("index failure")

    with monkeypatch.context() as scope:
        scope.setattr("fdg.voice_quality.index_labels", failed_index)
        with pytest.raises(RuntimeError, match="index failure"):
            client.post(url, json=body)
    assert ok(client.get(url)) == data
    other = client_for(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(
                peer.post, url, json={**body, "operation": f"concurrent-save-{i}"}
            )
            for i, peer in enumerate((client, other))
        ]
        assert sorted(f.result().status_code for f in futures) == [200, 409]
    assert ok(client.get(url))["revision"] == 1
