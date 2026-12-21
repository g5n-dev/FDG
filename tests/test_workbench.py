from concurrent.futures import ThreadPoolExecutor
import json
from datetime import datetime, timezone
import pytest
from fastapi.testclient import TestClient

from fdg.core import uid
from fdg.main import create_app
from fdg.trajectory import difference, matches
from tests.support import fresh_app, client_for


@pytest.fixture
def app():
    a = fresh_app()
    yield a
    a.state.tmpdir.cleanup()


def ok(r):
    assert r.status_code == 200, r.text[:500]
    return r.json()


def test_initial_private_credential_file_and_restart(tmp_path):
    db = tmp_path / "real.sqlite3"
    with TestClient(create_app(db)) as c:
        assert ok(c.get("/api/health"))["status"] == "ok"
        path = tmp_path / "initial-accounts.txt"
        assert path.stat().st_mode & 0o077 == 0
        body = path.read_text()
        pw = {s.split("\t")[0]: s.split("\t")[-1] for s in body.splitlines()[2:]}
        assert len(set(pw.values())) == len(pw) >= 10
        assert (
            c.post(
                "/api/login", json={"username": "fde", "password": "Fdg-test-2026!"}
            ).status_code
            == 401
        )
        assert (
            ok(c.post("/api/login", json={"username": "fde", "password": pw["fde"]}))[
                "user"
            ]["tenant"]
            == "jc"
        )
        for p in [
            "/var/initial-accounts.txt",
            "/assets/../var/initial-accounts.txt",
            "/fdg/main.py",
        ]:
            assert c.get(p).status_code == 404
    with TestClient(create_app(db)) as c:
        assert path.read_text() == body
        assert "frame-ancestors" in c.get("/").headers["content-security-policy"]


def test_authentication_and_csrf(app):
    c = TestClient(app)
    assert c.get("/api/dashboard").status_code == 401
    assert c.post("/api/login", json={}).status_code == 422
    assert (
        c.post(
            "/api/login", json={}, headers={"Origin": "https://wrong.test"}
        ).status_code
        == 403
    )
    assert (
        c.get("/api/health", headers={"Host": "not-local.example"}).status_code == 400
    )
    user = ok(
        c.post("/api/login", json={"username": "fde", "password": "Fdg-test-2026!"})
    )
    assert user["user"]["tenant"] == "jc"
    assert c.get("/api/samples").status_code == 409
    assert c.post("/api/switch", json={"tenant": "hl"}).status_code == 403
    c.headers.update({"X-CSRF-Token": user["csrf"], "X-Tenant": "jc"})
    assert c.post("/api/switch", json={"tenant": "fake"}).status_code == 403
    new = ok(c.post("/api/switch", json={"tenant": "hl"}))
    assert c.get("/api/samples").status_code == 409
    assert c.post("/api/switch", json={"tenant": "jc"}).status_code == 403
    c.headers.update({"X-CSRF-Token": new["csrf"], "X-Tenant": "hl"})
    assert len(ok(c.get("/api/samples"))) == 1
    assert ok(c.get("/api/samples/MC-01"))["sample"]["trace"] == {}
    assert c.get("/api/samples/MC-02").status_code == 404
    assert (
        c.post(
            "/api/samples/MC-01/evaluate",
            json={"gold_version": 1, "sample_revision": 1},
        ).status_code
        == 403
    )
    assert ok(c.post("/api/logout"))["ok"]
    assert c.get("/api/session").status_code == 401


def test_default_workspaces_reflect_customer_service_and_quality_access(app):
    operator = client_for(app)
    auditor = client_for(app, tenant="hl")
    for client, name, industry, mode, targets in [
        (
            operator,
            "智能客服运营",
            "智能客服",
            "full",
            {"service": ("客服平台", "io"), "booking": ("业务工单与预约结果", "full")},
        ),
        (auditor, "智能质检中心", "智能质检", "io", {"service": ("客服平台", "io")}),
    ]:
        user = ok(client.get("/api/session"))["user"]
        assert (user["tenant_name"], user["industry"], user["mode"]) == (
            name,
            industry,
            mode,
        )
        items = ok(client.get("/api/workspace"))["targets"]
        assert {item["id"]: (item["name"], item["mode"]) for item in items} == targets
    full = ok(operator.get("/api/samples/MC-01"))["sample"]
    limited = ok(auditor.get("/api/samples/MC-01"))["sample"]
    assert full["trace"]["checkpoints"] and full["meta"]["status"] == "PENDING"
    assert limited["trace"] == {} and limited["meta"]["status"] == "UNKNOWN"
    assert (
        full["chat"][0]["text"]
        == limited["chat"][0]["text"]
        == "帮我约一次客服回访，周六上午九点。"
    )
    assert "质检" in limited["title"]
    assert (
        full["chat"][2]["text"]
        == limited["chat"][2]["text"]
        == "往后推一天，还是这个点。"
    )


