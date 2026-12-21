"""Exercise local-ASR boundaries without any optional packages or model on CI."""

import sys
import wave
from io import BytesIO

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from fdg import voice_asr as asr
from tests.support import client_for, fresh_app
from tests.test_voice_calls import URL, encoded, ok, payload, project, recording


@pytest.fixture
def clip():
    app = fresh_app()
    try:
        client = client_for(app)
        body = payload(
            project(client),
            audio_authorized=True,
            audio_wav=encoded(recording(hz=16000, channels=2)),
        )
        item = ok(client.post(URL, json=body))
        yield app, client, URL + "/" + item["id"], item
    finally:
        app.state.tmpdir.cleanup()


def test_only_selected_pcm_is_transcribed_without_write_lock_or_label_edits(
    clip, monkeypatch
):
    app, client, path, initial = clip
    labels = ok(client.get(path + "/labels"))

    def infer(audio):
        with wave.open(BytesIO(audio), "rb") as wav:
            assert wav.getnchannels() == 2 and wav.getframerate() == 16000
            assert wav.getnframes() == 16000 * 1750 // 1000
        # Concurrent work can acquire an immediate write transaction, even on POST.
        with app.state.connect(write=True) as db:
            assert db.execute("SELECT count(*) FROM voice_calls").fetchone()[0] > 0
        return "联系 13812345678 或 fde@example.com。", "test-local"

    monkeypatch.setattr(asr._engine, "run", infer)
    response = client.post(
        path + "/transcribe", json={"start_ms": 1250, "end_ms": 3000}
    )
    assert ok(response) == {
        "text": "联系 [号码已隐藏] 或 [邮箱已隐藏]。",
        "model": "test-local",
    }
    assert response.headers["cache-control"] == "no-store"
    assert ok(client.get(path + "/labels")) == labels
    assert ok(client.get(path)) == initial


def test_asr_rechecks_recording_authorization_after_inference(clip, monkeypatch):
    app, client, path, item = clip

    def infer(_):
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE voice_recordings SET authorized=0 WHERE tenant='jc' AND call_id=?",
                (item["id"],),
            )
        return "不允许泄露的建议", "model"

    monkeypatch.setattr(asr._engine, "run", infer)
    response = client.post(path + "/transcribe", json={"start_ms": 250, "end_ms": 1800})
    assert response.status_code == 404 and "建议" not in response.text
    assert client.get(path + "/audio").status_code == 404


