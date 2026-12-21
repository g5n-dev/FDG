"""The original preview and publish endpoints must evaluate in a real sandbox."""

import json
import os

import pytest

from fdg import replay_sandbox as sandbox
from fdg import voice_quality
from fdg.core import load
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project
from tests.test_voice_quality import (
    annotated,
    candidate,
    conflict,
    edit,
    replay,
    save,
    speech,
)


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as c:
            contract = project(c)
            yield (
                app,
                c,
                contract,
                cycles(contract).removesuffix("/cycles") + "/intents",
            )
    finally:
        app.state.tmpdir.cleanup()


def test_preview_and_publish_rebuild_indexes_in_separate_restricted_workers(
    scene, monkeypatch
):
    app, c, contract, url = scene
    raw = call(
        c,
        contract,
        "raw",
        segments=[
            speech(0, 100, "您好", "agent"),
            speech(150, 300, "报修进度"),
        ],
    )
    merged = call(
        c,
        contract,
        "edited",
        title="私有标题",
        receipt="私有业务凭证",
        segments=[
            speech(0, 100, "您好", "agent"),
            speech(200, 300, "原始文本"),
            speech(400, 500, "收到", "agent"),
            speech(550, 600, "还有发票"),
            speech(640, 660, "马上查", "agent"),
            speech(710, 900, "之前的事呢"),
        ],
    )
    body = edit(c, merged)
    body["segments"][1].update(text="我的报修进度", intent="报修", tags=["私有标签"])
    body["segments"][3].update(turn=2)
    body["segments"][4].update(turn=2)
    body["segments"][5].update(turn=3, related_turns=[2], intent="报修")
    save(c, merged, body)
    other = call(c, contract, "hidden", segments=[speech(0, 100, "只供留出验证")])
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (other["sample_id"],),
        )

    def forbid_in_process(*args, **kwargs):
        pytest.fail("preview/publish must not execute rule matching in the API process")

    pids = []
    exchange = sandbox._exchange

    def observe(proc, packet, monitor):
        assert packet[:1] == b"T" and proc.pid != os.getpid()
        pids.append(proc.pid)
        batch = json.loads(packet[1:])
        assert set(batch) == {"rules", "calls"}
        assert [item["id"] for item in batch["calls"]] == sorted(
            [raw["id"], merged["id"]]
        )
        for secret in (
            "私有标题",
            "私有业务凭证",
            "私有标签",
            "只供留出验证",
            "原始文本",
            "人工核对",
        ):
            assert secret.encode() not in packet
        data = exchange(proc, packet, monitor)
        assert "我的报修进度".encode() not in data
        return data

    monkeypatch.setattr(voice_quality, "_signals", forbid_in_process)
    monkeypatch.setattr(voice_quality, "_alternatives", forbid_in_process)
    monkeypatch.setattr(sandbox, "_exchange", observe)
    request = {
        "previous": 0,
        "rules": [
            {"intent": "报修", "keywords": ["报修"]},
            {"intent": "跟进", "keywords": ["进度"]},
            {"intent": "票据", "keywords": ["发票"]},
        ],
    }
    trial, publish = replay(c, url, request)
    assert [(change["id"], change["turn"]) for change in trial["changes"]] == sorted(
        [(raw["id"], 2), (merged["id"], 2), (merged["id"], 3)]
    )
    assert (trial["fixed"], trial["regressed"], trial["changed"]) == (2, 0, 3)
    assert len(pids) == 1
    assert ok(c.post(url + "/publish", json=publish)) == {"revision": 1}
    assert len(set(pids)) == 2
    # A previously committed idempotency key must not launch another replay.
    assert ok(c.post(url + "/publish", json=publish)) == {"revision": 1}
    assert len(pids) == 2
    with app.state.connect() as db:
        row = db.execute(
            """SELECT i.machine,i.followups,i.intents,a.alternatives FROM voice_index i
            JOIN voice_alternatives a ON i.tenant=a.tenant AND i.call_id=a.call_id
            WHERE i.tenant='jc' AND i.call_id=?""",
            (merged["id"],),
        ).fetchone()
        assert [load(value) for value in row] == [
            ["报修", "报修"],
            [[2, "票据"]],
            sorted(["报修", "票据"]),
            ["跟进"],
        ]
        assert [
            r[0]
            for r in db.execute("SELECT turn FROM voice_intent_fixes ORDER BY turn")
        ] == [2, 3]
        assert (
            db.execute(
                "SELECT rule_version FROM voice_index WHERE call_id=?", (other["id"],)
            ).fetchone()[0]
            == 0
        )


