"""A2UI evidence follows current source access, even for saved proposals."""

import json

import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import LATE, PENDING, commit, request_body, sample


@pytest.fixture
def env():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def propose(c, sid, field="evidence"):
    r = c.post(
        "/api/agent/invoke",
        json={
            "operation_id": "scope-" + sid + "-" + field,
            "tool": "surface.propose",
            "arguments": {"sample_id": sid, "fields": ["/sample/" + field]},
        },
    )
    assert r.status_code == 200, r.text
    return "/api/surfaces/" + r.json()["id"]


def model(c, path):
    response = c.get(path)
    assert response.status_code == 200, response.text
    return response.json()["message"]["createSurface"]["dataModel"]["sample"]


@pytest.mark.parametrize(
    "target,events,expected",
    [
        ("service", [], "仅可核对输入输出"),
        ("booking", [LATE], "缺少可核验的业务回执"),
        ("booking", [PENDING], "已提供对话及业务资料"),
    ],
)
def test_surface_evidence_at_creation(env, target, events, expected):
    app, c = env
    sid = commit(
        c, request_body(sample("T-101", events=events, rule_id=""), target=target)
    )["first_sample"]
    path = propose(c, sid)
    with app.state.connect() as db:
        saved = db.execute(
            "SELECT spec FROM surfaces WHERE tenant='jc' AND id=?",
            (path.split("/")[-1],),
        ).fetchone()[0]
    assert json.loads(saved)["createSurface"]["dataModel"]["sample"] == {
        "evidence": "证据 · " + expected
    }
    assert model(c, path) == {"evidence": "证据 · " + expected}


@pytest.mark.parametrize("scope", ["target", "tenant"])
def test_surface_rechecks_saved_scope_and_preserves_selected_fields(env, scope):
    app, c = env
    sid = commit(c, request_body(sample("T-102")))["first_sample"]
    path, limited = propose(c, sid), propose(c, sid, "title")
    assert model(c, path) == {"evidence": "证据 · 已提供对话及业务资料"}
    with client_for(app, "expert1") as expert, client_for(app, tenant="hl") as other:
        assert expert.get(path).status_code == 403
        assert other.get(path).status_code == 404
    with app.state.connect(write=True) as db:
        if scope == "target":
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
            )
        else:
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert model(c, path) == {"evidence": "证据 · 仅可核对输入输出"}
    assert set(model(c, limited)) == {"title"}
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id=?", (sid,)
        )
    assert c.get(path).status_code == 409
