"""An incomplete local reply must never become a successful business assertion."""

import json

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_model_partial_closure import desk as partial_desk
from tests.test_model_partial_closure import partial_endpoint as local_endpoint
from tests.test_model_recovery_closure import API, counts, events
from tests.test_model_usage_closure import late
from tests.test_optimization import ok

desk = partial_desk
partial_endpoint = local_endpoint
FRAGMENT = "订单已完成，款项已到账"


def reply(**fields):
    return {
        "choices": [{"message": {"content": FRAGMENT}, **fields}],
        "usage": {"total_tokens": 37},
    }


@pytest.mark.parametrize(
    "reason", ["length", "content_filter", "tool_calls", "function_call", None, "other"]
)
def test_incomplete_finish_keeps_tokens_out_of_success(desk, reason):
    _app, path, fde, admin, body, server = desk
    server.reply = reply(finish_reason=reason)
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    rid = result["reservation"]
    assert result["reported"] == 37 and result["actual"] is None
    assert counts(admin, body["model_id"]) == (result["reserved"], 0, 0)
    assert (
        admin.post(API + "/settle", json={"reservation": rid, "actual": 0}).status_code
        == 409
    )
    with client_for(create_app(path, testing=True)) as resumed:
        assert ok(resumed.post(API + "/receipt", json=body)) == result
        assert ok(resumed.post(API + "/infer", json=body)) == result
        manual = {"operation_id": body["operation_id"], "model_id": body["model_id"]}
        assert resumed.post(API + "/reserve", json=manual).status_code == 409
        plan = {
            "name": "另一版本",
            "model": "offline-engine",
            "revision": "2",
            "quota": 1000,
            "adapter": "openai_local",
            "endpoint": server.url,
            "unit": "tokens",
            "terms_confirmed": True,
        }
        other = ok(admin.post(API, json=plan))["id"]
        assert (
            resumed.post(API + "/infer", json=dict(body, model_id=other)).status_code
            == 409
        )
        assert counts(admin, other) == (0, 0, 1000)
        claim = {"reservation": rid, "reported": 37, "actual": 37}
        assert not ok(admin.post(API + "/settle", json=claim))["duplicate"]
        assert ok(admin.post(API + "/settle", json=claim))["duplicate"]
        after = ok(resumed.post(API + "/receipt", json=body))
        assert after["actual"] == 37 and "output" not in after
        assert counts(admin, body["model_id"]) == (0, 37, 963)
        assert events(resumed, rid) == [
            "model.settle",
            "model.reconcile",
            "model.reserve",
        ]
    assert server.calls == server.once


@pytest.mark.parametrize("fields", [{}, {"finish_reason": "stop"}])
def test_completed_legacy_or_stop_answer_remains_usable(desk, fields):
    _app, _path, fde, admin, body, server = desk
    server.reply = reply(**fields)
    result = ok(fde.post(API + "/infer", json=body))
    assert result["output"] == FRAGMENT and result["actual"] == 37
    assert counts(admin, body["model_id"]) == (0, 37, 963)
    assert server.calls == server.once


def test_incomplete_finish_cannot_overrule_an_earlier_manual_resolution(desk):
    app, _path, fde, admin, body, server = desk
    server.reply = reply(finish_reason="length")
    server.before_reply = lambda: late(app, admin, 0)
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["prior_actual"] == 0 and result["reported"] == 37
    assert result["status"] == "unconfirmed" and FRAGMENT not in json.dumps(
        result, ensure_ascii=False
    )
    assert counts(admin, body["model_id"]) == (result["reserved"], 0, 0)


@pytest.mark.parametrize(
    "fields",
    [
        {"content": FRAGMENT + " " * 4000 + "的说法没有依据"},
        {"refusal": "无法提供业务结论"},
        {"tool_calls": [{"id": "synthetic"}]},
        {"function_call": {"name": "synthetic"}},
    ],
    ids=["local_limit", "refusal", "tool_calls", "function_call"],
)
def test_stop_cannot_hide_incomplete_text_or_outstanding_action(desk, fields):
    _app, _path, fde, admin, body, server = desk
    server.reply = reply(finish_reason="stop")
    server.reply["choices"][0]["message"].update(fields)
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    assert result["reported"] == 37
    assert counts(admin, body["model_id"]) == (result["reserved"], 0, 0)


