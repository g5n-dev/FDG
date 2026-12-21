"""Account lifecycle, tenant isolation and UI delivery against disposable workspaces."""

from base64 import b64encode
from hashlib import sha256
import os
import runpy
import sqlite3

import pytest
from fastapi.testclient import TestClient

from fdg import frontend, main
from fdg.core import uid, dump
from tests.support import client_for

PASSWORD = "Fdg-test-2026!"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr(frontend, "EXPORT", tmp_path / "not-built")
    return main.create_app(tmp_path / "test.sqlite3", testing=True)


def ok(response):
    assert response.status_code == 200
    return response.json()


def login(client, password=PASSWORD, tenant="jc"):
    return client.post(
        "/api/login", json={"username": "fde", "password": password, "tenant": tenant}
    )


def delegate(client, app):
    grant = ok(
        client.post(
            "/api/delegates",
            json={"name": "质量观察", "hours": 1, "scopes": ["summary.read"]},
        )
    )
    bot = TestClient(app)
    bot.headers.update({"Authorization": "Bearer " + grant["key"]})
    assert ok(bot.get("/api/agent/tools"))["tenant"] == client.headers["X-Tenant"]
    return grant, bot


def test_password_rotation_reissues_session_and_revokes_all_tenant_grants(app):
    fde = client_for(app)
    other = client_for(app, tenant="hl")
    _, first = delegate(fde, app)
    _, second = delegate(other, app)
    token = fde.cookies.get("fdg")
    secret = uid("replacement-")
    for current, new in [(PASSWORD, PASSWORD), ("incorrect", secret)]:
        assert (
            fde.post("/api/password", json={"current": current, "new": new}).status_code
            == 400
        )
    assert first.get("/api/agent/tools").status_code == 200
    assert other.get("/api/session").status_code == 200
    response = fde.post("/api/password", json={"current": PASSWORD, "new": secret})
    fresh = ok(response)
    assert (
        fresh["csrf"] != fde.headers["X-CSRF-Token"] and fde.cookies.get("fdg") != token
    )
    for bot in first, second:
        assert bot.get("/api/agent/tools").status_code == 401
    assert other.get("/api/session").status_code == 401
    assert login(TestClient(app)).status_code == 401
    assert login(TestClient(app), secret, "hl").status_code == 200
    assert fde.post("/api/logout").status_code == 403
    fde.headers.update({"X-CSRF-Token": fresh["csrf"]})
    assert ok(fde.post("/api/logout"))["ok"]
    assert fde.get("/api/session").status_code == 401
    audit = ok(
        client_for(app, "auditor").get("/api/audit", params={"q": "session.password"})
    )
    assert len(audit) == 1 and audit[0]["actor"] == "fde"
    assert secret not in str(audit) and PASSWORD not in str(audit)


def test_cross_tenant_removal_does_not_revoke_unrelated_sessions(app):
    home = client_for(app)
    away = client_for(app, tenant="hl")
    admin = client_for(app, "admin")
    grant, bot = delegate(home, app)
    _, observer = delegate(away, app)
    assert away.delete("/api/delegates/" + grant["id"]).status_code == 404
    assert admin.delete("/api/members/missing").status_code == 404
    assert ok(admin.delete("/api/members/fde"))["ok"]
    assert home.get("/api/session").status_code == 401
    assert bot.get("/api/agent/tools").status_code == 401
    assert login(TestClient(app)).status_code == 403
    assert away.post("/api/switch", json={"tenant": "jc"}).status_code == 403
    assert [x["id"] for x in ok(away.get("/api/dashboard"))["portfolio"]] == ["hl"]
    assert ok(observer.get("/api/agent/tools"))["tenant"] == "hl"
    for user, role, status in [
        ("admin", "fde", 403),
        ("not-found", "fde", 404),
        ("fde", "owner", 409),
        ("fde", "fde", 200),
        ("fde", "fde", 409),
    ]:
        assert (
            admin.post(
                "/api/members", json={"username": user, "existing": True, "role": role}
            ).status_code
            == status
        )
    assert home.get("/api/session").status_code == 401
    assert bot.get("/api/agent/tools").status_code == 401
    assert ok(client_for(app).get("/api/workspace"))["members"] == []


def test_changed_membership_invalidates_active_session_and_agent(app):
    fde = client_for(app)
    _, bot = delegate(fde, app)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='auditor' WHERE user_id='fde' AND tenant='jc'"
        )
    assert fde.get("/api/session").status_code == 401
    assert bot.get("/api/agent/tools").status_code == 403
    assert ok(login(TestClient(app)))["user"]["role"] == "auditor"