def test_late_batch_failure_cannot_partially_commit_or_consume_the_operation(
    scene, monkeypatch
):
    app, c, contract, url = scene
    for i in range(3):
        annotated(c, contract, f"source-{i}")
    initial = ok(c.get(url))
    monkeypatch.setattr(sandbox, "TRIAL_CALLS", 2)
    batches = []
    execute = sandbox._execute

    def interrupted(packet):
        batches.append([entry["id"] for entry in json.loads(packet[1:])["calls"]])
        if len(batches) == 4:
            raise sandbox.SandboxError(sandbox.EXPIRED)
        return execute(packet)

    monkeypatch.setattr(sandbox, "_execute", interrupted)
    trial, publish = replay(c, url, candidate())
    assert trial["fixed"] == 3
    failure = c.post(url + "/publish", json=publish)
    assert failure.status_code == 503 and failure.json()["detail"] == sandbox.EXPIRED
    assert list(map(len, batches)) == [2, 1, 2, 1]
    assert batches[:2] == batches[2:]
    assert ok(c.get(url)) == initial
    with app.state.connect() as db:
        for table in ("voice_rules", "voice_intent_fixes"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
        for table in ("voice_index", "voice_alternatives"):
            assert (
                db.execute(f"SELECT sum(rule_version) FROM {table}").fetchone()[0] == 0
            )
    assert ok(c.post(url + "/publish", json=publish)) == {"revision": 1}
    assert ok(c.get(url))["score"]["correct"] == 3


def test_no_policy_no_preview_or_suggestion_even_for_empty_contract(scene, monkeypatch):
    _, c, contract, url = scene
    monkeypatch.setattr(
        sandbox, "WORKER", sandbox.WORKER.with_name("missing-trial-worker.py")
    )
    denied = c.post(url + "/preview", json=candidate())
    assert denied.status_code == 503 and denied.json()["detail"] == sandbox.UNAVAILABLE
    conflict(c, contract, "conflict", "报修进度", "故障报修")
    denied = c.get(url + "/suggest", params={"intent": "故障报修"})
    assert denied.status_code == 503 and denied.json()["detail"] == sandbox.UNAVAILABLE
    assert ok(c.get(url))["revision"] == 0


def test_corrupt_indexes_or_invalid_snapshots_fail_closed(monkeypatch):
    calls = [{"id": "a", "duration_ms": 250, "segments": [speech(0, 100, "到哪了")]}]
    rules = candidate()["rules"]
    index = {
        "id": "a",
        "turns": [1],
        "predictions": ["配送进度"],
        "followups": [],
        "alternatives": [],
    }
    for broken in [
        [],
        [index, index],
        [{**index, "id": "b"}],
        [{**index, "turns": [2]}],
        [{**index, "predictions": []}],
        [{**index, "predictions": ["私有内容"]}],
        [{**index, "followups": [[2, "配送进度"]]}],
        [{**index, "alternatives": ["私有内容"]}],
        [{**index, "text": "私有内容"}],
    ]:
        monkeypatch.setattr(
            sandbox, "_execute", lambda _packet, rows=broken: json.dumps(rows).encode()
        )
        with pytest.raises(sandbox.SandboxError, match=sandbox.FAILED):
            sandbox.trial_batch(rules, calls)
    for invalid in [calls * 2, [{**calls[0], "duration_ms": 10}]]:
        with pytest.raises(sandbox.SandboxError, match=sandbox.INVALID):
            sandbox.trial_batch(rules, invalid)
    monkeypatch.setattr(sandbox, "TRIAL_PARTS", 0)
    with pytest.raises(sandbox.SandboxError, match=sandbox.TOO_LARGE):
        sandbox.trial_batch(rules, calls)
