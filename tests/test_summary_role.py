"""Q-01 / R-02. Access is a tenant grant, never a property of a username."""

import re

import pytest
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from tests.support import client_for, fresh_app
from tests.test_reviews import ROOT, invitation, ok, plan, publish, sheet


@pytest.fixture
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


SCOPE = "/api/members/fde/fde-scope"
REDUCE = {"previous": "fde", "role": "fde_summary"}
RESTORE = {"previous": "fde_summary", "role": "fde"}
TOTALS = ROOT + "/summary"
KEY = {"name": "原工作区的授权", "scopes": ["case.create"], "hours": 1}


def switch(client, tenant):
    session = ok(client.post("/api/switch", json={"tenant": tenant}))
    client.headers.update({"X-Tenant": tenant, "X-CSRF-Token": session["csrf"]})
    return session


def test_reduce_scope_terminates_local_sessions_and_delegates_only(app):
    admin = client_for(app, "admin", "hl")
    jc, hl = client_for(app), client_for(app, "fde", "hl")
    with app.state.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM users WHERE id='fde_summary'").fetchone()[
                0
            ]
            == 0
        )
        assert [
            r[0] for r in db.execute("SELECT role FROM memberships WHERE user_id='fde'")
        ] == ["fde", "fde"]
    assert hl.post(SCOPE, json=REDUCE).status_code == 403
    assert (
        admin.post(SCOPE.replace("/fde/", "/expert1/"), json=REDUCE).status_code == 409
    )
    assert admin.post(SCOPE, json={**REDUCE, "role": "admin"}).status_code == 422
    assert admin.post(SCOPE, json={**REDUCE, "tenant": "jc"}).status_code == 422
    assert admin.get(TOTALS).status_code == jc.get(TOTALS).status_code == 403
    grant = ok(hl.post("/api/delegates", json=KEY))
    bot = TestClient(app, headers={"Authorization": "Bearer " + grant["key"]})
    ok(bot.get("/api/agent/tools"))
    assert ok(admin.post(SCOPE, json=REDUCE)) == {"role": "fde_summary"}
    assert admin.post(SCOPE, json=REDUCE).status_code == 409
    assert (
        hl.get("/api/session").status_code
        == bot.get("/api/agent/tools").status_code
        == 401
    )
    assert [t["id"] for t in ok(jc.get("/api/dashboard"))["portfolio"]] == ["jc"]
    ok(jc.post(ROOT + "/preview", json=plan()))
    assert switch(jc, "hl")["user"]["role"] == "fde_summary"
    assert jc.post(SCOPE, json=RESTORE).status_code == 403
    assert jc.post("/api/delegates", json=KEY).status_code == 403
    ok(admin.post(SCOPE, json=RESTORE))
    assert jc.get(TOTALS).status_code == bot.get("/api/agent/tools").status_code == 401
    ok(client_for(app, "fde", "hl").post(ROOT + "/preview", json=plan()))
    with app.state.connect() as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT tenant,actor,resource FROM events WHERE action='member.fde_scope' ORDER BY id"
            )
        ] == [("hl", "admin", "fde")] * 2


