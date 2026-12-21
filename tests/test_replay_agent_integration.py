"""Delegated control against the real app, SQLite grants and OS-isolated replay worker."""

import json
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from fdg import replay_engine
from fdg.core import digest
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import cycles, ok, project
from tests.test_voice_quality import conflict

MCP = "/api/agent/replay/mcp"
A2A = "/api/agent/replay/a2a"
ALL = [
    "replay_list",
    "replay_get",
    "replay_report",
    "replay_run",
    "replay_optimize",
    "replay_cancel",
]
PRIVATE = "专用标记甲"
TITLE = "内部私有模板"
TRANSCRIPT = "请查一下进度" + PRIVATE
RULES = [{"intent": "错误样例", "keywords": ["查一下", "私有候选关键词"]}]


@pytest.fixture
def env(monkeypatch):
    # No service startup or telemetry. Advance the real worker one step at a
    # time so expiry/revocation happen before a known lease checkpoint.
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    app = fresh_app()
    clients = []
    try:
        owner = client_for(app)
        clients.append(owner)
        contract = project(owner)
        base = cycles(contract).removesuffix("/cycles")
        yield SimpleNamespace(
            app=app,
            owner=owner,
            clients=clients,
            contract=contract,
            path=base + "/replays",
            rules=base + "/intents",
            connect=app.state.connect,
        )
    finally:
        for client in clients:
            client.close()
        app.state.tmpdir.cleanup()


def drain(env):
    for _ in range(40):
        if not replay_engine.run_once(env.connect):
            return
    pytest.fail("评测在预定的步骤数内没有结束")


def detail(env, task):
    return ok(env.owner.get(env.path + "/" + task))


def template(env, operation="seed-template-01", **overrides):
    plan = {
        "name": TITLE,
        "checks": ["intent"],
        "operation": operation,
        "batch_size": 25,
        **overrides,
    }
    task = ok(env.owner.post(env.path, json=plan))
    drain(env)
    done = detail(env, task["id"])
    assert done["task"]["status"] == "completed", done["task"]["error"]
    return done


def grant(env, task, tools=ALL):
    return ok(
        env.owner.post(
            env.path + "/assistant/grants",
            json={
                "name": "评测集成委托",
                "template_id": task,
                "hours": 1,
                "tools": tools,
            },
        )
    )


def agent(env, token):
    client = TestClient(
        env.app,
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
        },
    )
    env.clients.append(client)
    return client


def rpc(bot, path, method, params, *, status=200, number=1):
    response = bot.post(
        path, json={"jsonrpc": "2.0", "id": number, "method": method, "params": params}
    )
    assert response.status_code == status, response.text[:400]
    if status != 200:
        return response.json()
    body = response.json()
    assert body["jsonrpc"] == "2.0" and body["id"] == number
    return body


def mcp(bot, name, arguments=None, *, status=200):
    result = rpc(
        bot,
        MCP,
        "tools/call",
        {"name": name, "arguments": arguments or {}},
        status=status,
    )
    if status != 200:
        return result
    value = result["result"]
    assert (
        not value["isError"]
        and json.loads(value["content"][0]["text"]) == value["structuredContent"]
    )
    return value["structuredContent"]


def a2a(bot, tool, args, *, status=200):
    return rpc(
        bot,
        A2A,
        "message/send",
        {
            "message": {
                "kind": "message",
                "role": "user",
                "messageId": "msg-1",
                "parts": [{"kind": "data", "data": {"tool": tool, "arguments": args}}],
            }
        },
        status=status,
    )


def assert_private(result, *hidden):
    text = json.dumps(result, ensure_ascii=False)
    for word in (
        PRIVATE,
        TITLE,
        "错误样例",
        "私有候选关键词",
        "preview-email",
        "preview-feishu",
        '"channels"',
        '"plan"',
        '"suggested_rules"',
        '"actor"',
        '"keywords"',
        '"segments"',
        '"delegate_id"',
        '"deliveries"',
        '"external_id"',
        *hidden,
    ):
        assert word not in text