def test_authentication_tenant_csrf_and_range_are_required_even_if_model_is_absent(
    clip, monkeypatch
):
    app, c, path, _ = clip
    endpoint = path + "/transcribe"
    monkeypatch.setattr(
        asr._engine, "run", lambda _: pytest.fail("must authorize before inference")
    )
    valid = {"start_ms": 0, "end_ms": 6000}
    for who, code in [
        (TestClient(app), 401),
        (client_for(app, "admin"), 403),
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        assert who.post(endpoint, json=valid).status_code == code
    assert (
        c.post(endpoint, json=valid, headers={"X-CSRF-Token": "bad"}).status_code == 403
    )
    assert c.post(endpoint, json=valid, headers={"X-Tenant": "hl"}).status_code == 409
    no_audio = ok(c.post(URL, json=payload(project(c), external_id="no-recording")))
    assert (
        c.post(URL + "/" + no_audio["id"] + "/transcribe", json=valid).status_code
        == 404
    )
    for change in [
        {"start_ms": -1},
        {"start_ms": True},
        {"end_ms": "3000"},
        {"end_ms": 6001},
        {"start_ms": 3000, "end_ms": 3000},
        {"model": "remote"},
        {"start_ms": 5600, "end_ms": 5400},
    ]:
        assert c.post(endpoint, json=valid | change).status_code == 422, change


def test_asr_enforces_thirty_seconds_and_reports_no_speech(clip, monkeypatch):
    _, c, _, _ = clip
    data = payload(
        project(c),
        external_id="long",
        duration_ms=32000,
        audio_authorized=True,
        audio_wav=encoded(recording(ms=32000)),
    )
    url = URL + "/" + ok(c.post(URL, json=data))["id"] + "/transcribe"
    count = []

    def infer(audio):
        count.append(len(audio))
        return "", "model"

    monkeypatch.setattr(asr._engine, "run", infer)
    assert c.post(url, json={"start_ms": 100, "end_ms": 30101}).status_code == 422
    result = c.post(url, json={"start_ms": 100, "end_ms": 30100})
    assert result.status_code == 422 and "语音" in result.text
    assert count == [44 + 30 * 8000 * 2]


def test_incomplete_model_and_missing_interpreter_offer_manual_fallback(
    clip, monkeypatch, tmp_path
):
    _, c, path, _ = clip
    monkeypatch.setattr(asr, "_engine", asr.LocalASR())
    monkeypatch.setenv("FDG_ASR_PYTHON", sys.executable)
    monkeypatch.setenv("FDG_ASR_MODEL_DIR", str(tmp_path))
    for incomplete in (True, False):
        if not incomplete:
            for name in (
                "config.json",
                "model.bin",
                "tokenizer.json",
                "vocabulary.txt",
            ):
                (tmp_path / name).write_text("not a model")
            monkeypatch.setenv("FDG_ASR_PYTHON", str(tmp_path / "missing"))
        response = c.post(path + "/transcribe", json={"start_ms": 600, "end_ms": 1400})
        assert response.status_code == 503 and "手动" in response.text
        assert str(tmp_path) not in response.text


def test_worker_reuses_model_times_out_and_recovers(monkeypatch):
    # The stub reads the same length-prefixed local pipe, with no optional imports.
    fake_worker = """
import json, sys, time, os
assert os.environ["HF_HUB_OFFLINE"]=="1"
i=0
while size := sys.stdin.buffer.read(4):
    data=sys.stdin.buffer.read(int.from_bytes(size, "little"))
    i+=1
    if data==b"timeout": time.sleep(30)
    print(json.dumps(str(i)))
"""
    monkeypatch.setattr(
        asr,
        "_command",
        lambda: ([sys.executable, "-I", "-u", "-c", fake_worker], "mock"),
    )
    engine = asr.LocalASR()
    try:
        assert engine.run(b"a") == ("1", "mock")
        assert engine.run(b"b") == ("2", "mock")
        with engine.lock, pytest.raises(HTTPException) as denied:
            engine.run(b"busy")
        assert denied.value.status_code == 429
        with monkeypatch.context() as m:
            m.setattr(asr, "TIMEOUT", 0.15)
            with pytest.raises(HTTPException) as timed_out:
                engine.run(b"timeout")
        assert timed_out.value.status_code == 504 and engine.process is None
        assert engine.run(b"c") == ("1", "mock")
    finally:
        engine.close()


def test_isolated_worker_only_loads_local_cpu_model_and_preserves_request_boundaries(
    monkeypatch, capsys
):
    """Exercise the exact inference loop with an in-memory, offline model double."""
    import json
    from types import SimpleNamespace

    seen = []
    first, second = recording(ms=15), recording(ms=25)
    commands = b"".join(
        len(data).to_bytes(4, "little") + data for data in (first, second)
    )

    class OfflineModel:
        def __init__(self, path, **opts):
            assert path == "/approved/model" and opts["local_files_only"] is True
            assert (opts["device"], opts["compute_type"]) == ("cpu", "int8")
            seen.append("load")

        def transcribe(self, source, **opts):
            assert opts["language"] == "zh" and not opts["condition_on_previous_text"]
            assert opts["vad_filter"]
            seen.append(source.read())
            return [
                SimpleNamespace(text="选段"),
                SimpleNamespace(text=str(len(seen) - 1)),
            ], None

    monkeypatch.setitem(
        sys.modules, "faster_whisper", SimpleNamespace(WhisperModel=OfflineModel)
    )
    monkeypatch.setattr(sys, "stdin", SimpleNamespace(buffer=BytesIO(commands)))
    asr._worker("/approved/model")
    assert seen == ["load", first, second]
    assert [json.loads(line) for line in capsys.readouterr().out.splitlines()] == [
        "选段1",
        "选段2",
    ]


def test_local_snapshot_selection_and_unavailable_worker_never_disclose_paths(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(asr.Path, "home", lambda: tmp_path)
    monkeypatch.delenv("FDG_ASR_MODEL_DIR", raising=False)
    monkeypatch.setenv("FDG_ASR_PYTHON", sys.executable)
    root = tmp_path / ".cache/huggingface/hub"
    for name in ("tiny", "base"):
        snap = root / f"models--Systran--faster-whisper-{name}/snapshots/abc"
        snap.mkdir(parents=True)
        for file in ["config.json", "tokenizer.json", "vocabulary.txt", "model.bin"]:
            (snap / file).write_bytes(b"placeholder")
        command, model = asr._command()
        assert command[-1] == str(snap) and model == "faster-whisper-" + name
    monkeypatch.setattr(
        asr,
        "_command",
        lambda: (
            [sys.executable, "-I", "-c", "raise ImportError('/sensitive/path')"],
            "mock",
        ),
    )
    engine = asr.LocalASR()
    try:
        with pytest.raises(HTTPException) as exc:
            engine.run(b"dummy")
        assert exc.value.status_code == 503 and "/sensitive" not in exc.value.detail
        assert engine.process is None
    finally:
        engine.close()