@pytest.mark.parametrize("rotation", [True, False])
def test_password_changed_between_verification_and_commit(app, monkeypatch, rotation):
    client = client_for(app)
    verify = main.verify
    changed = uid("reset-")

    def reset_after_verify(encoded, plaintext):
        valid = verify(encoded, plaintext)
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE users SET password_hash=? WHERE id='fde'",
                (main.hasher.hash(changed),),
            )
        return valid

    with monkeypatch.context() as patch:
        patch.setattr(main, "verify", reset_after_verify)
        if rotation:
            response = client.post(
                "/api/password", json={"current": PASSWORD, "new": uid()}
            )
            assert response.status_code == 409
        else:
            response = login(TestClient(app))
            assert response.status_code == 401
        assert "set-cookie" not in response.headers
    assert login(TestClient(app), changed).status_code == 200


def test_native_without_export_and_missing_chunk_are_noncacheable(app):
    client = TestClient(app)
    root = client.get("/")
    assert root.status_code == 200 and "/assets/app.js" in root.text
    assert root.headers["cache-control"] == "no-store"
    assert "script-src 'self';" in root.headers["content-security-policy"]
    for asset in ["base.css", "app.js", "optimization.js"]:
        result = client.get("/assets/" + asset)
        assert (
            result.status_code == 200 and result.headers["cache-control"] == "no-store"
        )
        assert result.headers["x-content-type-options"] == "nosniff"
    for path in [
        "/_next/static/missing.js",
        "/frontend/package.json",
        "/initial-accounts.txt",
    ]:
        missing = client.get(path)
        assert (
            missing.status_code == 404
            and missing.headers["cache-control"] == "no-store"
        )


def test_next_fixture_script_csp_cache_and_native_override(tmp_path, monkeypatch):
    export = tmp_path / "out"
    static = export / "_next" / "static"
    static.mkdir(parents=True)
    page = export / "index.html"
    source = "self.bootstrap = '本地';"
    page.write_text(
        f'<script>{source}</script><script src="/_next/static/a.js">ignored</script><script>{source}</script>'
    )
    (static / "a.js").write_text("self.ready = true;")
    monkeypatch.setattr(frontend, "EXPORT", export)
    monkeypatch.setenv("FDG_FRONTEND", "next")

    def create(name):
        return TestClient(main.create_app(tmp_path / name, testing=True))

    client = create("next.sqlite3")

    def policy():
        response = client.get("/")
        assert response.headers["cache-control"] == "no-store"
        assert response.headers["x-frame-options"] == "DENY"
        return (
            response.headers["content-security-policy"]
            .split("script-src ")[1]
            .split(";")[0]
        )

    signature = b64encode(sha256(source.encode()).digest()).decode()
    assert policy() == f"'self' 'sha256-{signature}'"
    js = client.get("/_next/static/a.js")
    assert js.status_code == 200 and "immutable" in js.headers["cache-control"]
    unchanged = client.get(
        "/_next/static/a.js", headers={"If-None-Match": js.headers["etag"]}
    )
    assert (
        unchanged.status_code == 304
        and "immutable" in unchanged.headers["cache-control"]
    )
    assert client.get("/_next/static/absent.js").headers["cache-control"] == "no-store"
    assert client.get("/api/health").headers["cache-control"] == "no-store"
    modified = page.stat().st_mtime_ns + 2_000_000_000
    page.write_text('<script src="/_next/static/a.js"></script>')
    os.utime(page, ns=(modified, modified))
    assert policy() == "'self'"
    monkeypatch.setenv("FDG_FRONTEND", "native")
    assert "/assets/app.js" in create("native.sqlite3").get("/").text