def test_truncated_request_metered_reply_retains_hold_without_inventing_token_charge(
    desk,
):
    _app, _path, fde, admin, body, server = desk
    other = ok(
        admin.post(
            API,
            json={
                "name": "按请求计量",
                "model": "offline-engine",
                "revision": "2",
                "quota": 10,
                "adapter": "openai_local",
                "endpoint": server.url,
                "unit": "requests",
                "terms_confirmed": True,
            },
        )
    )["id"]
    server.reply = reply(finish_reason="length")
    result = ok(fde.post(API + "/infer", json=dict(body, model_id=other)))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    assert "reported" not in result and counts(admin, other) == (1, 0, 9)
    assert counts(admin, body["model_id"]) == (0, 0, 1000)


@pytest.mark.parametrize(
    "failure",
    [
        {"error": {"code": "timeout", "message": "本地超时，不可回显"}},
        {"status": "failed"},
        {"status": "incomplete"},
        {"status": "cancelled"},
        {"status": "in_progress"},
    ],
    ids=["provider_error", "failed", "incomplete", "cancelled", "in_progress"],
)
def test_model_failure_envelope_cannot_confirm_a_stopped_fragment(desk, failure):
    app, path, fde, admin, body, server = desk
    server.reply = {**reply(finish_reason="stop"), **failure}
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    rid = result["reservation"]
    assert result["reported"] == 37 and result["actual"] is None
    assert counts(admin, body["model_id"]) == (result["reserved"], 0, 0)
    with client_for(create_app(path, testing=True)) as resumed:
        assert ok(resumed.post(API + "/receipt", json=body)) == result
        assert ok(resumed.post(API + "/infer", json=body)) == result
    with client_for(app, tenant="hl") as other:
        assert ok(other.post(API + "/receipt", json=body)) == {"status": "missing"}
    with app.state.connect() as db:
        for table in ("cap_ledger", "events"):
            for row in db.execute("SELECT * FROM " + table):
                assert FRAGMENT not in str(tuple(row))
                assert "本地超时" not in str(tuple(row))
    assert events(fde, rid) == ["model.reconcile", "model.reserve"]
    assert server.calls == server.once


def test_model_short_http_body_never_settles_even_when_json_parses(desk):
    _app, path, fde, admin, body, server = desk
    server.reply = reply(finish_reason="stop")
    server.missing_bytes = 8
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    assert "reported" not in result
    rid = result["reservation"]
    with client_for(create_app(path, testing=True)) as resumed:
        receipt = ok(resumed.post(API + "/receipt", json=body))
        assert receipt == ok(resumed.post(API + "/infer", json=body))
        assert receipt["status"] == "unconfirmed" and receipt["reservation"] == rid
        assert "reported" not in receipt and receipt["actual"] is None
        held = receipt["reserved"]
        assert counts(admin, body["model_id"]) == (held, 0, 1000 - held)
        assert events(resumed, rid) == ["model.reconcile", "model.reserve"]
    assert server.calls == server.once


@pytest.mark.parametrize("missing_bytes", [None, 0])
def test_model_complete_envelope_with_nullable_error_is_accepted(desk, missing_bytes):
    _app, _path, fde, admin, body, server = desk
    server.reply = {**reply(finish_reason="stop"), "error": None, "status": "completed"}
    server.missing_bytes = missing_bytes
    result = ok(fde.post(API + "/infer", json=body))
    assert result["status"] == "settled" and result["output"] == FRAGMENT
    assert counts(admin, body["model_id"]) == (0, 37, 963)
    assert server.calls == server.once