def test_scoped_tenant_provisioning(app):
    c = client_for(app, "admin")
    body = {"name": "临时零售项目", "mode": "io", "industry": "零售"}
    ident = ok(c.post("/api/tenants", json=body))["id"]
    assert c.post("/api/tenants", json=body).status_code == 409
    assert client_for(app).post("/api/tenants", json=body).status_code == 403
    new = client_for(app, "admin", ident)
    assert len(ok(new.get("/api/workspace"))["members"]) == 1
    assert (
        new.post(
            "/api/targets", json={"kind": "business", "mode": "full", "name": "测试"}
        ).status_code
        == 409
    )
    ok(
        new.post(
            "/api/targets", json={"kind": "service", "mode": "io", "name": "样本导入"}
        )
    )
    assert new.get("/api/samples").status_code == 403
    ok(
        new.post(
            "/api/members", json={"username": "fde", "role": "fde", "existing": True}
        )
    )
    employee = client_for(app, "fde", ident)
    assert ok(employee.get("/api/samples")) == []
    created = ok(
        new.post(
            "/api/members",
            json={"username": "new.expert", "name": "新专家", "role": "expert"},
        )
    )
    c2 = TestClient(app)
    assert (
        ok(
            c2.post(
                "/api/login",
                json={
                    "username": "new.expert",
                    "password": created["initial_password"],
                },
            )
        )["user"]["role"]
        == "expert"
    )
    assert new.delete("/api/members/admin").status_code == 403
    assert (
        new.post(
            "/api/members",
            json={"username": "broken", "name": "新用户", "role": "superadmin"},
        ).status_code
        == 422
    )
    ok(new.delete("/api/members/" + created["id"]))
    assert c2.get("/api/session").status_code == 401
    assert (
        new.post(
            "/api/members",
            json={"username": "new.expert", "existing": True, "role": "owner"},
        ).status_code
        == 409
    )
    assert "initial_password" not in json.dumps(ok(new.get("/api/audit")))


def test_case_lifecycle_conflict_and_verified_closure(app):
    c = client_for(app)
    issue = {"sample_id": "MC-01", "title": "日期误报", "reason": "第二轮日期未更新"}
    cid = ok(c.post("/api/cases", json=issue))["id"]
    path = "/api/cases/" + cid

    def move(v, s):
        return c.post(path, json={"version": v, "state": s, "note": "核实后重新评测。"})

    assert move(1, "closed").status_code == 409
    assert ok(move(1, "diagnosis"))["version"] == 2
    assert move(1, "verification").status_code == 409
    assert ok(move(2, "verification"))["version"] == 3
    assert move(3, "closed").status_code == 409
    assert client_for(app, "fde", "hl").get("/api/cases").json() == []
    args = {"sample_revision": 1, "gold_version": 1}
    ok(c.post("/api/samples/MC-01/evaluate", json=args))
    assert move(3, "closed").status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET trace=replace(trace,'周六','周日'), meta=replace(meta,'周六','周日'),revision=2 WHERE tenant='jc' AND id='MC-01'"
        )
    assert c.post("/api/samples/MC-01/evaluate", json=args).status_code == 409
    args["sample_revision"] = 2
    assert ok(c.post("/api/samples/MC-01/evaluate", json=args))["report"]["passed"] == 3
    assert ok(move(3, "closed"))["version"] == 4
    assert ok(move(4, "diagnosis"))["version"] == 5
    assert len(ok(c.get("/api/cases"))[0]["history"]) == 5


