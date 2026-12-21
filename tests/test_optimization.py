"""FDG policy search, isolated replay, and operator control tests."""

import pytest
from tests.support import client_for, fresh_app

from fdg.opt_rules import (
    BASELINE,
    CONFIRM,
    generate,
    score,
    compare,
    qualifies,
    partition,
    assign_arm,
    fingerprint,
)


def development():
    return [
        {"request_id": str(i), "status": status}
        for i, status in enumerate(
            ("PENDING", "REJECTED", "CONFIRMED", "CONFIRMED", None)
        )
    ]


def test_same_snapshot_baseline_and_mutations():
    rows = development()
    before, after = score(rows, BASELINE), score(rows, CONFIRM)
    assert (before["false_claims"], before["known"], before["unknown"]) == (2, 4, 1)
    assert after["false_claims"] == 0 and after["valid_confirmations"] == 2
    assert qualifies(before, after, 0)
    assert not qualifies(before, score(rows, []), 0)
    assert not qualifies(before, dict(after, unknown=2), 0)
    assert not qualifies(before, before, 2)
    record = compare(rows[0], CONFIRM)
    assert record["first_divergence"] == "reply.success.condition"
    assert record["baseline"]["success"] and not record["candidate"]["success"]
    assert not compare(rows[3], CONFIRM)["first_divergence"]
    assert compare(rows[4], CONFIRM)["blocked"]


def test_partition_and_feedback_no_hidden_inputs():
    rows = development()
    known, gaps = partition(rows)
    assert [row["request_id"] for row in gaps] == ["4"]
    assert len(known) == 4
    policies = generate(BASELINE, score(known, BASELINE), set(), 2)
    assert len(policies) == 2
    assert all(
        not qualifies(score(rows, BASELINE), score(rows, p), 0) for p in policies
    )
    keys = {fingerprint(p) for p in policies}
    assert CONFIRM in generate(policies[0], score(known, policies[0]), keys, 2)
    assert not generate(CONFIRM, score(known, CONFIRM), keys, 2)
    assert generate(BASELINE, score(known, BASELINE), keys, 2) == []
    assert score(gaps, CONFIRM)["false_claim_rate"] is None


def test_user_assignment_is_stable_and_balanced():
    one = [assign_arm("fixture", "U" + str(i), 5) for i in range(20000)]
    assert one == [assign_arm("fixture", "U" + str(i), 5) for i in range(20000)]
    assert 800 < one.count("control") < 1200
    assert 800 < one.count("treatment") < 1200
    assert set(one) == {"control", "treatment", "baseline"}


URL = "/api/optimization"


@pytest.fixture
def ops():
    app = fresh_app()
    return app, client_for(app, "fde"), client_for(app, "approver")


def ok(response):
    assert response.status_code == 200, response.text
    return response.json()


def start(client, **plan):
    return ok(client.post(URL, json=plan))


def act(client, run, action, **fields):
    return ok(
        client.post(
            f"{URL}/{run['id']}/{action}",
            json={
                "version": run["version"],
                **fields,
            },
        )
    )


def authorized(fde, approver):
    run = start(fde)
    run = act(fde, run, "search")
    assert run["state"] == "candidate"
    run = act(fde, run, "gate")
    assert run["state"] == "approval"
    assert run["gate"]["total"] == 200
    assert run["gate"]["valid_confirmations"] == 120
    assert "mistakes" not in run["gate"]
    assert (
        fde.post(
            f"{URL}/{run['id']}/approve", json={"version": run["version"]}
        ).status_code
        == 403
    )
    return act(approver, run, "approve", note="核实计划与隔离目标")


def running(fde, approver):
    run = authorized(fde, approver)
    run = act(fde, run, "stage")
    assert run["state"] == "staged" and run["target"]["pct"] == 0
    run = act(fde, run, "verify")
    assert run["state"] == "running" and run["target"]["pct"] == 5
    return run


def test_happy_path_local_only(ops):
    app, fde, approver = ops
    run = running(fde, approver)
    assert run["approved_by"] != run["created_by"]
    assert (
        fde.post(
            f"{URL}/{run['id']}/gate", json={"version": run["version"]}
        ).status_code
        == 409
    )
    run = act(fde, run, "feed", count=4000)
    assert run["metrics"]["treatment"]["false_claims"] == 0
    assert run["metrics"]["control"]["false_claims"] > 0
    assert sum(x["total"] for x in run["metrics"].values()) == 4000
    run = act(fde, run, "finish")
    assert run["state"] == "pending_promotion"
    assert run["outcome"] == "improved" and run["restore"]["verified"]
    assert run["target"]["pct"] == 0
    assert ok(fde.get(URL + "/" + run["id"]))["version"] == run["version"]


