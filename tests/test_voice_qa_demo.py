"""The QA demo is independently repeatable and its evidence is fully synthetic."""

import wave
from array import array
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from fdg import voice_qa_demo
from tests.support import client_for, fresh_app
from tests.test_voice_contract import DEMO, PROJECTS, ok, path
from tests.test_voice_cycles import call, project
from tests.test_voice_quality import edit, save

QA = DEMO + "/qa"
CALLS = "/api/voice/calls/"


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def examples(client, doc):
    listing = ok(client.get(path(doc) + "/calls"))
    assert listing["total"] == 8
    return {int(row["external_id"][-2:]): row for row in listing["items"]}


@pytest.mark.parametrize("qa_first", [True, False])
def test_qa_and_service_contracts_are_independent_and_idempotent(setup, qa_first):
    app, client = setup
    if not qa_first:
        ok(client.post(DEMO, json={}))
    peer = client_for(app)
    with ThreadPoolExecutor(max_workers=2) as workers:
        qa, second = workers.map(lambda c: ok(c.post(QA, json={})), (client, peer))
    assert qa == second and qa["demo"] and qa["version"] == 1
    assert qa["demo_kind"] == "qa"
    assert qa["name"] == "智能质检 · 通话服务质量"
    assert qa["contract_no"] == "DEMO-QA-2026" and "模拟" in qa["clause"]
    assert qa["start_date"] == "2026-01-01" and qa["end_date"] == "2026-12-31"
    service = ok(client.post(DEMO, json={}))
    assert (
        service["contract_no"] == "DEMO-CS-2026"
        and service["demo_kind"] == "service"
        and service["project_id"] != qa["project_id"]
    )
    assert (
        ok(client.post(QA, json={})) == qa and ok(client.post(DEMO, json={})) == service
    )
    assert len(ok(client.get(PROJECTS))["items"]) == 2
    assert ok(client.get(path(service)))["report"]["total"] == 6
    assert len(examples(client, qa)) == 8