def test_real_mcp_a2a_one_action_one_job_redacted_report_no_side_effects(env):
    raw = conflict(env.owner, env.contract, "external-private", TRANSCRIPT, "进度查询")
    ok(
        env.owner.post(
            env.path + "/subscriptions",
            json={"channel_id": "preview-feishu", "event": "all"},
        )
    )
    original = template(
        env, channels=["preview-email"], candidate=RULES, min_accuracy=0
    )
    key = original["task"]["id"]
    assert original["items"][0]["turns"][0]["text"] == TRANSCRIPT
    assert {x["channel_id"] for x in original["deliveries"]} == {
        "preview-email",
        "preview-feishu",
    }
    assert original["task"]["summary"]["regressed"] == 1
    signed = grant(env, key)
    bot = agent(env, signed["key"])
    assistant = ok(env.owner.get(env.path + "/assistant"))
    assert signed["key"] not in json.dumps(assistant)
    with env.connect() as db:
        assert db.execute(
            "SELECT hash FROM delegates WHERE id=?", (signed["id"],)
        ).fetchone()[0] == digest(signed["key"])
    handshake = rpc(
        bot,
        MCP,
        "initialize",
        {
            "protocolVersion": "2025-06-18",
            "clientInfo": {"name": "integration", "version": "1"},
            "capabilities": {},
        },
    )
    assert handshake["result"]["protocolVersion"] == "2025-06-18"
    bot.headers["MCP-Protocol-Version"] = "2025-06-18"
    assert (
        bot.post(
            MCP, json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).status_code
        == 202
    )
    args = {"template_id": key, "operation": "agent-first-run"}
    child = mcp(bot, "replay_run", args)
    assert child["status"] == "queued"
    retried = a2a(bot, "replay_run", args)["result"]
    assert retried["id"] == child["id"] and retried["status"]["state"] == "submitted"
    assert a2a(bot, "replay_optimize", args)["error"]["code"] == -32004
    drain(env)
    row = detail(env, child["id"])
    assert row["task"]["plan"]["candidate"] == RULES
    assert row["task"]["plan"]["channels"] == [] and not row["deliveries"]
    assert row["task"]["status"] == "completed" and row["task"]["verdict"] == "fail"
    polled = rpc(bot, A2A, "tasks/get", {"id": child["id"]})["result"]
    assert polled["status"]["state"] == "completed"
    report = mcp(bot, "replay_report", {"id": child["id"]})
    assert polled["artifacts"][0]["parts"][0]["data"]["summary"] == report["summary"]
    assert report["summary"]["regressed"] == 1 and "退化 1 轮" in report["report"]
    assert mcp(bot, "replay_run", args)["id"] == child["id"]
    listing = mcp(bot, "replay_list")
    assert {x["id"] for x in listing["items"]} == {key, child["id"]}
    assert_private(
        [listing, child, retried, polled, report, mcp(bot, "replay_get", {"id": key})],
        raw["id"],
        "external-private",
        signed["key"],
        signed["id"],
    )
    assert bot.get(env.path + "/" + key).status_code == 403
    with env.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM replay_jobs").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT COUNT(*) FROM replay_outbox WHERE job=?", (child["id"],)
            ).fetchone()[0]
            == 0
        )
        assert db.execute("SELECT COUNT(*) FROM voice_rules").fetchone()[0] == 0
        assert not any(
            signed["key"] in e[0] for e in db.execute("SELECT detail FROM events")
        )


@pytest.mark.parametrize("reason", ["revoked", "expired"])
def test_revocation_and_expiry_block_new_and_inflight_work(env, reason):
    conflict(env.owner, env.contract, "limited-actor", TRANSCRIPT, "进度查询")
    key = template(env)["task"]["id"]
    signed = grant(env, key)
    bot = agent(env, signed["key"])
    child = mcp(bot, "replay_run", {"template_id": key, "operation": "inflight-step"})
    assert replay_engine.run_once(env.connect)
    assert mcp(bot, "replay_get", {"id": child["id"]})["status"] == "running"
    if reason == "revoked":
        ok(env.owner.post(env.path + "/assistant/grants/" + signed["id"] + "/revoke"))
    else:
        with env.connect(write=True) as db:
            db.execute(
                "UPDATE delegates SET expires='2000-01-01T00:00:00+00:00' WHERE id=?",
                (signed["id"],),
            )
    rpc(bot, A2A, "tasks/get", {"id": child["id"]}, status=401)
    rpc(bot, MCP, "tools/list", {}, status=401)
    drain(env)
    stopped = detail(env, child["id"])
    assert stopped["task"]["status"] == "failed"
    assert not stopped["deliveries"] and not stopped["task"]["report"]