def test_guardrail_and_early_stop(ops):
    app, fde, approver = ops
    run = running(fde, approver)
    run = act(fde, run, "feed", count=2000, missing_pct=25)
    assert run["state"] == "restored" and run["outcome"] == "guardrail_breached"
    assert run["target"]["pct"] == 0
    again = running(fde, approver)
    run = act(fde, again, "stop", note="人工中止")
    assert run["outcome"] == "interrupted" and run["restore"]["verified"]
    run = act(fde, running(fde, approver), "finish")
    assert run["outcome"] == "inconclusive"


def test_snapshot_and_run_isolation(ops):
    app, fde, approver = ops
    io = client_for(app, "fde", tenant="hl")
    run = start(fde)
    assert io.get(f"{URL}/{run['id']}").status_code == 404
    assert start(io)["state"] == "handoff"
    assert fde.post(URL, json={"max_rounds": 4}).status_code == 422
    assert fde.post(URL, json={"tenant": "hl"}).status_code == 422
    assert fde.post(URL, json={"sample_ids": ["not-found"]}).status_code in (404, 422)
    assert approver.post(URL, json={}).status_code == 403
    results = ok(fde.post(f"{URL}/{run['id']}/replay", json={"allow": []}))
    assert results["candidate"]["lost_confirmations"] > 0
    assert not results["qualified"]
    assert any(r["blocked"] for r in results["comparisons"])
    assert (
        fde.post(f"{URL}/{run['id']}/replay", json={"allow": ["other"]}).status_code
        == 422
    )
    assert act(fde, start(fde, max_replays=1), "search")["state"] == "review"
    first = act(fde, run, "step")
    assert first["rounds"]
    assert (
        fde.post(
            f"{URL}/{run['id']}/search", json={"version": run["version"]}
        ).status_code
        == 409
    )


def test_approval_scope_rejection_and_verification(ops):
    app, fde, approver = ops
    proposal = act(fde, act(fde, start(fde), "search"), "gate")
    assert act(approver, proposal, "reject", note="补充证据")["state"] == "rejected"
    run = act(fde, authorized(fde, approver), "stage")
    with app.state.connect() as db:
        db.execute("UPDATE opt_targets SET candidate_digest='stale' WHERE tenant='jc'")
    mismatch = act(fde, run, "verify")
    assert mismatch["state"] == "reconcile" and mismatch["target"]["pct"] == 0
    run = act(fde, mismatch, "stop")
    assert run["restore"]["verified"]


def test_expiry_restores_lease_and_blocks_parallel_writer(ops):
    from fdg.optimization import sweep

    app, fde, approver = ops
    active = running(fde, approver)
    second = authorized(fde, approver)
    assert (
        fde.post(
            URL + "/" + second["id"] + "/stage", json={"version": second["version"]}
        ).status_code
        == 409
    )
    assert ok(fde.get(URL))["summary"] == {"active": 1, "waiting": 0, "runs": 2}
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_targets SET expires='2001-01-01' WHERE tenant='jc'")
        assert sweep(db) == 1
        assert sweep(db) == 0
    done = ok(fde.get(URL + "/" + active["id"]))
    assert done["history"][0]["action"] == "expiry"
    assert done["target"]["pct"] == 0 and done["restore"]["verified"]
    assert act(fde, second, "stage")["state"] == "staged"


def test_input_idempotency_and_no_duplicate_exposures(ops):
    app, fde, approver = ops
    run = running(fde, approver)
    record = {
        "request_id": "test-1",
        "user_id": "local-identity-99",
        "status": "CONFIRMED",
    }
    run = act(fde, run, "feed", items=[record, dict(record, request_id="test-2")])
    assert len(run["metrics"]) == 1
    group, measure = next(iter(run["metrics"].items()))
    assert measure["users"] == 1 and measure["total"] == 2
    run = act(fde, run, "feed", items=[record])
    assert run["last_batch"]["new"] == 0
    path = f"{URL}/{run['id']}"
    assert (
        fde.post(
            path + "/feed",
            json={"version": run["version"], "items": [dict(record, status="PENDING")]},
        ).status_code
        == 409
    )
    obs = ok(fde.get(path + "/observations", params={"arm": group}))
    assert len(obs["items"]) == 2 and "local-identity" not in str(obs)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_targets SET candidate_digest='changed' WHERE tenant='jc'"
        )
    frozen = act(fde, run, "feed", count=10)
    assert frozen["state"] == "reconcile" and frozen["target"]["pct"] == 0
    assert sum(x["total"] for x in frozen["metrics"].values()) == 2