def test_summary_projection_cannot_be_filtered_or_used_to_enumerate(app):
    admin = client_for(app, "admin", "hl")
    other = ok(
        admin.post(
            "/api/tenants",
            json={"name": "未获授权的机构", "mode": "io", "industry": "通用"},
        )
    )
    campaign = publish(client_for(app, "fde", "hl"))
    pkt = campaign["packets"][0]
    url = invitation(pkt)
    expert = client_for(app, pkt["expert"], "hl")
    doc = ok(expert.post(url + "/claim"))
    ok(expert.post(url + "/submit", json=sheet(doc)))
    jc = client_for(app)
    other_pkt = publish(jc)["packets"][0]
    ok(admin.post(SCOPE, json=REDUCE))
    s = switch(jc, "hl")
    assert {t["id"] for t in s["tenants"]} == {"jc", "hl"}
    assert ok(jc.get(TOTALS)) == dict(campaigns=1, pending=1, submitted=1, conflicts=0)
    assert jc.get(TOTALS, headers={"X-Tenant": "jc"}).status_code == 409
    for query in ("q=MC-01", "tenant=jc", "sample=UNKNOWN", "offset=1"):
        assert jc.get(TOTALS + "?" + query).status_code == 403
    denied = []
    for route in (
        "/api/workspace",
        "/api/dashboard",
        "/api/audit",
        "/api/insights",
        "/api/samples?q=往后推一天",
        "/api/samples/MC-01",
        "/api/samples/missing",
        ROOT + "/campaigns",
        ROOT + "/tasks",
        ROOT + "/candidates?q=MC-01",
        ROOT + "/samples/MC-01",
        ROOT + "/samples/missing",
        url,
        url + "/status",
        invitation(other_pkt),
        ROOT + "/invite/not-real",
        "/api/agent/tools",
        "/api/delegates",
    ):
        r = jc.get(route)
        assert r.status_code == 403, (route, r.text)
        denied.append(r.text)
    for route, body in (
        (ROOT + "/locate", {"token": pkt["token"]}),
        (ROOT + "/locate", {"token": other_pkt["token"]}),
        (url + "/claim", None),
        (ROOT + "/preview", plan()),
        (ROOT + "/campaigns", plan()),
        (ROOT + "/campaigns/" + campaign["id"] + "/actions", {"action": "revoke"}),
    ):
        r = jc.post(route, json=body)
        assert r.status_code == 403, (route, r.text)
        denied.append(r.text)
    assert len(set(denied)) == 1
    assert "仅获" in denied[0] and "MC-01" not in denied[0]
    outside = [
        jc.post("/api/switch", json={"tenant": t}) for t in (other["id"], "unknown")
    ]
    assert (
        all(x.status_code == 403 for x in outside)
        and outside[0].json() == outside[1].json()
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='hl' AND id='MC-01'"
        )
    assert ok(jc.get(TOTALS)) == dict(campaigns=0, pending=0, submitted=0, conflicts=0)
    assert switch(jc, "jc")["user"]["role"] == "fde"
    assert ok(jc.get(ROOT + "/campaigns"))["items"][0]["required"] == 2


def test_new_summary_member_has_no_implicit_full_tenant(app):
    admin = client_for(app, "admin", "hl")
    person = ok(
        admin.post(
            "/api/members",
            json={"username": "summaryonly", "name": "汇总专员", "role": "fde_summary"},
        )
    )
    member = TestClient(app)
    session = ok(
        member.post(
            "/api/login",
            json={"username": "summaryonly", "password": person["initial_password"]},
        )
    )
    member.headers.update({"X-Tenant": "hl", "X-CSRF-Token": session["csrf"]})
    assert [t["id"] for t in session["tenants"]] == ["hl"]
    assert member.post("/api/switch", json={"tenant": "jc"}).status_code == 403
    assert member.get("/api/samples").status_code == 403
    ok(member.get(TOTALS))
    ok(admin.delete("/api/members/" + person["id"]))
    assert member.get(TOTALS).status_code == 401
    assert (
        admin.post(
            "/api/members",
            json={"username": "summaryonly", "existing": True, "role": "expert"},
        ).status_code
        == 409
    )


def test_business_routes_deny_summary_without_an_explicit_grant(app):
    # This list is intentionally independent from the implementation's whitelist.
    # A new business API missing actor() or mistakenly permitted must fail here.
    public_or_account = {
        ("GET", "/api/health"),
        ("POST", "/api/login"),
        ("GET", "/api/service/{token}"),
        ("POST", "/api/service/{token}"),
        ("GET", "/api/session"),
        ("POST", "/api/logout"),
        ("POST", "/api/password"),
        ("POST", "/api/switch"),
        ("GET", TOTALS),
    }
    ok(client_for(app, "admin", "hl").post(SCOPE, json=REDUCE))
    member = client_for(app, "fde", "hl")
    for route in app.routes:
        if not isinstance(route, APIRoute) or not route.path.startswith("/api/"):
            continue
        for method in route.methods:
            if (method, route.path) in public_or_account:
                continue
            path = re.sub(r"\{[^}]+\}", "MC-01", route.path)
            result = member.request(method, path, json={} if method != "GET" else None)
            assert result.status_code == 403 and "仅获" in result.json()["detail"], (
                method,
                path,
                result.text,
            )