@pytest.mark.parametrize("role", ["user", "system", "tool", None])
def test_non_assistant_message_keeps_usage_without_confirming_the_claim(desk, role):
    _app, path, fde, admin, body, server = desk
    server.reply = reply(finish_reason="stop")
    server.reply["choices"][0]["message"]["role"] = role
    result = ok(fde.post(API + "/infer", json=body))
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and "output" not in result
    assert result["reported"] == 37 and result["actual"] is None
    assert counts(admin, body["model_id"]) == (result["reserved"], 0, 0)
    rid = result["reservation"]
    with client_for(create_app(path, testing=True)) as resumed:
        assert ok(resumed.post(API + "/receipt", json=body)) == result
        assert ok(resumed.post(API + "/infer", json=body)) == result
        assert events(resumed, rid) == ["model.reconcile", "model.reserve"]
        claim = {"reservation": rid, "reported": 37, "actual": 37}
        assert not ok(admin.post(API + "/settle", json=claim))["duplicate"]
        assert ok(admin.post(API + "/settle", json=claim))["duplicate"]
        settled = ok(resumed.post(API + "/infer", json=body))
        assert settled["actual"] == 37 and "output" not in settled
        assert counts(resumed, body["model_id"]) == (0, 37, 963)
        assert events(resumed, rid).count("model.settle") == 1
    assert server.calls == server.once


def test_explicit_assistant_role_accepts_complete_answer(desk):
    _app, _path, fde, admin, body, server = desk
    server.reply = reply(finish_reason="stop")
    server.reply["choices"][0]["message"]["role"] = "assistant"
    result = ok(fde.post(API + "/infer", json=body))
    assert result["output"] == FRAGMENT and result["actual"] == 37
    assert counts(admin, body["model_id"]) == (0, 37, 963)
    assert server.calls == server.once


@pytest.mark.parametrize("feature", ["generate", "vision", "configure"])
@pytest.mark.parametrize(
    "envelope,complete",
    [
        ({"status": "partial"}, False),
        (
            {"status": "completed", "incomplete_details": {"reason": "max_tokens"}},
            False,
        ),
        ({"status": "unknown"}, False),
        ({}, True),
        ({"status": "completed", "incomplete_details": None}, True),
    ],
    ids=["partial", "contradictory", "unknown", "legacy", "completed"],
)
def test_chat_envelope_controls_output_and_usage_across_capabilities(
    desk, feature, envelope, complete
):
    from tests.test_model_profiles_closure import PNG, media, profile

    _app, path, fde, admin, _body, server = desk
    plan = profile(server, feature, endpoint=server.url)
    mid = ok(admin.post(API, json=plan))["id"]
    body = {
        "model_id": mid,
        "operation_id": "synthetic-envelope",
        "text": "合成请求",
        "capability": feature,
        "purpose": plan["purpose"],
    }
    if feature == "vision":
        body["media"] = media(PNG, "image/png")
    proposal = {"feature": "vision", "model": "unverified-vision", "quota": 500}
    server.reply = {**reply(finish_reason="stop"), **envelope}
    if feature == "configure":
        server.reply["choices"][0]["message"]["content"] = json.dumps(proposal)
    caller = admin if feature == "configure" else fde
    result = ok(caller.post(API + "/infer", json=body))
    once = [("/v1/chat/completions", plan["model"])]
    assert server.calls == once
    rid = result["reservation"]
    if complete:
        assert result["status"] == "settled" and result["actual"] == 37
        if feature == "configure":
            assert json.loads(result["output"]) == proposal
        else:
            assert result["output"] == FRAGMENT
        assert counts(admin, mid) == (0, 37, plan["quota"] - 37)
        assert events(admin, rid) == ["model.settle", "model.reserve"]
    else:
        assert result["status"] == "unconfirmed" and "output" not in result
        assert result["reported"] == 37 and result["actual"] is None
        assert counts(admin, mid) == (result["reserved"], 0, 0)
        assert events(admin, rid) == ["model.reconcile", "model.reserve"]
    role = "admin" if feature == "configure" else "fde"
    with client_for(create_app(path, testing=True), role) as resumed:
        check = ok(resumed.post(API + "/receipt", json=body))
        assert check["reservation"] == rid and check["status"] == result["status"]
        assert "output" not in check and check["actual"] == result["actual"]
        assert ok(resumed.post(API + "/infer", json=body)) == check
    assert server.calls == once