def test_real_incomplete_scope_gate_and_stage_change(ops):
    app, fde, approver = ops
    only_confirmed = start(fde, sample_ids=["MC-03"])
    assert only_confirmed["state"] == "stable"
    one = start(fde, sample_ids=["MC-01"])
    accepted = act(fde, one, "search")
    assert accepted["state"] == "candidate"
    broken = act(fde, accepted, "gate")
    assert broken["state"] == "review" and not broken["gate"]["passed"]
    assert not ok(approver.get(URL))["samples"]
    assert "snapshot" not in ok(approver.get(URL + "/" + one["id"]))
    manual = act(fde, start(fde, strategy="strict"), "search")
    assert manual["state"] == "candidate" and len(manual["rounds"]) == 1
    assert act(fde, manual, "stop")["state"] == "stopped"
    run = authorized(fde, approver)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.config.pct',50) WHERE tenant='jc' AND id=?",
            (run["id"],),
        )
    assert (
        fde.post(
            f"{URL}/{run['id']}/stage", json={"version": run["version"]}
        ).status_code
        == 409
    )
    assert ok(fde.get(URL))["target"]["pct"] == 0


def test_hidden_snapshot_drift_and_replay_integrity(ops):
    app, fde, approver = ops
    io = client_for(app, "fde", tenant="hl")
    read_only = start(io)
    assert (
        io.post(f"{URL}/{read_only['id']}/replay", json={"allow": []}).status_code
        == 409
    )
    frozen = start(fde, sample_ids=["MC-01", "MC-03"])
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',json('true'))
                      WHERE tenant='jc' AND id='MC-02'""")
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.status','CONFIRMED')
                      WHERE tenant='jc' AND id='MC-01'""")
    assert all(x["id"] != "MC-02" for x in ok(fde.get(URL))["samples"])
    assert fde.post(URL, json={"sample_ids": ["MC-02"]}).status_code == 422
    unchanged = ok(
        fde.post(f"{URL}/{frozen['id']}/replay", json={"allow": ["CONFIRMED"]})
    )
    assert unchanged["baseline"]["false_claims"] == 1
    assert unchanged["snapshot_digest"] == frozen["snapshot_digest"]


def test_protocol_typecheck_and_revision_pinning(ops):
    app, fde, approver = ops
    root = URL + "/plans"
    default = ok(fde.get(root + "/catalog"))["default"]
    invalid = [dict(x) for x in default["nodes"]]
    invalid[1], invalid[2] = invalid[2], invalid[1]
    assert (
        fde.post(root + "/validate", json={**default, "nodes": invalid}).status_code
        == 422
    )
    assert (
        fde.post(
            root + "/save", json={**default, "nodes": default["nodes"][:-1]}
        ).status_code
        == 422
    )
    assert (
        fde.post(
            root + "/save", json={**default, "nodes": [{"use": "unsafe.remote"}]}
        ).status_code
        == 422
    )
    assert approver.post(root + "/save", json=default).status_code == 403
    assert (
        client_for(app, "fde", tenant="hl")
        .post(root + "/save", json=default)
        .status_code
        == 403
    )
    plan = {**default, "name": "低覆盖率暂停"}
    plan["nodes"].insert(1, {"use": "evidence.coverage@1", "params": {"min_pct": 95}})
    v1 = ok(fde.post(root + "/save", json=plan))
    stopped = start(fde, workflow_id=v1["id"])
    assert stopped["state"] == "review" and "覆盖" in stopped["reason"]
    assert stopped["node_log"][-1]["result"] == "blocked"
    plan["nodes"][1]["params"]["min_pct"] = 50
    v2 = ok(fde.post(root + "/save", json={**plan, "parent": v1["id"]}))
    assert v2["revision"] == 2 and v2["digest"] != v1["digest"]
    assert (
        fde.post(root + "/save", json={**plan, "parent": v1["id"]}).status_code == 409
    )
    resumed = start(fde, workflow_id=v2["id"])
    assert resumed["state"] == "ready"
    assert ok(fde.get(URL + "/" + stopped["id"]))["workflow"]["revision"] == 1
    assert fde.post(URL, json={"workflow_id": "nonexistent"}).status_code == 404