def test_only_granted_template_and_own_children_are_visible_or_cancelable(env):
    conflict(env.owner, env.contract, "one-owner", TRANSCRIPT, "进度查询")
    key = template(env, checks=["timing"])["task"]["id"]
    other = template(env, "seed-another-02")["task"]["id"]
    reader = agent(env, grant(env, key, ["replay_get"])["key"])
    tools = rpc(reader, MCP, "tools/list", {})["result"]["tools"]
    assert [t["name"] for t in tools] == ["replay_get"]
    assert mcp(reader, "replay_get", {"id": key})["id"] == key
    a2a(
        reader,
        "replay_run",
        {"template_id": key, "operation": "blocked-run"},
        status=403,
    )
    mcp(reader, "replay_report", {"id": key}, status=403)
    normal = ok(
        env.owner.post(
            "/api/delegates",
            json={"name": "非评测委托", "hours": 1, "scopes": ["sample.list"]},
        )
    )
    rpc(agent(env, normal["key"]), MCP, "tools/list", {}, status=403)
    first = agent(env, grant(env, key)["key"])
    second = agent(env, grant(env, key)["key"])
    mcp(
        first,
        "replay_run",
        {"template_id": other, "operation": "not-this-template"},
        status=403,
    )
    assert rpc(first, A2A, "tasks/get", {"id": other})["error"]["code"] == -32001
    rpc(first, A2A, "tasks/cancel", {"id": key}, status=403)
    args = {"template_id": key, "operation": "unique-agent-action"}
    child = a2a(first, "replay_run", args)["result"]["id"]
    assert detail(env, child)["task"]["plan"]["checks"] == ["timing"]
    assert mcp(second, "replay_list")["items"][0]["id"] == key
    assert len(mcp(second, "replay_list")["items"]) == 1
    for method in ("tasks/get", "tasks/cancel"):
        assert rpc(second, A2A, method, {"id": child})["error"]["code"] == -32001
    collision = rpc(
        second, MCP, "tools/call", {"name": "replay_run", "arguments": args}
    )["result"]
    assert collision["isError"] and child not in str(collision)
    cancelled = rpc(first, A2A, "tasks/cancel", {"id": child})["result"]
    assert cancelled["status"]["state"] == "canceled"
    assert mcp(first, "replay_cancel", {"id": child})["status"] == "cancelled"
    assert not replay_engine.run_once(env.connect)
    assert detail(env, key)["task"]["status"] == "completed"


def test_new_holdout_family_masks_grant_and_stops_queued_agent_job(env):
    raw = conflict(env.owner, env.contract, "protected", TRANSCRIPT, "进度查询")
    key = template(env)["task"]["id"]
    bot = agent(env, grant(env, key)["key"])
    child = mcp(bot, "replay_run", {"template_id": key, "operation": "before-holdout"})
    with env.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.family','private-replay-family') WHERE tenant='jc' AND id=?",
            (raw["sample_id"],),
        )
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.family','private-replay-family','$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    for path, method, params in [
        (MCP, "tools/list", {}),
        (A2A, "tasks/get", {"id": key}),
    ]:
        err = rpc(bot, path, method, params, status=404)
        assert_private(err, key, raw["id"])
    drain(env)
    assert env.owner.get(env.path + "/" + child["id"]).status_code == 404
    with env.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM replay_jobs WHERE id=?", (child["id"],)
            ).fetchone()[0]
            == "failed"
        )


def test_automatic_candidate_cannot_publish_after_regression_outside_search_batch(env):
    # The OS worker searches the first 25 labelled calls. The same collision
    # has a different verified answer on the 26th, outside that search window.
    for n in range(26):
        conflict(
            env.owner,
            env.contract,
            f"collision-{n:02}",
            PRIVATE + "投诉退款",
            "退费退款" if n < 25 else "投诉",
        )
    baseline = ok(env.owner.get(env.rules))
    key = template(env, min_accuracy=0)["task"]["id"]
    bot = agent(env, grant(env, key)["key"])
    args = {"template_id": key, "operation": "agent-search-01"}
    child = a2a(bot, "replay_optimize", args)["result"]
    assert mcp(bot, "replay_optimize", args)["id"] == child["id"]
    drain(env)
    report = mcp(bot, "replay_report", {"id": child["id"]})
    assert report["status"] == "completed" and report["verdict"] == "fail"
    summary = report["summary"]
    assert (
        summary["calls"],
        summary["known"],
        summary["fixed"],
        summary["regressed"],
    ) == (26, 26, 25, 1)
    assert summary["candidate_accuracy"] > summary["accuracy"]
    assert_private(report, "投诉退款")
    detail_row = detail(env, child["id"])
    assert detail_row["task"]["suggested_rules"] != baseline["rules"]
    assert "禁止自动应用" in detail_row["task"]["optimization"]
    assert not detail_row["deliveries"]
    assert ok(env.owner.get(env.rules)) == baseline
    with env.connect() as db:
        for table in ("voice_rules", "voice_intent_fixes", "voice_pending_retests"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0
