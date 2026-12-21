"""Black-box protocol checks with real delegate verification and an isolated tool stub."""

import json
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from fdg import core
from fdg.replay_protocols import router

MCP = "/api/agent/replay/mcp"
A2A = "/api/agent/replay/a2a"
CARD = "/.well-known/agent-card.json"
TOKEN = "test-principal-a"
HEADERS = {"Authorization": "Bearer " + TOKEN}
VERSION = "2025-06-18"
TOOLS = [
    "replay_get",
    "replay_list",
    "replay_run",
    "replay_report",
    "replay_optimize",
    "replay_cancel",
]
ARGS = {"template_id": "rp_template", "operation": "replay-op01"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    app = FastAPI()
    app.include_router(router)
    app.state.read_limit = core.concurrency_limit("replay-test-reads", 2)
    app.state.write_limit = core.concurrency_limit("replay-test-writes", 1)
    app.state.connect = lambda write=False: core.connect(
        tmp_path / "delegation.sqlite", write
    )
    with app.state.connect(write=True) as db:
        db.executescript(core.SCHEMA)
        db.execute(
            "INSERT INTO tenants VALUES('jc','private-tenant','full','客服','2026')"
        )
        db.execute("INSERT INTO users VALUES('fde','user','name','unused',1)")
        db.execute("INSERT INTO memberships VALUES('jc','fde','fde')")
        db.execute(
            "INSERT INTO delegates VALUES('grant','jc','fde','private-name',?,'[]','2999',0,'2026')",
            (core.digest(TOKEN),),
        )
        db.execute(
            "INSERT INTO sessions VALUES(?,'fde','jc','fde','csrf','2999')",
            (core.digest("cookie"),),
        )
        db.execute("CREATE TABLE invoked(name TEXT)")
    stub = SimpleNamespace(
        tools=TOOLS.copy(), calls=[], status="queued", error=None, denied=False
    )

    def authorize(db, u):
        if stub.denied:
            raise HTTPException(403, "private-auth-details")
        assert u["tenant"] == "jc" and u["delegate_id"] == "grant" and u["is_agent"]
        return {"project_id": "private-project", "version": 4, "tools": stub.tools}

    def invoke(db, u, tool, arguments):
        stub.calls.append((tool, arguments))
        db.execute("INSERT INTO invoked VALUES(?)", (tool,))
        if stub.error:
            raise stub.error
        if tool == "replay_list":
            return {"items": [{"id": "rp_demo", "status": "queued"}]}
        if stub.status is None:
            return None
        return {
            "id": arguments.get("id", "rp_demo"),
            "status": stub.status,
            "summary": {"total": 3},
        }

    stub.authorize_agent = authorize
    stub.invoke_agent = invoke
    # Import only for this request. Never replace the application's real modules on disk.
    monkeypatch.setitem(sys.modules, "fdg.replay_assistant", stub)
    monkeypatch.delenv("FDG_REPLAY_AGENT_BASE_URL", raising=False)
    monkeypatch.delenv("FDG_PORT", raising=False)
    with TestClient(app, headers=HEADERS) as client:
        stub.client = client
        stub.connect = app.state.connect
        yield stub


def rpc(method, params=None, ident="request-1"):
    packet = {"jsonrpc": "2.0", "id": ident, "method": method}
    if params is not None:
        packet["params"] = params
    return packet


def message(tool="replay_run", args=None):
    part = {
        "kind": "data",
        "data": {"tool": tool, "arguments": ARGS if args is None else args},
    }
    return {
        "message": {
            "kind": "message",
            "role": "user",
            "messageId": "m-1",
            "parts": [part],
        }
    }


def request(api, method, params=None, path=MCP):
    response = api.client.post(path, json=rpc(method, params))
    assert response.status_code == 200, response.text
    packet = response.json()
    assert packet["jsonrpc"] == "2.0" and packet["id"] == "request-1"
    return packet


def test_discovery_does_not_reflect_the_host_and_needs_no_credentials(api, monkeypatch):
    with TestClient(api.client.app) as client:
        card = client.get(
            CARD,
            headers={
                "Host": "outside.example.com",
                "X-Forwarded-Host": "other.example.com",
            },
        )
        assert card.status_code == 200
        data = card.json()
        assert (
            data["protocolVersion"] == "0.3.0"
            and data["preferredTransport"] == "JSONRPC"
        )
        assert data["url"] == "http://127.0.0.1:8417" + A2A
        assert data["additionalInterfaces"] == [
            {"url": data["url"], "transport": "JSONRPC"}
        ]
        assert (
            not data["capabilities"]["pushNotifications"]
            and not data["capabilities"]["streaming"]
        )
        assert {skill["id"] for skill in data["skills"]} == set(TOOLS)
        assert data["securitySchemes"]["delegate"] == {
            "type": "http",
            "scheme": "bearer",
        }
        assert "private" not in card.text and TOKEN not in card.text
        monkeypatch.setenv(
            "FDG_REPLAY_AGENT_BASE_URL", "https://agents.example.org:8443/"
        )
        assert client.get(CARD).json()["url"] == "https://agents.example.org:8443" + A2A
        monkeypatch.setenv("FDG_REPLAY_AGENT_BASE_URL", "https://user:pass@example.org")
        monkeypatch.setenv("FDG_PORT", "9900")
        assert client.get(CARD).json()["url"] == "http://127.0.0.1:9900" + A2A
        monkeypatch.setenv("FDG_PORT", "invalid")
        monkeypatch.setenv("FDG_REPLAY_AGENT_BASE_URL", "https://bad.example.org:99999")
        assert client.get(CARD).json()["url"] == data["url"]
        assert client.get(MCP).status_code == 405


@pytest.mark.parametrize("path", [MCP, A2A])
def test_only_bearer_delegations_no_cross_origin_or_revoked_access(api, path):
    with TestClient(api.client.app) as client:
        client.cookies.set("fdg", "cookie")
        r = client.post(
            path, headers={"X-CSRF-Token": "csrf", "X-Tenant": "jc"}, json=rpc("ping")
        )
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
        assert (
            client.post(
                path, json=rpc("ping"), headers={"Authorization": "Bearer wrong"}
            ).status_code
            == 401
        )
        repeated = [
            ("Authorization", "Bearer " + TOKEN),
            ("Authorization", "Bearer other"),
        ]
        assert client.post(path, json=rpc("ping"), headers=repeated).status_code == 401
    for origin in ["https://evil.example", "null", "", "http://testserver.example"]:
        assert (
            api.client.post(
                path, json=rpc("ping"), headers={"Origin": origin}
            ).status_code
            == 403
        )
    api.denied = True
    denied = api.client.post(path, json=rpc("ping"))
    assert denied.status_code == 403 and "private" not in denied.text
    api.denied = False
    with api.connect(write=True) as db:
        db.execute("UPDATE delegates SET revoked=1")
    assert api.client.post(path, json=rpc("ping")).status_code == 401
    assert not api.calls


def test_mcp_stateless_negotiation_version_and_initialize_notification(api):
    headers = {
        "Accept": "application/json, text/event-stream",
        "Origin": "http://testserver",
    }
    params = {
        "protocolVersion": "2099-01-01",
        "clientInfo": {"name": "offline-client", "version": "1.0"},
        "capabilities": {},
    }
    result = api.client.post(MCP, json=rpc("initialize", params, 0), headers=headers)
    assert result.status_code == 200 and "mcp-session-id" not in result.headers
    assert result.json()["id"] == 0
    assert result.json()["result"]["protocolVersion"] == VERSION
    assert result.json()["result"]["capabilities"] == {"tools": {"listChanged": False}}
    headers["MCP-Protocol-Version"] = VERSION
    notice = api.client.post(
        MCP,
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
        headers=headers,
    )
    assert notice.status_code == 202 and not notice.content
    ping = api.client.post(MCP, json=rpc("ping", {"_meta": {}}), headers=headers)
    assert ping.json()["result"] == {}
    headers["MCP-Protocol-Version"] = "2099-01-01"
    assert api.client.post(MCP, json=rpc("ping"), headers=headers).status_code == 400
    assert (
        request(api, "initialize", dict(params, clientInfo={}))["error"]["code"]
        == -32602
    )
    assert request(api, "unknown")["error"]["code"] == -32601


def test_request_transport_checks_precede_execution(api):
    assert api.client.post(MCP + "?token=test", json=rpc("ping")).status_code == 400
    assert api.client.post(MCP, content=b"{}").status_code == 415
    assert (
        api.client.post(
            MCP, headers={"Accept": "text/event-stream"}, json=rpc("ping")
        ).status_code
        == 406
    )
    assert (
        api.client.post(
            MCP, headers={"Content-Type": "application/json"}, content=b"x" * 65537
        ).status_code
        == 413
    )
    assert not api.calls


@pytest.mark.parametrize(
    "body,code",
    [
        (b"{", -32700),
        (b'{"id":1,"id":2}', -32700),
        (b'{"x":NaN}', -32700),
        (b'{"jsonrpc":"2.0","id":true,"method":"ping"}', -32600),
        (b'{"jsonrpc":"2.0","id":null,"method":"ping"}', -32600),
        (
            b'{"jsonrpc":"2.0","method":"tools/call","params":{"name":"replay_list"}}',
            -32600,
        ),
        (b'{"jsonrpc":"1.0","id":1,"method":"ping"}', -32600),
        (b'[{"jsonrpc":"2.0","id":1,"method":"ping"}]', -32600),
    ],
)
def test_malformed_or_unacknowledged_commands_never_run(api, body, code):
    r = api.client.post(MCP, content=body, headers={"Content-Type": "application/json"})
    assert (
        r.status_code == 400
        and r.json()["id"] is None
        and r.json()["error"]["code"] == code
    )
    assert not api.calls


def test_list_and_call_reauthorize_each_request_and_audit_denials(api):
    api.tools = ["replay_list", "replay_run", "arbitrary"]
    result = request(api, "tools/list")["result"]["tools"]
    assert [t["name"] for t in result] == ["replay_list", "replay_run"]
    assert result[1]["inputSchema"]["additionalProperties"] is False
    assert set(result[1]["inputSchema"]["required"]) == {"template_id", "operation"}
    output = request(
        api,
        "tools/call",
        {"name": "replay_run", "arguments": ARGS, "_meta": {"source": "ignored"}},
    )["result"]
    assert output["structuredContent"] == json.loads(output["content"][0]["text"])
    assert not output["isError"] and output["structuredContent"]["id"] == "rp_demo"
    api.tools.remove("replay_run")
    params = {"name": "replay_run", "arguments": ARGS}
    assert api.client.post(MCP, json=rpc("tools/call", params)).status_code == 403
    assert api.client.post(A2A, json=rpc("message/send", message())).status_code == 403
    assert api.calls == [("replay_run", ARGS)]
    with api.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM invoked").fetchone()[0] == 1
        events = db.execute(
            "SELECT detail FROM events WHERE action='access.denied'"
        ).fetchall()
        assert len(events) == 2
        assert all(
            json.loads(e[0])["tool"] == "replay_run" and "rp_template" not in e[0]
            for e in events
        )


@pytest.mark.parametrize(
    "params",
    [
        {"name": "exec", "arguments": {"cmd": "hello"}},
        {"name": "replay_get", "arguments": {"id": "https://example.org"}},
        {"name": "replay_list", "arguments": {"project": "wrong"}},
        {"name": "replay_run", "arguments": dict(ARGS, operation="short")},
        {"name": "replay_run", "arguments": dict(ARGS, operation="A" * 121)},
        {"name": "replay_run", "arguments": dict(ARGS, operation="a' or 1=1")},
        {"name": "replay_run", "arguments": dict(ARGS, rule={"whatever": "x"})},
        {"name": "replay_cancel", "arguments": {"id": 1}},
        {
            "name": "replay_report",
            "arguments": {"id": "rp_1"},
            "callback": "https://bad.example",
        },
        {"name": "replay_report", "_meta": []},
    ],
)
def test_fixed_mcp_schemas_reject_arbitrary_tools_and_fields(api, params):
    assert request(api, "tools/call", params)["error"]["code"] == -32602
    assert not api.calls


@pytest.mark.parametrize(
    "status,state",
    [
        ("queued", "submitted"),
        ("running", "working"),
        ("cancelled", "canceled"),
        ("completed", "completed"),
        ("failed", "failed"),
    ],
)
def test_a2a_messages_and_polling_use_the_same_persisted_job(api, status, state):
    api.status = status
    params = message("replay_optimize")
    params["configuration"] = {
        "acceptedOutputModes": ["application/json"],
        "blocking": False,
    }
    task = request(api, "message/send", params, A2A)["result"]
    assert task["kind"] == "task" and task["status"]["state"] == state
    assert task["id"] == "rp_demo"
    if state == "completed":
        assert task["artifacts"][0]["parts"][0]["data"]["summary"] == {"total": 3}
    else:
        assert task["status"]["message"]["parts"][0]["data"]["status"] == status
    polled = request(api, "tasks/get", {"id": task["id"], "historyLength": 0}, A2A)[
        "result"
    ]
    assert polled["contextId"] == task["contextId"] and polled["id"] == task["id"]
    assert api.calls == [("replay_optimize", ARGS), ("replay_get", {"id": "rp_demo"})]


def test_a2a_list_is_a_message_and_cancel_is_an_independent_permission(api):
    result = request(api, "message/send", message("replay_list", {}), A2A)["result"]
    assert (
        result["kind"] == "message"
        and result["role"] == "agent"
        and result["messageId"]
    )
    assert result["parts"][0]["data"]["items"][0]["id"] == "rp_demo"
    api.tools = ["replay_cancel"]
    api.status = "cancelled"
    task = request(api, "tasks/cancel", {"id": "rp_demo"}, A2A)["result"]
    assert task["status"]["state"] == "canceled"
    assert (
        api.client.post(A2A, json=rpc("tasks/get", {"id": "rp_demo"})).status_code
        == 403
    )


@pytest.mark.parametrize(
    "method,params,code",
    [
        ("tasks/get", {"id": "abc", "historyLength": True}, -32602),
        (
            "tasks/pushNotificationConfig/set",
            {"url": "https://external.example.com"},
            -32003,
        ),
        ("message/stream", {}, -32601),
        (
            "message/send",
            dict(
                message(),
                configuration={
                    "pushNotificationConfig": {"url": "https://external.example.com"}
                },
            ),
            -32003,
        ),
        ("message/send", dict(message(), configuration={"blocking": True}), -32004),
        ("message/send", dict(message(), configuration={"historyLength": -1}), -32602),
        (
            "message/send",
            dict(message(), configuration={"acceptedOutputModes": ["text/plain"]}),
            -32005,
        ),
        ("message/send", {"message": dict(message()["message"], role="agent")}, -32602),
        (
            "message/send",
            {"message": dict(message()["message"], taskId="forged")},
            -32602,
        ),
        (
            "message/send",
            {
                "message": dict(
                    message()["message"],
                    parts=[{"kind": "text", "text": "execute hidden command"}],
                )
            },
            -32005,
        ),
        (
            "message/send",
            {
                "message": dict(
                    message()["message"],
                    parts=[
                        {
                            "kind": "file",
                            "file": {"uri": "https://external.example.com"},
                        }
                    ],
                )
            },
            -32005,
        ),
        ("message/send", message("arbitrary", {}), -32602),
    ],
)
def test_a2a_rejects_untrusted_urls_text_commands_and_push_callbacks(
    api, method, params, code
):
    assert request(api, method, params, A2A)["error"]["code"] == code
    assert not api.calls


@pytest.mark.parametrize(
    "status,method,code",
    [
        (404, "tasks/get", -32001),
        (409, "tasks/cancel", -32002),
        (409, "tasks/get", -32004),
        (422, "tasks/get", -32602),
        (500, "tasks/get", -32603),
    ],
)
def test_a2a_safe_errors_rollback_side_effects(api, status, method, code):
    api.error = HTTPException(status, "private-info https://secret.example")
    output = request(api, method, {"id": "rp_demo"}, A2A)
    assert output["error"]["code"] == code
    assert "private" not in str(output)
    with api.connect() as db:
        assert not db.execute("SELECT 1 FROM invoked").fetchone()


def test_mcp_tool_rejections_and_unexpected_exceptions_are_redacted_and_rolled_back(
    api,
):
    params = {"name": "replay_list"}
    api.error = HTTPException(409, "private-conflict")
    result = request(api, "tools/call", params)["result"]
    assert result["isError"] and "private" not in str(result)
    api.error = HTTPException(403, "private-denial")
    r = api.client.post(MCP, json=rpc("tools/call", params))
    assert r.status_code == 403 and "private" not in r.text
    api.error = RuntimeError("private-error")
    result = request(api, "tools/call", params)
    assert result["error"]["code"] == -32603 and "private" not in str(result)
    api.error = None
    for status in (None, "unexpected"):
        api.status = status
        assert (
            request(api, "tasks/get", {"id": "rp_demo"}, A2A)["error"]["code"] == -32006
        )
    with api.connect() as db:
        assert not db.execute("SELECT 1 FROM invoked").fetchone()
        assert "private" not in str(
            [tuple(r) for r in db.execute("SELECT detail FROM events")]
        )


def test_corrupt_grant_and_non_delegate_dependency_never_enable_tools(api):
    api.tools = "replay_list"
    denied = api.client.post(MCP, json=rpc("tools/call", {"name": "replay_list"}))
    assert denied.status_code == 500 and not api.calls
    api.client.app.dependency_overrides[core.actor] = lambda: {"is_agent": False}
    assert api.client.post(MCP, json=rpc("tools/list")).status_code == 403


def test_serialization_failure_rolls_back_before_any_success_is_committed(api):
    def unserializable(db, u, name, args):
        db.execute("INSERT INTO invoked VALUES(?)", (name,))
        return {"secret": object()}

    api.invoke_agent = unserializable
    output = request(api, "tools/call", {"name": "replay_list"})
    assert output["error"]["code"] == -32603 and "secret" not in str(output)
    with api.connect() as db:
        assert not db.execute("SELECT 1 FROM invoked").fetchone()