def test_protocol_ordered_rules_and_extra_constraints(ops):
    app, fde, approver = ops
    base = ok(fde.get(URL + "/plans/catalog"))["default"]
    nodes = base["nodes"]
    idx = next(i for i, n in enumerate(nodes) if n["use"] == "optimizer.generate@1")
    nodes[idx] = {
        "use": "optimizer.rules@1",
        "params": {
            "rules": [
                {"when": ["PENDING", "REJECTED"], "then": "withhold"},
                {"when": ["CONFIRMED"], "then": "success"},
            ]
        },
    }
    nodes.insert(-2, {"use": "replay.require_gain@1", "params": {"min_count": 2}})
    result = ok(fde.post(URL + "/plans/save", json=base))
    run = act(fde, start(fde, workflow_id=result["id"]), "search")
    assert run["winner"]["allow"] == ["CONFIRMED"]
    assert run["node_log"][-1]["use"] == "optimizer.rank@1"
    passed = act(fde, run, "gate")
    assert passed["node_log"][-1]["use"] == "evaluation.gate@1"
    nodes[idx]["params"]["rules"][0]["when"].append("CONFIRMED")
    assert fde.post(URL + "/plans/validate", json=base).status_code == 422
    nodes[idx]["params"]["rules"][0]["when"].pop()
    nodes[-3]["params"]["min_count"] = 3
    constrained = ok(fde.post(URL + "/plans/save", json=base))
    denied = act(fde, start(fde, workflow_id=constrained["id"]), "search")
    assert denied["state"] == "review" and not denied.get("winner")


