"""Pre-import ASR must neither assign speakers nor persist any input or output."""

import json
import sys
from io import BytesIO
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fdg import voice_asr as asr
from tests.support import client_for, fresh_app
from tests.test_voice_calls import encoded, ok, recording
from tests.test_voice_cycles import project


@pytest.fixture
def draft():
    app = fresh_app()
    try:
        client = client_for(app)
        doc = project(client)
        endpoint = (
            f"/api/voice/projects/{doc['project_id']}/contracts/1/transcribe-draft"
        )
        body = {
            "audio_authorized": True,
            "audio_wav": encoded(recording()),
            "duration_ms": 6000,
        }
        yield app, client, endpoint, body
    finally:
        app.state.tmpdir.cleanup()


def test_preview_never_stores_audio_or_invents_speakers_and_only_returns_clean_text(
    draft, monkeypatch
):
    app, c, url, body = draft

    def counts():
        with app.state.connect() as db:
            return [
                db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
                for table in (
                    "samples",
                    "events",
                    "voice_calls",
                    "voice_index",
                    "voice_recordings",
                    "voice_labels",
                )
            ]

    before = counts()

    def run(audio, *, draft):
        assert draft and audio == recording()
        with app.state.connect(write=True) as db:
            assert db.execute("SELECT count(*) FROM voice_calls").fetchone()[0] == 0
        return [
            {"start_ms": 120, "end_ms": 1200, "text": "请查单号"},
            {
                "start_ms": 2600,
                "end_ms": 6020,
                "text": "请联系 13812345678",
                "speaker": "agent",
            },
        ], "offline"

    monkeypatch.setattr(asr._engine, "run", run)
    response = c.post(url, json=body)
    assert ok(response) == {
        "model": "offline",
        "segments": [
            {"start_ms": 120, "end_ms": 1200, "text": "请查单号"},
            {"start_ms": 2600, "end_ms": 6000, "text": "请联系 [号码已隐藏]"},
        ],
    }
    assert response.headers["cache-control"] == "no-store"
    assert counts() == before


def test_draft_auth_contract_and_pcm_validation_precede_inference(draft, monkeypatch):
    app, c, url, body = draft
    monkeypatch.setattr(
        asr._engine,
        "run",
        lambda *_args, **_kwargs: pytest.fail("unauthorized inference"),
    )
    for other, status in [
        (TestClient(app), 401),
        (client_for(app, "admin"), 403),
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        assert other.post(url, json=body).status_code == status
    assert c.post(url, headers={"X-CSRF-Token": "bad"}, json=body).status_code == 403
    assert c.post(url, headers={"X-Tenant": "hl"}, json=body).status_code == 409
    assert c.post(url.replace("/1/", "/2/"), json=body).status_code == 404
    assert c.post(url, json=body | {"audio_authorized": False}).status_code == 403
    for change in [
        {"duration_ms": 300001},
        {"duration_ms": 5000},
        {"audio_wav": "not-a-wav"},
        {"audio_wav": encoded(recording(width=1))},
        {"audio_authorized": 1},
        {"audio_wav": ""},
        {"speaker": "agent"},
        {"tenant": "hl"},
    ]:
        assert c.post(url, json=body | change).status_code == 422, change


def test_draft_rechecks_authorization_before_delivering_cached_model_result(
    draft, monkeypatch
):
    app, c, url, body = draft

    def revoke(_, *, draft):
        with app.state.connect(write=True) as db:
            db.execute("DELETE FROM sessions WHERE tenant='jc'")
        return [{"start_ms": 10, "end_ms": 40, "text": "不应返回的内容"}], "local"

    monkeypatch.setattr(asr._engine, "run", revoke)
    denied = c.post(url, json=body)
    assert denied.status_code == 401 and "不应返回的内容" not in denied.text


def test_draft_without_model_busy_worker_or_speech_supports_manual_fallback(
    draft, monkeypatch, tmp_path
):
    _, c, url, body = draft
    engine = asr.LocalASR()
    monkeypatch.setattr(asr, "_engine", engine)
    monkeypatch.setenv("FDG_ASR_MODEL_DIR", str(tmp_path))
    assert c.post(url, json=body).status_code == 503
    with engine.lock:
        assert c.post(url, json=body).status_code == 429
    monkeypatch.setattr(engine, "run", lambda *_args, **_kwargs: ([], "local"))
    empty = c.post(url, json=body)
    assert empty.status_code == 422 and "手动" in empty.text


def test_vad_timebase_and_pipe_discriminate_unsaved_drafts_from_saved_clips(
    monkeypatch, capsys
):
    pcm = recording()
    packet = (asr.DRAFT_FLAG | len(pcm)).to_bytes(4, "little") + pcm
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(packet)))

    def decode(file, sampling_rate):
        assert file.read() == pcm and sampling_rate == 16000
        return range(96000)

    def detect(samples, **kwargs):
        assert len(samples) == 96000 and kwargs["max_speech_duration_s"] <= 30
        return [{"start": 1600, "end": 16000}, {"start": 48000, "end": 80000}]

    def infer(samples, **kwargs):
        assert not kwargs["condition_on_previous_text"]
        return [SimpleNamespace(text=f"片段{samples.start}")], None

    monkeypatch.setitem(
        sys.modules,
        "faster_whisper",
        SimpleNamespace(
            WhisperModel=lambda *_args, **_kwargs: SimpleNamespace(transcribe=infer)
        ),
    )
    monkeypatch.setitem(
        sys.modules, "faster_whisper.audio", SimpleNamespace(decode_audio=decode)
    )
    monkeypatch.setitem(
        sys.modules, "faster_whisper.vad", SimpleNamespace(get_speech_timestamps=detect)
    )
    asr._worker("/approved/local/model")
    assert json.loads(capsys.readouterr().out) == [
        {"start_ms": 100, "end_ms": 1000, "text": "片段1600"},
        {"start_ms": 3000, "end_ms": 5000, "text": "片段48000"},
    ]