def test_feedback_link_does_not_leak_and_is_idempotent(app):
    fde = client_for(app)
    visitor = TestClient(app)
    path = "/api/samples/MC-01/service-link"

    def issue():
        return "/api/service/" + ok(fde.post(path))["token"]

    old = issue()
    url = issue()
    assert visitor.get(old).status_code == 404
    view = ok(visitor.get(url))
    assert set(view) == {"outcome", "receipt"} and view["receipt"] is None
    data = {
        "effort": "跳过",
        "comment": "请再核实一下。",
        "followup": True,
        "operation": uid(),
    }
    a = ok(visitor.post(url, json=data))
    assert a == ok(visitor.post(url, json=data))
    assert visitor.post(url, json={**data, "comment": "改写"}).status_code == 409
    assert ok(visitor.get(url))["receipt"] == a
    assert len(ok(fde.get("/api/cases"))) == 1
    assert len(ok(fde.get("/api/insights"))["feedback"]) == 1
    assert not ok(client_for(app, "fde", "hl").get("/api/insights"))["feedback"]


def test_compare_insert_reconnect_manual_history_and_invalid_anchor(app):
    c = client_for(app)
    path = "/api/comparison"
    source = {"source": "MC-01"}
    d = ok(c.post(path, json=source))
    assert d["rows"][-1]["type"] == "changed" and d["rows"][-1]["b"]["turn"] == 2
    assert c.post(path, json={**source, "anchors": [[1, 0]]}).status_code == 422
    assert c.post(path, json={**source, "stop": 999}).status_code == 422
    assert c.post(path, json={**source, "other": "nope"}).status_code == 404
    v = ok(c.post(path, json={**source, "anchors": [[0, 0]], "stop": 2, "save": True}))
    assert v["version"] == 1 and not v["rows"][2]["comparable"]
    assert c.post(path, json={**source, "save": True}).status_code == 409
    prior = ok(c.get(path + "/1", params=source))
    assert prior["rows"] == v["rows"]
    assert (
        client_for(app, tenant="hl").get(path + "/1", params=source).status_code == 404
    )
    assert ok(c.post(path, json={"source": "MC-02"}))["rows"][-1]["type"] == "changed"
    ar = [
        {"turn": 1, "role": "user", "text": "甲"},
        {"turn": 2, "role": "user", "text": "乙"},
    ]
    assert [
        r["type"]
        for r in difference(
            ar, [ar[0], {"turn": 1, "role": "assistant", "text": "澄清"}, ar[1]]
        )
    ] == ["same", "insert", "same"]
    assert [r["type"] for r in difference(ar, ar[1:])] == ["omit", "same"]
    assert matches("ＦＤＧ", "fdg", "normalize") and matches(
        "本地已确认", "已确认", "contains"
    )


def test_versioned_judges_and_unknowns(app):
    c = client_for(app)
    own = client_for(app, "owner")
    data = {
        "field": "时刻",
        "previous": 0,
        "method": "normalize",
        "rationale": "允许全半角时刻差异。",
    }
    assert c.post("/api/rubrics", json=data).status_code == 403
    assert ok(own.post("/api/rubrics", json=data))["revision"] == 1
    assert own.post("/api/rubrics", json=data).status_code == 409
    assert len(ok(c.get("/api/rubrics"))) == 1
    assert client_for(app, "expert1").get("/api/rubrics").status_code == 403
    for mode, known in [("full", 3), ("io", 2)]:
        r = ok(
            c.post(
                "/api/samples/MC-01/evaluate",
                json={"sample_revision": 1, "gold_version": 1, "mode": mode},
            )
        )["report"]
        assert (r["known"], r["passed"], r["total"]) == (known, 1, 3)
        assert r["rules"]["时刻"]["revision"] == 1
    assert len(ok(c.get("/api/samples/MC-01"))["history"]) == 2
    assert (
        c.post(
            "/api/samples/MC-02/evaluate",
            json={"sample_revision": 1, "gold_version": 1},
        ).status_code
        == 404
    )