def test_family_siblings_and_previously_frozen_runs_are_protected(ops):
    app, fde, approver = ops
    r = start(fde, sample_ids=["MC-01"])
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',json('true'),'$.family','MC-01')
                    WHERE tenant='jc' AND id='MC-02'""")
    assert {i["id"] for i in ok(fde.get(URL))["samples"]} == {"LC-07", "MC-03"}
    assert fde.post(URL, json={"sample_ids": ["MC-01"]}).status_code == 422
    base = URL + "/" + r["id"]
    body = ok(fde.get(base))
    assert not body.get("snapshot") and body["restricted"]
    assert fde.post(base + "/search", json={"version": 1}).status_code == 409
    assert fde.post(base + "/replay", json={"allow": []}).status_code == 409
    assert act(fde, r, "stop")["state"] == "stopped"
    assert ok(client_for(app, "fde", tenant="hl").get(URL))["samples"]


def test_optional_compiled_routing_failure_and_overrides(ops):
    app, fde, approver = ops
    flow = ok(fde.get(URL + "/plans/catalog"))["default"]
    flow["nodes"][1]["params"]["missing"] = "pause"
    first = ok(fde.post(URL + "/plans/save", json=flow))
    assert start(fde, workflow_id=first["id"])["state"] == "handoff"
    flow["nodes"][1]["params"]["missing"] = "queue"
    flow["nodes"][2:2] = [
        {"use": "evidence.order@1", "params": {"by": "request_id"}},
        {"use": "evidence.minimum@1", "params": {"min_count": 4}},
    ]
    v2 = ok(fde.post(URL + "/plans/save", json=flow))
    assert start(fde, workflow_id=v2["id"])["state"] == "review"
    flow["nodes"][3]["params"]["min_count"] = 3
    v3 = ok(fde.post(URL + "/plans/save", json=flow))
    assert act(fde, start(fde, workflow_id=v3["id"]), "search")["state"] == "candidate"
    flow["nodes"][3]["params"]["min_count"] = 0
    assert fde.post(URL + "/plans/save", json=flow).status_code == 422


def test_replay_respects_workflow_and_does_not_bypass_evidence_branch(ops):
    _, fde, approver = ops
    flow = ok(fde.get(URL + "/plans/catalog"))["default"]
    flow["nodes"].insert(
        -2, {"use": "replay.require_gain@1", "params": {"min_count": 3}}
    )
    ref = ok(fde.post(URL + "/plans/save", json=flow))["id"]
    r = start(fde, workflow_id=ref)
    replay = ok(fde.post(f"{URL}/{r['id']}/replay", json={"allow": CONFIRM}))
    assert not replay["qualified"]
    assert "修复" in replay["reason"]
    result = act(fde, r, "search")
    assert result["state"] == "review" and "winner" not in result
    flow["nodes"][1]["params"]["missing"] = "pause"
    ref = ok(fde.post(URL + "/plans/save", json=flow))["id"]
    paused = start(fde, workflow_id=ref)
    assert paused["state"] == "handoff"
    assert (
        fde.post(f"{URL}/{paused['id']}/replay", json={"allow": CONFIRM}).status_code
        == 409
    )
    assert (
        approver.post(f"{URL}/{r['id']}/replay", json={"allow": CONFIRM}).status_code
        == 403
    )


@pytest.mark.parametrize("when", ["approval", "approved", "staged"])
def test_expired_approval_blocks_forward_progress(ops, when):
    app, fde, approver = ops
    r = act(fde, act(fde, start(fde), "search"), "gate")
    if when != "approval":
        r = act(approver, r, "approve")
    if when == "staged":
        r = act(fde, r, "stage")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2001-01-01') WHERE tenant='jc' AND id=?",
            (r["id"],),
        )
    step = {"approval": "approve", "approved": "stage", "staged": "verify"}[when]
    client = approver if when == "approval" else fde
    path = f"{URL}/{r['id']}"
    bad = client.post(f"{path}/{step}", json={"version": r["version"]})
    assert bad.status_code == 409 and "过期" in bad.json()["detail"]
    latest = ok(fde.get(path))
    assert latest["state"] == when and latest["target"]["pct"] == 0
    assert act(fde, r, "stop")["state"] in {"stopped", "restored"}


def test_conflicting_duplicate_rolls_back_entire_batch(ops):
    _, fde, approver = ops
    r = running(fde, approver)
    path = f"{URL}/{r['id']}"
    item = {"request_id": "one", "user_id": "alias-1", "status": "CONFIRMED"}
    r = act(fde, r, "feed", items=[item])
    cmd = {
        "version": r["version"],
        "items": [dict(item, request_id="two"), dict(item, user_id="other")],
    }
    bad = fde.post(path + "/feed", json=cmd)
    assert bad.status_code == 409
    data = ok(fde.get(path))
    assert data["version"] == r["version"] and data["metrics"] == r["metrics"]
    r = act(fde, r, "feed", items=[dict(item, request_id="two")])
    assert r["last_batch"]["new"] == 1
    assert fde.post(path + "/feed", json=cmd).status_code == 409


def test_expired_running_lease_never_consumes_new_traffic(ops):
    app, fde, approver = ops
    r = running(fde, approver)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_targets SET expires='2001-01-01' WHERE tenant='jc'")
    r = act(fde, r, "feed", count=10)
    assert r["state"] == "restored" and r["restore"]["verified"]
    assert not r["metrics"] and not r.get("last_batch") and r.get("cursor", 0) == 0


def test_expired_staged_lease_releases_without_traffic(ops):
    app, fde, approver = ops
    staged = act(fde, authorized(fde, approver), "stage")
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_targets SET expires='2001-01-01' WHERE tenant='jc'")
    r = act(fde, staged, "verify")
    assert r["state"] == "restored" and r["restore"]["verified"]
    assert (
        not r["target"]["owner_run"]
        and r["target"]["pct"] == 0
        and not r.get("verified")
    )


def test_expired_target_restores_once_on_real_app_restart(ops):
    from fastapi.testclient import TestClient
    from fdg.main import create_app
    from pathlib import Path

    app, fde, approver = ops
    active = running(fde, approver)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_targets SET expires='2001-01-01' WHERE tenant='jc'")
    path = Path(app.state.tmpdir.name) / "test.sqlite3"
    for _ in range(2):
        replacement = create_app(path, testing=True)
        with TestClient(replacement) as restarted:
            restarted.cookies.update(fde.cookies)
            restarted.headers.update(
                {k: fde.headers[k] for k in ["X-Tenant", "X-CSRF-Token"]}
            )
            result = ok(restarted.get(URL + "/" + active["id"]))
            assert result["restore"]["verified"] and not result["target"]["owner_run"]
            assert [e["action"] for e in result["history"]].count("expiry") == 1
            assert result["version"] == active["version"] + 1


def test_sealed_gate_refuses_modified_vectors_without_consuming_attempt(ops):
    app, fde, _ = ops
    candidate = act(fde, start(fde), "search")
    path = URL + "/" + candidate["id"]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_vectors SET expected=1 WHERE revision='GS-07' AND id=0")
    blocked = fde.post(path + "/gate", json={"version": candidate["version"]})
    assert blocked.status_code == 409 and "版本" in blocked.json()["detail"]
    unchanged = ok(fde.get(path))
    assert unchanged["version"] == candidate["version"] and not unchanged.get("gate")
    with app.state.connect(write=True) as db:
        db.execute("UPDATE opt_vectors SET expected=0 WHERE revision='GS-07' AND id=0")
    passed = act(fde, unchanged, "gate")
    assert passed["state"] == "approval"
    assert (
        fde.post(path + "/gate", json={"version": passed["version"]}).status_code == 409
    )
