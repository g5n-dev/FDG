"""A04. Scope survives reimport, comparison, background work and access changes."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_automation import drain
from tests.test_capabilities import (
    PENDING,
    ROOT,
    commit,
    dialogue_fixture,
    request_body,
    sample,
)
from tests.test_optimization import URL, act, ok, start


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        with client_for(app) as fde, client_for(app, "admin") as admin:
            other = ok(
                admin.post(
                    "/api/targets",
                    json={"name": "独立来源", "kind": "business", "mode": "full"},
                )
            )["id"]
            yield app, fde, other
    finally:
        app.state.tmpdir.cleanup()


def request(rid, target="booking", env="test", reply="已预约成功。"):
    scope = {"target_instance_id": target}
    if env:
        scope["environment"] = env
    return request_body(
        sample(
            rid, user="核对预约", reply=reply, events=[dict(PENDING, **scope)], **scope
        ),
        target=target,
    )


def add(c, *args, **kwargs):
    return commit(c, request(*args, **kwargs))["first_sample"]


def create(c, plan, auto=False, key="compare-only-01"):
    if auto:
        return c.post(
            URL + "/automated-runs",
            json={"operation": key, "plan": plan, "auto_gate": True},
        )
    return c.post(URL, json=plan)


@pytest.mark.parametrize("auto", [False, True])
@pytest.mark.parametrize("kind", ["target", "environment", "undeclared"])
def test_mixed_domains_require_explicit_read_only_comparison(workspace, auto, kind):
    app, c, other = workspace
    target = other if kind == "target" else "booking"
    env = {"target": "test", "environment": "prod", "undeclared": ""}[kind]
    a = add(c, "ONE")
    b = add(c, "ONE", target, env, reply="等待确认。")
    d = add(c, "TWO", target, env)
    for ids in ([a, b], [a, d]):
        blocked = create(c, {"sample_ids": ids}, auto)
        assert blocked.status_code == 422 and "来源" in blocked.json()["detail"]
    assert ok(c.get(URL))["runs"] == []
    plan = {"sample_ids": [a, b, d], "compare_only": True}
    r = ok(create(c, plan, auto))
    if auto:
        assert ok(create(c, plan, auto))["id"] == r["id"]
        assert create(c, dict(plan, compare_only=False), True).status_code == 409
    assert r["state"] == "handoff" and r["field"] == "scope.compare"
    assert r["target_id"] is None and not r["automation"] and r["used"] == 0
    assert not r["rounds"] and "gate" not in r and "plan_digest" not in r
    groups = {(g["target_id"], g["environment"]): g for g in r["source_scopes"]}
    assert groups["booking", "test"]["sample_ids"] == [a]
    group = groups[target, env]
    assert set(group["sample_ids"]) == {b, d} and group["count"] == 2
    assert (
        group["observed"]["false_claims"] == 1
        and group["baseline"]["false_claims"] == 2
    )
    path = URL + "/" + r["id"]
    for operation in ("automate", "search", "gate", "step", "stage"):
        assert (
            c.post(path + "/" + operation, json={"version": r["version"]}).status_code
            == 409
        )
    assert c.post(path + "/replay", json={"allow": []}).status_code == 409
    assert client_for(app, tenant="hl").get(path).status_code == 404
    auditor = ok(client_for(app, "auditor").get(path))
    assert all("sample_ids" not in scope for scope in auditor.get("source_scopes", []))
    with app.state.connect() as db:
        assert db.execute("select count(*) from opt_automations").fetchone()[0] == 0
        assert db.execute("select count(*) from opt_gates").fetchone()[0] == 0
    for g in groups.values():
        run = start(c, sample_ids=g["sample_ids"])
        assert run["source_scopes"] == [g] and run["state"] == "ready"
        assert act(c, run, "search")["state"] == "candidate"


def test_same_domain_revisions_are_not_independent_requests(workspace):
    _, c, _ = workspace
    a = add(c, "ONE")
    b = add(c, "ONE", reply="还在等待确认。")
    for compare in (False, True):
        r = create(c, {"sample_ids": [a, b], "compare_only": compare})
        assert r.status_code == 422 and "多版" in r.json()["detail"]
    assert start(c, sample_ids=[a])["source_scopes"][0]["environment"] == "test"


@pytest.mark.parametrize("dialogue", [False, True])
def test_holdout_follows_source_identity_across_formats_without_hiding_other_domains(
    workspace, dialogue
):
    app, c, other = workspace

    def import_body(env, target):
        item = dialogue_fixture()
        item["meta"].pop("family")
        item["meta"].update(
            request_id="REQ-S", environment=env, target_instance_id=target
        )
        return dict(request_body(item, target=target), format="dialogue")

    body = (
        import_body if dialogue else lambda env, target: request("REQ-S", target, env)
    )
    hidden, other_env, other_target = [
        commit(c, body(env, t))["first_sample"]
        for env, t in [("test", "booking"), ("prod", "booking"), ("test", other)]
    ]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (hidden,),
        )
    choices = {row["id"] for row in ok(c.get(URL))["samples"]}
    assert hidden not in choices and {other_env, other_target} <= choices
    for content in (import_body("test", "booking"), request("REQ-S")):
        assert c.post(ROOT + "/imports/preview", json=content).status_code == 403
    assert (
        c.post(ROOT + "/imports/preview", json=body("prod", "booking")).status_code
        == 200
    )


@pytest.mark.parametrize("change", ["io", "deleted"])
def test_revoked_source_cannot_feed_catalog_comparison_or_background_run(
    workspace, change
):
    app, c, other = workspace
    a = add(c, "SCOPE-CHECK", other)
    b = add(c, "SCOPE-CHECK")
    current = start(c, sample_ids=[a])
    queued = ok(create(c, {"sample_ids": [a]}, True))
    comparison = start(c, sample_ids=[a, b], compare_only=True)
    with app.state.connect(write=True) as db:
        sql = (
            "UPDATE targets SET mode='io'" if change == "io" else "DELETE FROM targets"
        )
        db.execute(sql + " WHERE tenant='jc' AND id=?", (other,))
    drain(app)
    catalog = ok(c.get(URL))
    assert a not in {row["id"] for row in catalog["samples"]}
    for run in (current, queued, comparison):
        detail = ok(c.get(URL + "/" + run["id"]))
        assert (
            detail["restricted"]
            and not {"snapshot", "observed", "source_scopes", "rounds"} & detail.keys()
        )
        assert not next(x for x in catalog["runs"] if x["id"] == run["id"]).get(
            "intent_summary"
        )
    assert create(c, {"sample_ids": [a]}).status_code == 422
    assert (
        c.post(
            URL + "/" + current["id"] + "/search", json={"version": current["version"]}
        ).status_code
        == 409
    )
    assert act(c, current, "stop")["state"] == "stopped"
    with app.state.connect() as db:
        assert (
            db.execute(
                "select json_extract(data,'$.used') from opt_runs where id=?",
                (queued["id"],),
            ).fetchone()[0]
            == 0
        )


def test_plan_scope_cannot_drift_between_search_and_gate(workspace):
    app, c, _ = workspace
    a = add(c, "CHECK")
    r = act(c, start(c, sample_ids=[a]), "search")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.source_scopes[0].environment','prod') WHERE id=?",
            (r["id"],),
        )
    assert (
        c.post(
            URL + "/" + r["id"] + "/gate", json={"version": r["version"]}
        ).status_code
        == 409
    )
    assert act(c, r, "stop")["state"] == "stopped"


def test_same_request_cannot_rename_a_protected_family_on_reimport(workspace):
    app, c, _ = workspace
    item = dialogue_fixture()
    item["meta"].update(request_id="REASSIGN", environment="test")

    def body():
        return dict(request_body(item), format="dialogue")

    first = commit(c, body())["first_sample"]
    item["meta"]["family"] = "new-family"
    result = ok(c.post(ROOT + "/imports/preview", json=body()))
    assert result["blocked"] and not result.get("preview_digest")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (first,),
        )
    for data in (body(), request("REASSIGN")):
        assert c.post(ROOT + "/imports/preview", json=data).status_code == 403


@pytest.mark.parametrize("legacy", [True, False])
def test_revocation_also_hides_legacy_and_unknown_only_evidence(workspace, legacy):
    app, c, other = workspace
    sid = add(c, "SENSITIVE", other, reply="正在帮您核对。")
    r = start(c, sample_ids=[sid])
    assert r["baseline"]["known"] == 0
    with app.state.connect(write=True) as db:
        if legacy:
            db.execute(
                """UPDATE opt_runs SET data=json_remove(data,'$.source_scopes',
                '$.snapshot[0].source_target','$.snapshot[0].source_environment',
                '$.snapshot[0].source_mode','$.access_mode') WHERE id=?""",
                (r["id"],),
            )
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id=?", (other,)
            )
        else:
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    result = ok(c.get(URL + "/" + r["id"]))
    assert (
        result.get("restricted")
        and "snapshot" not in result
        and "SENSITIVE" not in str(result)
    )
    assert "intent_summary" not in ok(c.get(URL))["runs"][0]