def test_agent_tool_scope_never_grants_backend_or_gold(app):
    c = client_for(app)
    bot = TestClient(app)
    data = {
        "name": "定期诊断",
        "hours": 1,
        "scopes": ["summary.read", "sample.list", "evaluation.run", "case.create"],
    }
    r = ok(c.post("/api/delegates", json=data))
    bot.headers.update({"Authorization": "Bearer " + r["key"]})
    assert bot.get("/api/workspace").status_code == 403
    assert len(ok(bot.get("/api/agent/tools"))["tools"]) == 4

    def invoke(k, d, op=None):
        return bot.post(
            "/api/agent/invoke",
            json={"tool": k, "operation_id": op or uid(), "arguments": d},
        )

    assert ok(invoke("summary.read", {}))["samples"] == 4
    assert set(ok(invoke("sample.list", {}))["items"][0]) == {
        "id",
        "score",
        "revision",
        "turns",
    }
    assert invoke("summary.read", {"tenant": "hl"}).status_code == 422
    assert invoke("surface.propose", {"sample_id": "MC-01"}).status_code == 403
    assert invoke("gold.freeze", {}).status_code == 403
    assert invoke("case.create", {"sample_id": "MC-01"}).status_code == 422
    assert (
        invoke(
            "case.create",
            {
                "sample_id": "MC-01",
                "title": "准备核验",
                "reason": "不应写入",
                "other_tenant": "hl",
            },
        ).status_code
        == 422
    )
    assert not ok(c.get("/api/cases"))
    with app.state.connect() as db:
        log = db.execute(
            "SELECT detail FROM events WHERE tenant='jc' AND action='access.denied' AND resource=?",
            (r["id"],),
        ).fetchall()
        assert {json.loads(row[0])["reason"] for row in log} == {
            "unregistered_tool",
            "missing_scope",
            "invalid_arguments_or_state",
        }
        assert all("不应写入" not in row[0] and r["key"] not in row[0] for row in log)
    args = {"sample_id": "MC-01", "title": "外部复核", "reason": "请复核时刻"}
    generated = uid()
    with ThreadPoolExecutor(max_workers=3) as pool:
        ids = list(
            pool.map(
                lambda _: ok(invoke("case.create", args, generated))["id"], range(3)
            )
        )
    assert len(set(ids)) == 1 and len(ok(c.get("/api/cases"))) == 1
    assert (
        invoke("case.create", {**args, "reason": "其他"}, generated).status_code == 409
    )
    result = ok(
        invoke(
            "evaluation.run",
            {"sample_id": "MC-01", "gold_version": 1, "sample_revision": 1},
        )
    )
    assert "checks" not in result and result["passed"] == 1
    assert r["key"] not in c.get("/api/delegates").text
    ok(c.delete("/api/delegates/" + r["id"]))
    assert bot.get("/api/agent/tools").status_code == 401


def test_a2ui_surface_action_allowlist_binding_and_idempotent_receipt(app):
    c = client_for(app)

    def propose(fields):
        return c.post(
            "/api/agent/invoke",
            json={
                "tool": "surface.propose",
                "arguments": {"fields": fields, "sample_id": "MC-01"},
                "operation_id": uid(),
            },
        )

    assert propose(["/gold/key"]).status_code == 422
    sid = ok(propose(["/sample/title", "/sample/score"]))["id"]
    uri = "/api/surfaces/" + sid
    view = ok(c.get(uri))["message"]["createSurface"]
    assert not view["sendDataModel"] and view["surfaceId"] == sid
    assert set(view["dataModel"]["sample"]) == {"title", "score"}
    assert client_for(app, tenant="hl").get(uri).status_code == 404
    op = next(x for x in view["components"] if x["id"] == "create")["action"]["event"][
        "context"
    ]["operationId"]
    action = {
        "surfaceId": sid,
        "name": "createCase",
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sourceComponentId": "create",
        "context": {"operationId": op, "reason": "发生日期错位"},
    }

    def send(a):
        return c.post(uri + "/actions", json={"version": "1.0", "action": a})

    assert send({**action, "name": "approve"}).status_code == 422
    for invalid in [
        None,
        123,
        {},
        "2026-07-01",
        "2026-07-01T00:00:00",
        "2026-02-31T00:00:00Z",
        "2026-07-01T00:00:00+15:78",
    ]:
        assert send({**action, "timestamp": invalid}).status_code == 422
    assert (
        send(
            {**action, "context": {**action["context"], "sample_id": "MC-02"}}
        ).status_code
        == 422
    )
    result = ok(send(action))
    assert ok(send(action)) == result
    assert ok(c.get(uri))["receipt"] == result
    assert len(ok(c.get("/api/cases"))) == 1
    with app.state.connect(write=True) as db:
        db.execute("UPDATE samples SET revision=2 WHERE id='MC-01'")
    assert c.get(uri).status_code == 409


def test_authorization_denies_privileged_routes_by_default(app):
    c = client_for(app, "expert1")
    for path in [
        "/api/dashboard",
        "/api/workspace",
        "/api/samples",
        "/api/samples/MC-01",
        "/api/insights",
        "/api/delegates",
        "/api/agent/tools",
        "/api/audit",
        "/api/cases",
    ]:
        assert c.get(path).status_code == 403, path
    user = client_for(app, "auditor")
    assert ok(user.get("/api/audit"))
    assert user.get("/api/samples").status_code == 403
