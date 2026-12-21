"""Exercise the standalone mock and the same dispatch path as model profiles."""

import json
import subprocess
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread
from types import SimpleNamespace

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_model_profiles_closure import ASR, CHAT, PNG, clip, media, profile
from tests.test_model_recovery_closure import API, counts
from tests.test_optimization import ok


@contextmanager
def gateway(monkeypatch):
    from scripts.mock_model_gateway import Gateway

    with Gateway(0) as server:
        host, port = server.server_address
        assert host == "127.0.0.1"
        url = f"http://{host}:{port}"
        monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", url + CHAT + "," + url + ASR)
        thread = Thread(target=server.serve_forever, args=(0.02,), daemon=True)
        thread.start()
        try:
            yield SimpleNamespace(url=url, port=port)
        finally:
            server.shutdown()
            thread.join(3)
            assert not thread.is_alive()


def send(demo, path, body, mime="application/json", **headers):
    connection = HTTPConnection("127.0.0.1", demo.port, timeout=3)
    try:
        connection.request("POST", path, body, {"Content-Type": mime, **headers})
        response = connection.getresponse()
        return response.status, json.loads(response.read())
    finally:
        connection.close()


def chat(model, content):
    return json.dumps(
        {
            "model": "fdg-demo-" + model,
            "messages": [{"role": "user", "content": content}],
        }
    ).encode()


@pytest.mark.parametrize(
    ("prompt", "model", "feature", "unit", "quota"),
    [
        ("质检图文多模态，50000 Token", "vision", "vision", "tokens", 50000),
        ("帮我生成多模态大模型配置，50000 Token", "vision", "vision", "tokens", 50000),
        ("语音转写，200 次", "asr", "transcribe", "requests", 200),
        ("文本生成，5 万 Tokens", "text", "generate", "tokens", 50000),
        ("文本承诺识别，80 次", "text", "claim", "requests", 80),
    ],
)
def test_agent_draft_then_separate_registered_call(
    tmp_path, monkeypatch, prompt, model, feature, unit, quota
):
    app = create_app(tmp_path / "mock.sqlite3", testing=True)
    with (
        gateway(monkeypatch) as demo,
        client_for(app, "admin") as admin,
        client_for(app) as fde,
    ):
        agent = profile(demo, "configure", model="fdg-demo-agent")
        mid = ok(admin.post(API, json=agent))["id"]
        initial = len(ok(admin.get(API))["items"])
        reply = ok(
            admin.post(
                API + "/infer",
                json={
                    "model_id": mid,
                    "operation_id": "draft",
                    "capability": "configure",
                    "text": prompt,
                },
            )
        )
        assert reply["status"] == "settled" and reply["actual"] == 37
        suggestion = json.loads(reply["output"])
        assert set(suggestion) == {
            "name",
            "model",
            "feature",
            "unit",
            "quota",
            "purpose",
        }
        assert "模拟" in suggestion["name"]
        assert (
            suggestion["model"] == "fdg-demo-" + model
            and suggestion["feature"] == feature
        )
        assert suggestion["unit"] == unit and suggestion["quota"] == quota
        assert suggestion["purpose"] == "batch"
        assert len(ok(admin.get(API))["items"]) == initial
        plan = profile(demo, suggestion.pop("feature"), **suggestion)
        ident = ok(admin.post(API, json=plan))["id"]
        attachment = {
            "vision": media(PNG, "image/png"),
            "transcribe": media(clip(), "audio/wav"),
        }.get(feature, "")
        args = {
            "model_id": ident,
            "operation_id": "test",
            "capability": feature,
            "text": "合成内容不应出现在回复中",
            "media": attachment,
        }
        result = ok(fde.post(API + "/infer", json=args))
        assert result["status"] == "settled" and "模拟" in result["output"]
        assert args["text"] not in result["output"]
        assert ok(fde.post(API + "/infer", json=args))["duplicate"] is True
        used = 37 if unit == "tokens" else 1
        assert counts(admin, ident) == (0, used, quota - used)


@pytest.mark.parametrize(
    "prompt",
    [
        "多模态",
        "50 次",
        "语音或图片，5000 Token",
        "语音合成，200 次",
        "文本 0 次",
        "文本 10 次 20 次",
        "文本 1.5 次",
        "文本 -8 次",
    ],
)
def test_agent_clarifies_incomplete_or_conflicting_needs(monkeypatch, prompt):
    with gateway(monkeypatch) as demo:
        status, obj = send(demo, CHAT, chat("agent", prompt))
    assert status == 200 and obj["simulated"] and obj["usage"]["total_tokens"] == 37
    assert "请明确" in obj["choices"][0]["message"]["content"]


def test_invalid_input_is_bounded_silent_and_never_echoed(monkeypatch, capsys):
    with gateway(monkeypatch) as demo:
        private = "synthetic-marker"
        item = chat("text", private)
        for path, raw, mime, status in [
            ("/unknown/" + private, item, "application/json", 404),
            (CHAT, item, "text/plain", 415),
            (CHAT, chat("other", private), "application/json", 400),
            (CHAT, b"{", "application/json", 400),
            (CHAT, chat("text", "a" * 4001), "application/json", 400),
            (CHAT, chat("vision", private), "application/json", 400),
            (
                CHAT,
                chat(
                    "vision",
                    [
                        {"type": "text", "text": private},
                        {
                            "type": "image_url",
                            "image_url": {"url": "https://invalid.example/test"},
                        },
                    ],
                ),
                "application/json",
                400,
            ),
            (ASR, item, "application/json", 415),
            (ASR, b"bad", "multipart/form-data; boundary=test", 400),
        ]:
            code, reply = send(demo, path, raw, mime)
            assert code == status and "error" in reply and private not in str(reply)
            assert "usage" not in reply
        code, _ = send(demo, CHAT, b"", **{"Content-Length": str(4 * 1024 * 1024)})
        assert code == 413
        assert send(demo, CHAT, item)[0] == 200
        assert capsys.readouterr() == ("", "")


def test_gateway_cli_runs_without_installed_packages():
    path = Path(__file__).resolve().parents[1] / "scripts" / "mock_model_gateway.py"
    args = [sys.executable, "-I", "-S", str(path)]
    help_text = subprocess.run(
        [*args, "--help"], capture_output=True, check=False, timeout=5
    )
    assert help_text.returncode == 0 and b"18761" in help_text.stdout
    for invalid in (["--host", "0.0.0.0"], ["--port", "65536"], ["--port", "0"]):
        assert (
            subprocess.run(
                [*args, *invalid], capture_output=True, check=False, timeout=3
            ).returncode
            == 2
        )