def test_cli_keeps_local_boundary_and_private_file_mode(tmp_path, monkeypatch, capsys):
    import asyncio
    import socket
    import uvicorn

    calls = []
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    monkeypatch.setenv("FDG_PORT", str(port))
    monkeypatch.setenv("FDG_DATA_DIR", str(tmp_path))

    async def ready(server, sockets):
        # Stand in for ASGI lifespan. Do not run the cached default app.
        assert server.data == tmp_path and not capsys.readouterr().out
        (tmp_path / "initial-accounts.txt").touch()
        server.started = True

    def run(server, sockets):
        (listener,) = sockets
        assert listener.getsockname() == ("127.0.0.1", port)
        listener.settimeout(2)
        with socket.create_connection(listener.getsockname(), timeout=2) as client:
            connection, peer = listener.accept()
            with connection:
                assert peer == client.getsockname()
        config = server.config
        calls.append(
            (
                config.app,
                {
                    name: getattr(config, name)
                    for name in ("host", "port", "access_log", "proxy_headers")
                },
            )
        )
        assert config.workers == 1
        asyncio.run(server.startup(sockets=sockets))

    monkeypatch.setattr(uvicorn.Server, "startup", ready)
    monkeypatch.setattr(uvicorn.Server, "run", run)
    mask = os.umask(0o077)
    try:
        with pytest.raises(SystemExit) as result:
            runpy.run_module("fdg.__main__", run_name="__main__")
        assert result.value.code == 0
        assert os.umask(mask) == 0o077
    finally:
        os.umask(mask)
    assert calls == [
        (
            "fdg.main:app",
            dict(host="127.0.0.1", port=port, access_log=False, proxy_headers=False),
        )
    ]
    out = capsys.readouterr().out
    assert "initial-accounts.txt" in out and f"http://127.0.0.1:{port}" in out


def test_session_guards_and_audit_pagination_limits(app):
    client = TestClient(app, base_url="https://testserver")
    result = login(client)
    assert result.status_code == 200
    cookie = result.headers["set-cookie"].lower()
    assert all(attr in cookie for attr in ["httponly", "samesite=strict", "secure"])
    client.headers.update({"X-Tenant": "jc", "X-CSRF-Token": result.json()["csrf"]})
    for length in ["invalid", str(12 * 1024 * 1024 + 1)]:
        assert (
            client.post("/api/logout", headers={"Content-Length": length}).status_code
            == 413
        )
    assert client.get("/api/session").status_code == 200
    for cursor in [-1, 2**63]:
        assert client.get("/api/audit", params={"before": cursor}).status_code == 422
    assert ok(client.get("/api/audit", params={"before": 0})) == []
    assert ok(client.get("/api/audit", params={"before": 2**63 - 1}))


@pytest.mark.parametrize(
    "code,expected",
    [
        (sqlite3.SQLITE_BUSY, 503),
        (sqlite3.SQLITE_LOCKED, 503),
        (sqlite3.SQLITE_ERROR, 500),
    ],
)
def test_storage_contention_only_advertises_retry_when_safe(app, code, expected):
    def unavailable():
        error = sqlite3.OperationalError("synthetic storage event")
        error.sqlite_errorcode = code
        raise error

    app.dependency_overrides[main.get_db] = unavailable
    response = TestClient(app, raise_server_exceptions=False).get("/api/health")
    assert response.status_code == expected
    assert response.headers.get("retry-after") == ("1" if expected == 503 else None)
    assert "synthetic storage event" not in response.text


def test_io_target_restrictions_apply_to_both_entry_points(app):
    admin = client_for(app, "admin", "hl")
    baseline = ok(admin.get("/api/workspace"))["targets"]
    for kind in ["business", "result"]:
        data = {"kind": kind, "name": "内部台账"}
        assert admin.post("/api/targets", json={**data, "mode": "io"}).status_code in (
            403,
            409,
        )
        if kind == "business":
            assert admin.post("/api/capabilities/targets", json=data).status_code == 403
    assert ok(admin.get("/api/workspace"))["targets"] == baseline


def test_tool_directory_validation_and_scope_enforcement(app):
    fde = client_for(app)
    path = "/api/capabilities/discover"
    manifest = {"kind": "PluginManifest", "protocol": "fdg/0.1"}
    invalid = [
        [],
        {"result": None},
        {"tools": [None]},
        {"tools": []},
        {"tools": [{"name": "same"}] * 2},
        {"openapi": "3.1.0"},
        {"openapi": "3", "paths": {"/x": {"get": False}}},
        {"swagger": "2", "paths": {"/x": {"get": {"parameters": None}}}},
        manifest,
        {**manifest, "provides": [None]},
        {**manifest, "provides": [{}]},
        {"other": True},
    ]
    for source in invalid:
        assert fde.post(path, json={"text": dump(source)}).status_code == 422
    source = {
        "openapi": "3.1.0",
        "paths": {
            "/skip": None,
            "/events": {"parameters": [], "get": {"operationId": "orderEvents"}},
        },
    }
    text = dump(source)
    spec = ok(fde.post(path, json={"text": text}))
    params = {
        "name": "业务台账",
        "text": text,
        "source_digest": spec["digest"],
        "operation": "orderEvents",
        "revision": "1.0.0",
        "target": "service",
        "capability": "booking.read_events@1",
    }
    assert fde.post("/api/capabilities/plugins", json=params).status_code == 403
    assert (
        fde.post(
            "/api/capabilities/plugins",
            json={**params, "capability": "conversation.read_turns@1"},
        ).status_code
        == 422
    )
    mcp = {
        "tools": [
            {
                "name": "getTurns",
                "inputSchema": {"properties": {"sample": {}, "invalid name": {}}},
            },
            {"name": "plain", "inputSchema": None},
            {"name": "other", "inputSchema": {}},
        ]
    }
    preview = ok(fde.post(path, json={"text": dump(mcp)}))
    assert [item["fields"] for item in preview["operations"]] == [["sample"], [], []]
    assert client_for(app, "expert1").post(path, json={"text": text}).status_code == 403