def test_opening_new_demos_preserves_legacy_evidence_and_manual_reviews(setup):
    app, client = setup
    old = project(client, name="历史演示", contract_no="DEMO-VOICE-2026")
    original = call(client, old, "historical-example", resolved=None)
    # Historical contracts carried the demo flag without a demo_kind.
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE voice_contracts SET payload=json_set(payload,'$.demo',json('true'))
               WHERE tenant='jc' AND project_id=? AND version=1""",
            (old["project_id"],),
        )
    before = ok(client.get(path(old)))
    service = ok(client.post(DEMO, json={}))
    qa = ok(client.post(QA, json={}))
    assert len({doc["project_id"] for doc in (old, service, qa)}) == 3
    row = examples(client, qa)[8]
    review = edit(client, row)
    review["segments"][2].update(intent="进度查询", related_turns=[1])
    saved = save(client, row, review)
    assert ok(client.post(QA, json={})) == qa
    assert ok(client.get(CALLS + row["id"] + "/labels")) == saved
    after = ok(client.get(path(old)))
    assert (
        after["contract"] == before["contract"] and after["report"] == before["report"]
    )
    assert ok(client.get(CALLS + original["id"])) == original


def test_full_and_io_share_quality_thresholds_but_no_business_receipts_or_cross_access(
    setup,
):
    app, client = setup
    io = client_for(app, "fde", "hl")
    for who, other in ((client, io), (io, client)):
        qa = ok(who.post(QA, json={}))
        report = ok(who.get(path(qa)))["report"]
        assert other.get(path(qa)).status_code == 404
        main = report["north_star"]
        assert (
            main["key"],
            main["threshold"],
            main["known"],
            main["total"],
            main["value"],
        ) == ("response_p95_ms", 1500, 7, 8, 4200)
        assert main["status"] == report["verdict"] == "fail"
        assert {
            m["key"]: (m["value"], m["threshold"], m["known"]) for m in report["guards"]
        } == {"silence_p95_ms": (4200, 3000, 8), "interruption_rate": (12.5, 10, 8)}
        items = examples(who, qa)
        assert {n for n, row in items.items() if row["revision"]} == {1, 3, 5, 7}
        assert {n for n, row in items.items() if row["risks"]} == {4, 5, 6, 7, 8}
        assert {n for n, row in items.items() if row["transferred"]} == {3, 6}
        for n, item in items.items():
            raw = ok(who.get(CALLS + item["id"]))
            assert (
                raw["title"].startswith("模拟 · ")
                and raw["external_id"] == f"DEMO-QA-{n:02}"
            )
            assert raw["resolved"] is None and raw["receipt"] == ""
            labels = ok(who.get(CALLS + item["id"] + "/labels"))
            if item["revision"]:
                assert labels["revision"] == 1 and "模拟复核" in labels["tags"]
                assert "模拟" in labels["note"] and labels["segments"][0]["intent"]
            else:
                assert labels["revision"] == 0 and labels["tags"] == []
        assert other.get(CALLS + items[8]["id"] + "/audio").status_code == 404


def test_quality_distinguishes_late_followup_overlap_no_reply_and_first_response_boundary(
    setup,
):
    _, c = setup
    doc = ok(c.post(QA, json={}))
    items = examples(c, doc)
    # A reviewer should learn the verdict from evidence, never a prelabelled title.
    assert [items[n]["title"] for n in range(1, 9)] == [
        "模拟 · 订单进度查询",
        "模拟 · 退款到账时间",
        "模拟 · 转人工服务请求",
        "模拟 · 电子发票补开",
        "模拟 · 回电服务投诉",
        "模拟 · 退款投诉转接",
        "模拟 · 退款进度跟进",
        "模拟 · 发货进度查询 · 多轮追问",
    ]
    assert "费用咨询" in items[4]["intents"]

    def report(n):
        return ok(c.get(CALLS + items[n]["id"] + "/quality"))

    assert items[1]["response_ms"] == 620 and items[1]["signal"] == "ok"
    assert items[2]["response_ms"] == 1500 and items[2]["signal"] == "ok"
    assert items[4]["response_ms"] is None and items[4]["signal"] == "unknown"
    assert "未见坐席回复" in report(4)["turns"][0]["flags"]
    assert items[5]["signal"] == "miss" and report(5)["gaps"] == []
    assert items[6]["interruptions"] == 1 and items[6]["response_ms"] == 0
    assert report(6)["overlaps"] == [{"start_ms": 3317, "end_ms": 3797, "turn": 1}]
    assert report(7)["gaps"] == [
        {"start_ms": 2738, "end_ms": 6938, "duration_ms": 4200}
    ]
    assert items[8]["signal"] == "ok"
    first, second = report(8)["turns"]
    assert first["response_ms"] == 720 and not first["flags"]
    assert second["response_ms"] == 2300 and "响应超时" in second["flags"]


def test_synthesized_recordings_have_aligned_pcm_speech_and_exact_quiet_gaps(setup):
    _, c = setup
    rows = examples(c, ok(c.post(QA, json={})))
    assert {n for n, data in rows.items() if data["audio_available"]} == {1, 6, 7, 8}
    for n in (1, 6, 7, 8):
        url = CALLS + rows[n]["id"]
        call = ok(c.get(url))
        audio = c.get(url + "/audio")
        assert audio.status_code == 200 and audio.headers["cache-control"] == "no-store"
        with wave.open(BytesIO(audio.content), "rb") as wav:
            assert (wav.getsampwidth(), wav.getframerate(), wav.getnchannels()) == (
                2,
                16000,
                1,
            )
            assert wav.getnframes() == 16 * call["duration_ms"]
            pcm = array("h", wav.readframes(wav.getnframes()))
        previous = 0
        for part in call["segments"]:
            a, b = 16 * part["start_ms"], 16 * part["end_ms"]
            assert not any(pcm[previous:a])
            assert max(map(abs, pcm[a:b])) >= 10000
            assert any(pcm[a : a + 1600]) and any(pcm[b - 1600 : b])
            previous = max(b, previous)
        assert not any(pcm[previous:])


def test_missing_asset_rolls_back_and_unauthorized_users_cannot_seed(
    setup, monkeypatch, tmp_path
):
    app, client = setup
    for who, code in (
        (TestClient(app), 401),
        (client_for(app, "admin"), 403),
        (client_for(app, "expert1"), 403),
    ):
        assert who.post(QA, json={}).status_code == code
    assert client.post(QA, json={}, headers={"X-CSRF-Token": "bad"}).status_code == 403
    # Fail after one reviewed audio call and several text calls have been written.
    (tmp_path / "qa-normal.wav").write_bytes(
        (voice_qa_demo.ASSETS / "qa-normal.wav").read_bytes()
    )
    with monkeypatch.context() as m:
        m.setattr(voice_qa_demo, "ASSETS", tmp_path)
        assert client.post(QA, json={}).status_code == 503
    assert ok(client.get(PROJECTS))["items"] == []
    with app.state.connect() as db:
        for table in (
            "voice_calls",
            "voice_recordings",
            "voice_index",
            "voice_labels",
            "voice_assessment_samples",
        ):
            assert (
                db.execute(
                    f"SELECT count(*) FROM {table} WHERE tenant='jc'"
                ).fetchone()[0]
                == 0
            )
    assert len(examples(client, ok(client.post(QA, json={})))) == 8
