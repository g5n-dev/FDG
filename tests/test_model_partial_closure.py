"""An HTTP response can include a token receipt without a usable answer."""

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread
from types import SimpleNamespace

import pytest

from fdg.main import create_app
from tests import test_model_recovery_closure as models
from tests.support import client_for
from tests.test_model_recovery_closure import API, counts, events
from tests.test_model_usage_closure import late
from tests.test_optimization import ok


@pytest.fixture
def partial_endpoint(monkeypatch):
    server = SimpleNamespace(calls=[], before_reply=None, reply={})

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            server.calls.append((self.path, data["model"]))
            if server.before_reply:
                server.before_reply()
            raw = json.dumps(server.reply).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            extra = getattr(server, "missing_bytes", 0)
            if extra is not None:
                self.send_header("Content-Length", str(len(raw) + extra))
            self.end_headers()
            self.wfile.write(raw)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as httpd:
        path = "/v1/chat/completions"
        server.url = f"http://127.0.0.1:{httpd.server_port}{path}"
        server.once = [(path, "offline-engine")]
        monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", server.url)
        monkeypatch.setattr(models, "EP", server.url)
        thread = Thread(target=httpd.serve_forever, args=(0.05,), daemon=True)
        thread.start()
        try:
            yield server
        finally:
            httpd.shutdown()
            thread.join(2)
            assert not thread.is_alive()


@pytest.fixture
def desk(partial_endpoint, tmp_path):
    path = tmp_path / "partial.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as fde, client_for(app, "admin") as admin:
        model = models.register(admin)
        yield app, path, fde, admin, models.inference(model), partial_endpoint


@pytest.mark.parametrize(
    "response,reported,prior",
    [
        ({"choices": []}, 551, 0),
        ({"choices": [{"message": {"content": None}}]}, 29, 0),
        ({"choices": [{"message": {"content": "  "}}]}, 29, None),
        ({}, 551, None),
        ({"choices": [{"message": {}}]}, 10**25 + 17, 0),
    ],
)
def test_partial_token_receipt_cannot_be_discarded_or_settled_as_zero(
    desk, response, reported, prior
):
    app, path, fde, admin, body, server = desk
    server.reply = dict(response, usage={"total_tokens": reported})
    if prior is not None:
        server.before_reply = lambda: late(app, admin, prior)
    receipt = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert receipt["status"] == "unconfirmed" and "output" not in receipt
    rid = receipt["reservation"]
    assert int(receipt["reported"]) == reported and receipt["prior_actual"] == prior
    assert receipt["actual"] is None
    assert counts(admin, body["model_id"]) == (receipt["reserved"], 0, 0)
    with client_for(create_app(path, testing=True)) as resumed:
        for endpoint in ("/receipt", "/infer"):
            reread = ok(resumed.post(API + endpoint, json=body))
            assert (
                reread["reservation"] == rid
                and reread["reported"] == receipt["reported"]
            )
            assert "output" not in reread and reread["status"] == "unconfirmed"
        stale = {"reservation": rid, "actual": 0}
        assert admin.post(API + "/settle", json=stale).status_code == 409
        assert (
            resumed.post(
                API + "/infer", json=dict(body, operation_id="blocked")
            ).status_code
            == 409
        )
        assert server.calls == server.once
        (entry,) = ok(admin.get(API + "?open_only=true"))["ledger"]
        assert entry["id"] == rid and entry["reported"] == receipt["reported"]
        assert entry["can_settle"] == (reported <= 1_000_000_000)
        assert events(resumed, rid).count("model.reconcile") == 1
        if entry["can_settle"]:
            settle = {"reservation": rid, "actual": reported, "reported": reported}
            assert resumed.post(API + "/settle", json=settle).status_code == 403
            assert not ok(admin.post(API + "/settle", json=settle))["duplicate"]
            assert ok(admin.post(API + "/settle", json=settle))["duplicate"]
            assert counts(resumed, body["model_id"]) == (0, reported, 1000 - reported)
            assert not ok(admin.get(API + "?open_only=true"))["ledger"]


@pytest.mark.parametrize("tokens", [None, 0, True, -2, 19.1, "29"])
def test_incomplete_answer_with_invalid_usage_stays_on_ordinary_hold(desk, tokens):
    _app, _path, fde, admin, body, server = desk
    server.reply = {"choices": [], "usage": {"total_tokens": tokens}}
    result = ok(fde.post(API + "/infer", json=body))
    assert result["status"] == "unconfirmed" and "reported" not in result
    (entry,) = ok(admin.get(API + "?open_only=true"))["ledger"]
    assert entry["can_settle"] and "reported" not in entry
    assert counts(fde, body["model_id"]) == (
        entry["reserved"],
        0,
        1000 - entry["reserved"],
    )
    assert server.calls == server.once


def test_partial_token_receipt_matching_existing_amount_keeps_one_settlement(desk):
    app, _path, fde, admin, body, server = desk
    server.reply = {"choices": [], "usage": {"total_tokens": 29}}
    server.before_reply = lambda: late(app, admin, 29)
    result = ok(fde.post(API + "/infer", json=body))
    assert (
        result["status"] == "settled"
        and result["actual"] == 29
        and "output" not in result
    )
    assert result["output_unavailable"] is True
    assert counts(fde, body["model_id"]) == (0, 29, 971)
    assert events(fde, result["reservation"]) == ["model.settle", "model.reserve"]
    assert server.calls == server.once


def test_withdrawn_caller_late_partial_usage_survives_restart_without_crossing_tenants(
    desk,
):
    app, path, fde, admin, body, server = desk
    server.reply = {"choices": [], "usage": {"total_tokens": 551}}
    reservations = []

    def withdraw():
        reservations.append(late(app, admin, 0))
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE memberships SET role='fde_summary' WHERE tenant='jc' AND user_id='fde'"
                ).rowcount
                == 1
            )

    server.before_reply = withdraw
    blocked = fde.post(API + "/infer", json=body)
    assert blocked.status_code == 401 and "551" not in blocked.text
    (rid,) = reservations
    assert server.calls == server.once
    repeated = dict(body, model_id="local-rules")
    with client_for(app, "fde", "hl") as other:
        assert ok(other.post(API + "/receipt", json=body)) == {"status": "missing"}
        other_result = ok(other.post(API + "/infer", json=repeated))
        assert other_result["reservation"] != rid and other_result["actual"] == 1
    claim = {"reservation": rid, "actual": 551, "reported": 551}
    fresh = create_app(path, testing=True)
    with client_for(fresh, "admin", "hl") as other_admin:
        assert other_admin.post(API + "/settle", json=claim).status_code == 404
        assert counts(other_admin, "local-rules") == (0, 1, 9999)
    with client_for(fresh, "admin") as resumed:
        (entry,) = ok(resumed.get(API + "?open_only=true"))["ledger"]
        assert (entry["id"], entry["reported"], entry["prior_actual"]) == (rid, 551, 0)
        assert counts(resumed, body["model_id"]) == (entry["reserved"], 0, 0)
        assert not ok(resumed.post(API + "/settle", json=claim))["duplicate"]
        assert counts(resumed, body["model_id"]) == (0, 551, 449)
    with fresh.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE memberships SET role='fde' WHERE tenant='jc' AND user_id='fde'"
            ).rowcount
            == 1
        )
    with client_for(fresh) as restored:
        replay = ok(restored.post(API + "/infer", json=body))
        assert (
            replay["reservation"] == rid
            and replay["actual"] == replay["reported"] == 551
        )
        assert "output" not in replay and replay["duplicate"]
    assert server.calls == server.once