def test_fallback_evaluation_obeys_scope_and_versioned_fields(app):
    fde = client_for(app)
    with app.state.connect(write=True) as db:
        for rev, exp in enumerate(
            [{}, {"业务状态": "已确认"}, {"预期回复": "已确认预约城西店。"}], 1
        ):
            db.execute(
                "INSERT INTO gold VALUES(?,?,?,?,?,?,?,?)",
                (uid(), "jc", "MC-03", rev, dump(exp), "{}", "test", "2026-01-01"),
            )
    path = "/api/samples/MC-03/evaluate"
    body = {"gold_version": 2, "sample_revision": 1}
    assert fde.post(path, json={**body, "gold_version": 1}).status_code == 409
    for fields in (["业务状态", "业务状态"], ["未知字段"]):
        assert fde.post(path, json={**body, "fields": fields}).status_code == 422
    trial = ok(fde.post(path + "/preview", json={**body, "fields": ["业务状态"]}))
    assert trial["draft"] and trial["report"]["passed"] == 1
    assert not ok(fde.get("/api/samples/MC-03"))["history"]
    full = ok(fde.post(path, json={**body, "operation_id": "trial-full"}))
    assert ok(fde.post(path, json={**body, "operation_id": "trial-full"})) == full
    io = ok(fde.post(path, json={**body, "mode": "io"}))
    params = {"left": io["id"], "right": full["id"]}
    comparison = ok(fde.get("/api/evaluations/compare", params=params))
    assert comparison["only_right"] == 1 and comparison["common"] == 0
    assert (
        client_for(app, tenant="hl")
        .get("/api/evaluations/compare", params=params)
        .status_code
        == 404
    )
    reply = ok(fde.post(path, json={**body, "gold_version": 3}))
    assert reply["report"]["passed"] == 1
    assert (
        fde.get(
            "/api/evaluations/compare", params={**params, "left": reply["id"]}
        ).status_code
        == 409
    )


def test_agent_batch_invalid_read_rolls_back_case_and_receipt(app):
    fde = client_for(app)
    for scopes in [["summary.read"] * 2, ["not.available"]]:
        assert (
            fde.post(
                "/api/delegates",
                json={"name": "验证授权", "hours": 1, "scopes": scopes},
            ).status_code
            == 422
        )
    cmd = {
        "operation_id": "case-atomic",
        "tool": "case.create",
        "arguments": {
            "sample_id": "MC-01",
            "title": "跟进预约",
            "reason": "需要有效时点回执",
        },
    }
    path = "/api/agent/batch"
    assert fde.post(path, json={"operations": [cmd, cmd]}).status_code == 422
    for tool, args in [
        ("sample.list", {"tenant": "hl"}),
        ("evaluation.run", {}),
        ("case.create", {}),
    ]:
        op = {"operation_id": uid(), "tool": tool, "arguments": args}
        assert fde.post(path, json={"operations": [cmd, op]}).status_code == 422
        assert not ok(fde.get("/api/cases"))
    result = ok(fde.post(path, json={"operations": [cmd]}))
    assert ok(fde.post(path, json={"operations": [cmd]})) == result
    cid = result["results"][0]["id"]
    assert (
        len(ok(fde.get("/api/cases", params={"q": "跟进", "state": "new", "id": cid})))
        == 1
    )
    assert ok(fde.get("/api/cases", params={"q": "%"})) == []
    assert not ok(fde.get("/api/samples", params={"q": "_"}))
    owned = client_for(app, "owner")
    body = {
        "field": "constructor",
        "method": "exact",
        "previous": 0,
        "rationale": "保留字段检查",
    }
    assert owned.post("/api/rubrics", json=body).status_code == 422
