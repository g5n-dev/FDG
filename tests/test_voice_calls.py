"""Real, tenant-scoped call imports against a disposable workspace."""

import json
import struct
import wave
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from fdg.main import create_app
from tests.support import client_for, fresh_app

URL = "/api/voice/calls"


def ok(response):
    assert response.status_code == 200, response.text[:500]
    return response.json()


def project(client):
    return ok(client.post("/api/voice/projects/demo", json={}))


def segment(speaker, start, end, text="需要核实物流"):
    return {"speaker": speaker, "start_ms": start, "end_ms": end, "text": text}


def payload(contract, **override):
    return {
        "project_id": contract["project_id"],
        "contract_version": contract["version"],
        "external_id": "voice-ext-xyz",
        "title": "物流咨询",
        "started_at": "2026-05-12T08:00:00+08:00",
        "duration_ms": 6000,
        "segments": [
            segment("agent", 3500, 5000, "请稍候，正在核对。"),
            segment("customer", 2800, 4200),
            segment("agent", 50, 300, "您好。"),
            segment("customer", 500, 1200, "物流到哪里了？"),
            segment("agent", 1900, 2600, "请提供单号。"),
        ],
        "resolved": None,
        "transferred": False,
        "receipt": "",
        **override,
    }


def recording(*, hz=8000, channels=1, width=2, ms=6000):
    data = BytesIO()
    with wave.open(data, "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(width)
        out.setframerate(hz)
        out.writeframes(b"\x01" * (hz * ms // 1000 * width * channels))
    return data.getvalue()


def encoded(data):
    return b64encode(data).decode("ascii")


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        client = client_for(app)
        yield app, client, project(client)
    finally:
        app.state.tmpdir.cleanup()


def test_transcript_metrics_are_derived_and_visible_in_the_linked_sample(setup):
    _, c, contract = setup
    body = payload(contract, resolved=False, receipt="工单 R-120 已退回")
    data = ok(c.post(URL, json=body))
    assert data["started_at"] == "2026-05-12T00:00:00+00:00"
    assert data["resolved"] is False and data["transferred"] is False
    assert data["receipt"] == body["receipt"]
    assert data["response_ms"] == 700 and data["silence_ms"] == 1000
    assert data["interruptions"] == 1
    assert [s["start_ms"] for s in data["segments"]] == [50, 500, 1900, 2800, 3500]
    assert data["audio_available"] is False
    path = f"{URL}/{data['id']}"
    assert ok(c.get(path)) == data
    assert c.get(path + "/audio").status_code == 404
    sample = ok(c.get("/api/samples/" + data["sample_id"]))["sample"]
    assert sample["title"] == "物流咨询"
    assert sample["meta"]["status"] == "UNKNOWN" and sample["meta"]["eligible"] is False
    assert sample["outputs"] == [] and sample["trace"] == {}
    assert "工单 R-120" not in json.dumps(sample, ensure_ascii=False)
    assert [m["role"] for m in sample["chat"]] == [
        "assistant",
        "user",
        "assistant",
        "user",
        "assistant",
    ]
    assert ok(
        c.post(
            "/api/cases",
            json={
                "sample_id": sample["id"],
                "title": "物流复查",
                "reason": "需要核对单号",
            },
        )
    )["id"]
    plan = ok(
        c.post(
            "/api/reviews/preview",
            json={
                "title": "咨询意图",
                "kind": "label",
                "samples": [sample["id"]],
                "experts": ["expert1", "expert2"],
            },
        )
    )
    form = plan["items"][0]["form"]
    assert form["messages"][-1]["text"] == "需要核实物流"
    assert "正在核对" not in json.dumps(form, ensure_ascii=False)


@pytest.mark.parametrize(
    "segments,expected",
    [
        ([segment("customer", 700, 2000)], (None, 4000, 0)),
        ([segment("customer", 3000, 4000), segment("agent", 3500, 5700)], (0, 3000, 1)),
        (
            [
                segment("agent", 0, 500),
                segment("customer", 0, 1800),
                segment("agent", 1800, 2400),
            ],
            (0, 3600, 0),
        ),
        (
            [
                segment("customer", 0, 5500),
                segment("agent", 1000, 2000),
                segment("agent", 2400, 2700),
            ],
            (0, 500, 2),
        ),
    ],
)
def test_voice_metrics_use_union_of_speech_and_strict_start_boundaries(
    setup, segments, expected
):
    _, c, contract = setup
    r = ok(c.post(URL, json=payload(contract, segments=segments)))
    assert (r["response_ms"], r["silence_ms"], r["interruptions"]) == expected


def test_real_audio_requires_explicit_permission_per_tenant_and_survives_restart(setup):
    app, c, contract = setup
    raw = recording(channels=2, hz=16000)
    body = payload(contract, audio_wav=encoded(raw))
    assert c.post(URL, json=body).status_code == 403
    body["audio_authorized"] = True
    data = ok(c.post(URL, json=body))
    path = f"{URL}/{data['id']}"
    assert data["audio_available"] is True and "audio_wav" not in data
    assert "fingerprint" not in data
    assert ok(c.get(path)) == data
    audio = c.get(path + "/audio")
    assert audio.status_code == 200 and audio.content == raw
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.headers["cache-control"] == "no-store"
    assert audio.headers["x-fdg-view"] == ok(c.get("/api/session"))["view"]
    for client, expected in [
        (TestClient(app), 401),
        (client_for(app, "expert1"), 403),
        (client_for(app, "admin"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        for endpoint in (path, path + "/audio"):
            denied = client.get(endpoint)
            assert denied.status_code == expected
            assert (
                "物流" not in denied.text
                and denied.headers["cache-control"] == "no-store"
            )
    assert c.get(path + "/audio", headers={"X-Tenant": "hl"}).status_code == 409
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    reload = client_for(restarted)
    assert ok(reload.get(path)) == data and reload.get(path + "/audio").content == raw
    assert reload.post("/api/logout").status_code == 200
    assert reload.get(path + "/audio").status_code == 401


def test_input_order_timezone_aliases_and_simultaneous_retries_are_idempotent(setup):
    app, c, contract = setup
    body = payload(contract)
    other = client_for(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(lambda client: ok(client.post(URL, json=body)), (c, other))
        )
    assert results[0] == results[1]
    same = {
        **body,
        "started_at": "2026-05-12T00:00:00Z",
        "segments": list(reversed(body["segments"])),
    }
    assert ok(c.post(URL, json=same)) == results[0]
    assert c.post(URL, json={**body, "title": "不同内容"}).status_code == 409
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM voice_calls WHERE tenant='jc' AND external_id=?",
                (body["external_id"],),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM samples WHERE tenant='jc' AND title='物流咨询'"
            ).fetchone()[0]
            == 1
        )


def test_contract_calendar_uses_shanghai_boundaries_and_io_has_no_resolution(setup):
    app, c, contract = setup
    for idx, stamp in enumerate(("2025-12-31T16:00:00Z", "2026-12-31T15:59:59Z")):
        ok(
            c.post(
                URL, json=payload(contract, external_id=f"year-{idx}", started_at=stamp)
            )
        )
    for stamp in (
        "2025-12-31T15:59:59Z",
        "2026-12-31T16:00:00Z",
        "2026-04-20T12:00:00",
    ):
        assert c.post(URL, json=payload(contract, started_at=stamp)).status_code == 422
    limited = client_for(app, "fde", "hl")
    assert limited.post(URL, json=payload(contract)).status_code == 404
    own = project(limited)
    for change in ({"resolved": True, "receipt": "签单 R-2"}, {"receipt": "签单 R-2"}):
        assert limited.post(URL, json=payload(own, **change)).status_code == 403
    data = ok(limited.post(URL, json=payload(own, transferred=True)))
    assert (
        data["resolved"] is None and data["transferred"] is True and not data["receipt"]
    )
    assert c.get(URL + "/" + data["id"]).status_code == 404


def test_invalid_call_inputs_are_rejected_before_writing_records(setup):
    app, c, contract = setup
    before = len(ok(c.get("/api/samples")))
    for change in [
        {"resolved": True},
        {"resolved": False, "receipt": " "},
        {"resolved": True, "receipt": "无"},
        {"transferred": 1},
        {"duration_ms": True},
        {"duration_ms": 100},
        {"segments": []},
        {"segments": [segment("agent", 0, 90)]},
        {"segments": [segment("customer", 0, 90, "  ")]},
        {"segments": [segment("customer", 90, 90)]},
        {"segments": [segment("customer", 0, 100), segment("customer", 99, 210)]},
        {"segments": [segment("customer", 0, 100), segment("other", 100, 200)]},
        {"tenant": "hl"},
        {"response_ms": 23},
        {"audio_authorized": "false"},
        {"contract_version": 0},
    ]:
        assert c.post(URL, json=payload(contract, **change)).status_code == 422, change
    assert client_for(app, "admin").post(URL, json=payload(contract)).status_code == 403
    assert (
        c.post(
            URL, json=payload(contract), headers={"X-CSRF-Token": "wrong"}
        ).status_code
        == 403
    )
    assert len(ok(c.get("/api/samples"))) == before


def test_reject_malformed_audio_streams_and_strip_untrusted_metadata(setup):
    _, c, contract = setup
    raw = recording()
    for encoded_audio in (
        "not base64!",
        "data:audio/wav;base64," + encoded(raw),
        encoded(b"RIFF"),
        encoded(raw[:-1]),
        encoded(raw[:20] + b"\x03\x00" + raw[22:]),
        encoded(raw[:28] + struct.pack("<I", 123) + raw[32:]),
        encoded(recording(width=1)),
        encoded(recording(hz=6000)),
        encoded(recording(ms=5900)),
        encoded(raw[:40] + struct.pack("<I", len(raw) + 9) + raw[44:]),
    ):
        assert (
            c.post(
                URL,
                json=payload(contract, audio_wav=encoded_audio, audio_authorized=True),
            ).status_code
            == 422
        )
    chunk = b"JUNK" + struct.pack("<I", 8) + b"metadata"
    with_extra = (
        raw[:4] + struct.pack("<I", len(raw) - 8 + len(chunk)) + raw[8:] + chunk
    )
    call = ok(
        c.post(
            URL,
            json=payload(
                contract, audio_wav=encoded(with_extra), audio_authorized=True
            ),
        )
    )
    assert c.get(URL + "/" + call["id"] + "/audio").content == raw


def test_holdout_sibling_revokes_call_audio_and_idempotent_retrieval(setup):
    app, c, contract = setup
    body = payload(contract, audio_authorized=True, audio_wav=encoded(recording()))
    item = ok(c.post(URL, json=body))
    path = URL + "/" + item["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO samples SELECT tenant,'shadow',title,turns,score,uncertainty,tags,chat,outputs,trace,
          json_set(meta,'$.holdout',1),revision,created_at FROM samples WHERE tenant='jc' AND id=?""",
            (item["sample_id"],),
        )
    assert c.get(path).status_code == 404 and c.get(path + "/audio").status_code == 404
    assert c.post(URL, json=body).status_code == 404
    assert c.post(URL, json={**body, "title": "不应提示重复"}).status_code == 404


def test_pcm_extensible_is_canonicalized_and_foreign_subtypes_and_oversize_are_rejected(
    setup,
):
    _, client, contract = setup
    raw = recording(channels=2, hz=16000)
    pcm_guid = bytes.fromhex("0100000000001000800000aa00389b71")
    fmt = (
        struct.pack("<H", 0xFFFE)
        + raw[22:36]
        + struct.pack("<HHI", 22, 16, 3)
        + pcm_guid
    )
    chunks = raw[8:16] + struct.pack("<I", len(fmt)) + fmt + raw[36:]
    extended = b"RIFF" + struct.pack("<I", len(chunks)) + chunks

    def send(data, **changes):
        return client.post(
            URL,
            json=payload(
                contract, audio_authorized=True, audio_wav=encoded(data), **changes
            ),
        )

    assert send(extended.replace(pcm_guid, b"\x03" + pcm_guid[1:])).status_code == 422
    assert send(raw, duration_ms=300001).status_code == 422
    assert send(b"\0" * (8 * 1024 * 1024 + 1)).status_code == 413
    item = ok(send(extended))
    assert client.get(URL + "/" + item["id"] + "/audio").content == raw
    assert send(extended[:-1] + b"\x02").status_code == 409


def test_downstream_index_failure_cannot_commit_a_partial_sample_or_audio(
    setup, monkeypatch
):
    from fdg import voice_quality

    app, client, contract = setup
    body = payload(contract, audio_authorized=True, audio_wav=encoded(recording()))

    def counts():
        with app.state.connect() as db:
            return [
                db.execute(
                    f"SELECT count(*) FROM {table} WHERE tenant='jc'"
                ).fetchone()[0]
                for table in (
                    "voice_calls",
                    "voice_recordings",
                    "samples",
                    "events",
                    "voice_index",
                )
            ]

    before = counts()

    def fail(*args):
        raise RuntimeError("index unavailable")

    with monkeypatch.context() as context:
        context.setattr(voice_quality, "index_labels", fail)
        with pytest.raises(RuntimeError, match="index unavailable"):
            client.post(URL, json=body)
    assert counts() == before
    item = ok(client.post(URL, json=body))
    assert item["audio_available"] and item["sample_id"]
    assert counts() == [n + 1 for n in before]
