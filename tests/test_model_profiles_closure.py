"""A model profile is executable only through its own tenant, protocol and quota."""

import base64
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
import json
from threading import Thread
from types import SimpleNamespace
import wave

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_model_recovery_closure import API, counts
from tests.test_optimization import ok

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII="
)
CHAT = "/v1/chat/completions"
ASR = "/v1/audio/transcriptions"


def clip():
    out = BytesIO()
    with wave.open(out, "wb") as w:
        w.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        w.writeframes(b"\x11\x00" * 16000)
    return out.getvalue()


def media(raw, mime):
    return "data:" + mime + ";base64," + base64.b64encode(raw).decode()


@contextmanager
def gateway(monkeypatch):
    service = SimpleNamespace(calls=[], answer="合成输出", usage=37, status="completed")

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = self.rfile.read(int(self.headers["Content-Length"]))
            service.calls.append((self.path, self.headers["Content-Type"], body))
            obj = {"status": service.status, "usage": {"total_tokens": service.usage}}
            if self.path == ASR:
                obj["text"] = service.answer
            else:
                obj["choices"] = [
                    {
                        "finish_reason": "stop",
                        "message": {"role": "assistant", "content": service.answer},
                    }
                ]
            data = json.dumps(obj).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as server:
        service.url = f"http://127.0.0.1:{server.server_port}"
        monkeypatch.setenv(
            "FDG_MODEL_ENDPOINTS_JC", service.url + CHAT + "," + service.url + ASR
        )
        thread = Thread(target=server.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield service
        finally:
            server.shutdown()
            thread.join(2)
            assert not thread.is_alive()


def profile(server, feature, **kw):
    speech = feature == "transcribe"
    plan = dict(
        name="合成 " + feature,
        model="test-" + feature,
        revision="r2",
        unit="tokens",
        quota=20000,
        adapter="openai_transcription" if speech else "openai_local",
        endpoint=server.url + (ASR if speech else CHAT),
        capabilities=[feature],
        terms_confirmed=True,
        purpose="interactive" if feature == "configure" else "batch",
    )
    return {**plan, **kw}


@pytest.fixture()
def studio(tmp_path, monkeypatch):
    app = create_app(tmp_path / "studio.sqlite3", testing=True)
    with (
        gateway(monkeypatch) as server,
        client_for(app, "admin") as admin,
        client_for(app) as fde,
    ):
        yield app, server, admin, fde


@pytest.mark.parametrize("feature", ["vision", "transcribe"])
def test_registered_profile_drives_media_wire_and_reconciles_once(
    studio, feature, monkeypatch
):
    app, server, admin, fde = studio
    plan = profile(server, feature)
    assert fde.post(API, json=plan).status_code == 403
    mid = ok(admin.post(API, json=plan))["id"]
    visible = next(i for i in ok(fde.get(API))["items"] if i["id"] == mid)
    assert visible["capabilities"] == [feature] and "endpoint" not in visible
    assert ok(fde.post(API + "/check", json={"capability": feature, "model_id": mid}))[
        "available"
    ] == [mid]
    assert not ok(
        fde.post(API + "/check", json={"capability": "claim", "model_id": mid})
    )["available"]
    assert server.calls == []
    image = media(PNG, "image/png")
    audio = media(clip(), "audio/wav")
    body = dict(
        model_id=mid,
        operation_id="media-001",
        capability=feature,
        text="合成提示",
        media=image if feature == "vision" else audio,
    )
    for invalid in (
        "",
        "https://invalid.example/test",
        audio if feature == "vision" else image,
    ):
        assert (
            fde.post(API + "/infer", json=dict(body, media=invalid)).status_code == 422
        )
    assert (
        fde.post(API + "/infer", json=dict(body, capability="claim")).status_code == 422
    )
    assert counts(fde, mid) == (0, 0, 20000) and not server.calls
    result = ok(fde.post(API + "/infer", json=body))
    assert (
        result["status"] == "settled"
        and result["output"] == server.answer
        and result["actual"] == 37
    )
    assert counts(admin, mid) == (0, 37, 19963)
    assert ok(fde.post(API + "/infer", json=body))["duplicate"]
    assert fde.post(API + "/infer", json=dict(body, text="另一段")).status_code == 409
    assert (
        ok(fde.post(API + "/receipt", json=body))["reservation"]
        == result["reservation"]
    )
    ((path, content, raw),) = server.calls
    if feature == "vision":
        data = json.loads(raw)
        assert (
            path == CHAT
            and content == "application/json"
            and data["model"] == plan["model"]
        )
        assert data["messages"][-1]["content"] == [
            {"type": "text", "text": body["text"]},
            {"type": "image_url", "image_url": {"url": image}},
        ]
    else:
        assert path == ASR and "multipart/form-data" in content
        assert (
            clip() in raw
            and plan["model"].encode() in raw
            and body["text"].encode() in raw
        )
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", "")
    assert (
        fde.post(
            API + "/infer", json=dict(body, operation_id="after-revoke")
        ).status_code
        == 409
    )
    assert len(server.calls) == 1
    with app.state.connect() as db:
        stored = "\n".join(db.iterdump())
        assert (
            body["text"] not in stored
            and server.answer not in stored
            and "base64," not in stored
        )


def test_mismatched_adapter_and_failed_audio_cannot_be_reported_as_text(studio):
    _, server, admin, fde = studio
    for invalid in (
        profile(server, "vision", endpoint=server.url + ASR),
        profile(
            server, "transcribe", adapter="openai_local", endpoint=server.url + CHAT
        ),
        profile(server, "transcribe", capabilities=["transcribe", "claim"]),
        profile(server, "configure", purpose="batch"),
        profile(server, "configure", capabilities=["generate", "configure"]),
    ):
        assert admin.post(API, json=invalid).status_code == 422
    mid = ok(admin.post(API, json=profile(server, "transcribe")))["id"]
    server.status = "failed"
    req = dict(
        model_id=mid,
        operation_id="err-audio",
        capability="transcribe",
        text="",
        media=media(clip(), "audio/wav"),
    )
    res = ok(fde.post(API + "/infer", json=req))
    assert (
        "output" not in res and res["status"] == "unconfirmed" and res["reported"] == 37
    )
    assert counts(admin, mid) == (res["reserved"], 0, 0)
    assert len(server.calls) == 1


def test_agent_proposes_only_reviewable_settings_never_permission_or_execution(studio):
    _, server, admin, fde = studio
    mid = ok(admin.post(API, json=profile(server, "configure")))["id"]
    body = dict(
        model_id=mid,
        operation_id="config-001",
        capability="configure",
        text="拟一个质检图文方案，50000 Token",
    )
    assert fde.post(API + "/infer", json=body).status_code == 403
    assert (
        admin.post(API + "/infer", json=dict(body, capability="claim")).status_code
        == 403
    )
    assert (
        admin.post(
            API + "/infer", json=dict(body, text="密钥 sk-test-do-not-send")
        ).status_code
        == 422
    )
    assert not server.calls
    before = len(ok(admin.get(API))["items"])
    proposal = {
        "model": "vision-v2",
        "feature": "vision",
        "unit": "tokens",
        "quota": 50000,
    }
    server.answer = json.dumps(proposal)
    res = ok(admin.post(API + "/infer", json=body))
    assert res["status"] == "settled" and json.loads(res["output"]) == proposal
    assert (
        ok(admin.post(API + "/receipt", json=body))["reservation"] == res["reservation"]
    )
    lookup = {"kind": "configuration", "operation_id": body["operation_id"]}
    assert fde.post(API + "/receipt", json=lookup).status_code == 403
    assert (
        ok(admin.post(API + "/receipt", json=lookup))["reservation"]
        == res["reservation"]
    )
    assert ok(admin.post(API + "/infer", json=body))["duplicate"]
    path, _, raw = server.calls[0]
    assert path == CHAT and json.loads(raw)["messages"][0]["role"] == "system"
    assert server.url.encode() not in raw and b"FDG_CRED" not in raw
    for i, bad in enumerate(
        [
            {"terms_confirmed": True},
            {"endpoint": "http://example.invalid"},
            {"quota": True},
            {"feature": "unspecified"},
        ]
    ):
        server.answer = json.dumps(bad)
        reply = ok(admin.post(API + "/infer", json=dict(body, operation_id=f"bad-{i}")))
        assert (
            reply["status"] == "settled"
            and reply["proposal_invalid"]
            and "output" not in reply
        )
    assert len(server.calls) == 5 and counts(admin, mid) == (0, 185, 19815)
    assert len(ok(admin.get(API))["items"]) == before


def test_interactive_plan_requires_explicit_interactive_use(studio):
    _, server, admin, fde = studio
    mid = ok(admin.post(API, json=profile(server, "generate", purpose="interactive")))[
        "id"
    ]
    body = dict(
        model_id=mid,
        operation_id="interactive-text",
        text="合成请求",
        capability="generate",
    )
    assert fde.post(API + "/infer", json=body).status_code == 409
    assert not server.calls
    reply = ok(fde.post(API + "/infer", json=dict(body, purpose="interactive")))
    assert reply["output"] == server.answer and len(server.calls) == 1
    assert fde.post(API + "/infer", json=body).status_code == 409
