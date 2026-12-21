"""A14. A reusable workflow really executes the pinned snapshot tool."""

from pathlib import Path

import pytest
import yaml

from tests.support import client_for, fresh_app
from tests.test_capabilities import LATE, PENDING, ROOT, commit, request_body, sample
from tests.test_optimization import URL, act, ok, start

PLANS = URL + "/plans"
NODE = "booking.evidence_at_reply@1"


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as fde:
            tool = ok(
                fde.post(
                    ROOT + "/tools",
                    json={
                        "name": "时点核对",
                        "dependencies": ["turns", "receipts", "alignment"],
                    },
                )
            )
            yield app, fde, tool["id"]
    finally:
        app.state.tmpdir.cleanup()


def body(c, ident):
    catalog = ok(c.get(PLANS + "/catalog"))
    assert NODE in catalog["capabilities"]
    tool = next(t for t in catalog["evidence_tools"] if t["id"] == ident)
    assert tool["mode"] == "snapshot_only" and tool["target_id"] == "booking"
    flow = catalog["default"]
    assert flow["protocol"] == "fdg/optimization@1"
    flow["nodes"].insert(
        1,
        {
            "use": NODE,
            "params": {"tool_id": ident, "binding_digest": tool["binding_digest"]},
        },
    )
    return flow


def test_composite_workflow_executes_pinned_evidence_and_blocks_disabled_dependencies(
    scene,
):
    app, c, ident = scene
    plan = body(c, ident)
    assert ok(c.post(PLANS + "/validate", json=plan)) == plan
    saved = ok(c.post(PLANS + "/save", json=plan))
    assert ok(c.post(PLANS + "/validate", json=saved)) == plan
    assert (
        c.post(
            PLANS + "/validate", json=dict(saved, name="改名未更新内容摘要")
        ).status_code
        == 422
    )
    sid = commit(c, request_body(sample("LATE", events=[LATE, PENDING])))[
        "first_sample"
    ]
    opts = {"sample_ids": [sid], "workflow_id": saved["id"]}
    r = start(c, **opts)
    assert r["state"] == "ready"
    assert r["node_log"][1]["use"] == NODE and "时点" in r["node_log"][1]["summary"]
    assert r["evidence_receipt"]["external_calls"] == 0
    assert r["evidence_receipt"]["verified"] == 1
    assert r["snapshot"][0]["status"] == "PENDING"
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.invoke'"
            ).fetchone()[0]
            == 1
        )
    path = URL + "/" + r["id"]
    replay = ok(c.post(path + "/replay", json={"allow": ["CONFIRMED"]}))
    assert replay["comparisons"][0]["status"] == "PENDING"
    ok(c.post(ROOT + "/plugins/receipts/status", json={"active": False}))
    catalog = ok(c.get(PLANS + "/catalog"))
    assert not catalog["evidence_tools"] and saved in catalog["saved"]
    assert saved["id"] in catalog["disabled_workflow_ids"]
    assert c.post(URL, json=opts).status_code == 409
    assert c.post(path + "/search", json={"version": r["version"]}).status_code == 409
    assert c.post(path + "/automate", json={"version": r["version"]}).status_code == 409
    assert ok(c.get(path))["evidence_receipt"] == r["evidence_receipt"]
    assert act(c, r, "stop")["state"] == "stopped"
    ok(c.post(ROOT + "/plugins/receipts/status", json={"active": True}))
    assert act(c, start(c, **opts), "search")["state"] == "candidate"


def test_composite_binding_enforces_tenant_target_digest_and_versions(scene):
    app, c, ident = scene
    plan = body(c, ident)
    saved = ok(c.post(PLANS + "/save", json=plan))
    plan["nodes"][1]["params"]["binding_digest"] = "0" * 64
    assert c.post(PLANS + "/save", json=plan).status_code == 409
    other = client_for(app, tenant="hl")
    assert not ok(other.get(PLANS + "/catalog"))["evidence_tools"]
    assert other.post(PLANS + "/validate", json=plan).status_code in (403, 404)
    alt = ok(
        client_for(app, "admin").post(
            "/api/targets",
            json={"name": "不同来源", "kind": "business", "mode": "full"},
        )
    )["id"]
    wrong = commit(c, request_body(sample(), target=alt))["first_sample"]
    assert (
        c.post(
            URL, json={"workflow_id": saved["id"], "sample_ids": [wrong]}
        ).status_code
        == 409
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_registry SET revision='7.2.0' WHERE tenant='jc' AND id='receipts'"
        )
    assert not ok(c.get(PLANS + "/catalog"))["evidence_tools"]
    assert (
        c.post(
            URL, json={"workflow_id": saved["id"], "sample_ids": ["MC-01"]}
        ).status_code
        == 409
    )


def test_composite_missing_events_or_conflicting_frozen_status_stop_before_search(
    scene,
):
    app, c, ident = scene
    saved = ok(c.post(PLANS + "/save", json=body(c, ident)))
    absent = commit(c, request_body(sample("NONE", events=[])))["first_sample"]
    sid = commit(c, request_body(sample("PENDING", events=[PENDING])))["first_sample"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.status','CONFIRMED') WHERE tenant='jc' AND id=?",
            (sid,),
        )
    for sample_id in (absent, sid, "MC-01"):
        r = start(c, sample_ids=[sample_id], workflow_id=saved["id"])
        assert r["state"] == "handoff" and r["used"] == 0 and r["evidence_requests"]
        assert not r.get("replay_order") and r["evidence_receipt"]["verified"] == 0
        assert (
            r["node_log"][-1]["use"] == NODE
            and r["node_log"][-1]["result"] == "blocked"
        )


def test_design_template_diagnostics_and_legacy_linear_roundtrip(scene):
    _, c, _ = scene
    example = yaml.safe_load(
        (
            Path(__file__).resolve().parents[1]
            / "examples/booking-optimization.flow.yaml"
        ).read_text()
    )
    for action in ("validate", "save"):
        response = c.post(PLANS + "/" + action, json=example)
        assert response.status_code == 422
        assert all(
            k in response.json()["detail"]
            for k in (
                "WorkflowTemplate",
                "trigger",
                "pins",
                "steps",
                "limits",
                "fdg/optimization@1",
            )
        )
    legacy = dict(ok(c.get(PLANS + "/catalog"))["default"], protocol="fdg/0.1")
    saved = ok(c.post(PLANS + "/save", json=legacy))
    assert ok(c.post(PLANS + "/validate", json=saved)) == legacy
    assert start(c, workflow_id=saved["id"])["workflow"] == saved


@pytest.mark.parametrize("change", ["disabled", "rebound"])
def test_queued_tool_rechecks_dependency_and_target_before_gate(scene, change):
    from tests.test_automation import drain, tick

    app, c, ident = scene
    saved = ok(c.post(PLANS + "/save", json=body(c, ident)))
    sid = commit(c, request_body(sample("EARLY", events=[PENDING, LATE])))[
        "first_sample"
    ]
    args = {
        "operation": "frozen-tool-queue",
        "auto_gate": True,
        "plan": {"strategy": "strict", "workflow_id": saved["id"], "sample_ids": [sid]},
    }
    run = ok(c.post(URL + "/automated-runs", json=args))
    path = URL + "/" + run["id"]
    assert tick(app) and ok(c.get(path))["state"] == "candidate"
    if change == "disabled":
        ok(c.post(ROOT + "/plugins/" + ident + "/status", json={"active": False}))
    else:
        with app.state.connect(write=True) as db:
            db.execute(
                """UPDATE targets SET config=json_set(config,'$.source','different-fixture') WHERE tenant='jc' AND id='booking'"""
            )
    drain(app)
    stopped = ok(c.get(path))
    assert stopped["automation"]["status"] == "failed" and stopped["state"] == "review"
    assert "gate" not in stopped and not stopped.get("plan_digest")
    assert saved["id"] in ok(c.get(PLANS + "/catalog"))["disabled_workflow_ids"]
    assert ok(c.post(URL + "/automated-runs", json=args))["id"] == run["id"]
    with app.state.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM opt_gates").fetchone()[0] == 0


@pytest.mark.parametrize(
    "field,value",
    [("recording", "missing"), ("external_calls", 1), ("external_verified", True)],
)
def test_flow_receipt_does_not_certify_an_inconsistent_tool_response(
    scene, monkeypatch, field, value
):
    from fdg import capabilities

    _, c, ident = scene
    saved = ok(c.post(PLANS + "/save", json=body(c, ident)))
    sid = commit(c, request_body(sample("BAD-RECEIPT")))["first_sample"]
    actual = capabilities.invoke

    def inconsistent(*args, **kwargs):
        reply = actual(*args, **kwargs)
        reply[field] = value
        return reply

    monkeypatch.setattr(capabilities, "invoke", inconsistent)
    result = c.post(URL, json={"sample_ids": [sid], "workflow_id": saved["id"]})
    assert result.status_code == 409
    assert not ok(c.get(URL))["runs"]


def test_workflow_save_receipt_is_atomic_scoped_and_versioned(scene):
    app, c, ident = scene
    flow = body(c, ident)
    key = "flow-operation-001"
    path = PLANS + "/receipt/" + key
    headers = {"Idempotency-Key": key}

    def save(data, token=headers):
        return c.post(PLANS + "/save", json=data, headers=token)

    saved = ok(save(flow))
    assert ok(save(flow)) == saved
    receipt = ok(c.get(path))
    assert receipt == {
        "tenant": "jc",
        "actor": "fde",
        "operation_id": key,
        "status": "recorded",
        "workflow": saved,
    }
    assert save(dict(flow, name="其他输入")).status_code == 409
    assert save(dict(flow, parent=saved["id"])).status_code == 409
    assert save(flow, {"Idempotency-Key": "bad"}).status_code == 422
    next_flow = dict(flow, parent=saved["id"])
    next_key = {"Idempotency-Key": "flow-operation-002"}
    newer = ok(save(next_flow, next_key))
    assert newer["revision"] == 2 and newer["family"] == saved["family"]
    assert ok(save(next_flow, next_key)) == newer
    assert save(next_flow, {}).status_code == 409
    assert ok(c.get(path)) == receipt
    assert key not in c.get(PLANS + "/catalog").text
    with client_for(app, "approver") as reviewer, client_for(app, "fde", "hl") as io:
        assert reviewer.get(path).status_code == io.get(path).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE tenant='jc' AND user_id='expert1'"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='optimization.workflow.save'"
            ).fetchone()[0]
            == 2
        )
    with client_for(app, "expert1") as other:
        assert ok(other.get(path))["status"] == "missing"
        another = ok(other.post(PLANS + "/save", json=flow, headers=headers))
        assert another["family"] != saved["family"]
        assert ok(other.get(path))["workflow"] == another
    assert ok(c.get(path)) == receipt


def test_workflow_save_receipt_concurrent_replay_creates_one_version(scene):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    app, c, ident = scene
    plan = body(c, ident)
    barrier = Barrier(2)

    def submit(client):
        barrier.wait(timeout=5)
        return ok(
            client.post(
                PLANS + "/save",
                json=plan,
                headers={"Idempotency-Key": "concurrent-001"},
            )
        )

    with client_for(app) as tab, ThreadPoolExecutor(2) as pool:
        left, right = pool.map(submit, [c, tab])
    assert left == right
    assert ok(c.get(PLANS + "/catalog"))["saved"] == [left]


def test_workflow_save_receipt_upgrade_retains_unkeyed_history(tmp_path):
    from fdg.core import connect, dump
    from fdg.main import create_app
    from fdg.opt_protocol import DEFAULT, fingerprint

    path = tmp_path / "legacy.sqlite3"
    legacy = dict(
        DEFAULT,
        id="recipe_old",
        family="flow_old",
        revision=1,
        digest=fingerprint(DEFAULT),
        created_at="2026-12-19T00:00:00+00:00",
    )
    with connect(path, write=True) as db:
        db.execute("""CREATE TABLE opt_workflows(
            tenant TEXT, id TEXT, family TEXT, revision INTEGER, data TEXT,
            actor TEXT, created_at TEXT, PRIMARY KEY(tenant,id),UNIQUE(tenant,family,revision))""")
        db.execute(
            "INSERT INTO opt_workflows VALUES ('jc','recipe_old','flow_old',1,?,'fde',?)",
            (dump(legacy), legacy["created_at"]),
        )

    with client_for(create_app(path, testing=True)) as c:
        assert ok(c.get(PLANS + "/catalog"))["saved"] == [legacy]
        receipt = PLANS + "/receipt/after-upgrade"
        assert ok(c.get(receipt))["status"] == "missing"
        payload = dict(DEFAULT, parent=legacy["id"])
        headers = {"Idempotency-Key": "after-upgrade"}
        newer = ok(c.post(PLANS + "/save", json=payload, headers=headers))
        assert newer["revision"] == 2 and newer["family"] == legacy["family"]
    with client_for(create_app(path, testing=True)) as restarted:
        assert ok(restarted.get(receipt))["workflow"] == newer
        assert (
            ok(restarted.post(PLANS + "/save", json=payload, headers=headers)) == newer
        )
        assert ok(restarted.get(PLANS + "/catalog"))["saved"] == [newer, legacy]


def test_workflow_save_receipt_rolls_back_with_audit_and_rechecks_access(
    scene, monkeypatch
):
    from fastapi import HTTPException
    from fdg import opt_protocol

    app, c, ident = scene
    plan = body(c, ident)
    key = {"Idempotency-Key": "audit-rollback"}
    path = PLANS + "/receipt/audit-rollback"

    def unavailable(*args):
        raise HTTPException(503, "模拟审计存储中断")

    with monkeypatch.context() as patch:
        patch.setattr(opt_protocol, "audit", unavailable)
        assert c.post(PLANS + "/save", json=plan, headers=key).status_code == 503
    assert ok(c.get(path))["status"] == "missing"
    assert ok(c.get(PLANS + "/catalog"))["saved"] == []
    saved = ok(c.post(PLANS + "/save", json=plan, headers=key))
    assert ok(c.get(path))["workflow"] == saved
    ok(c.post(ROOT + "/plugins/receipts/status", json={"active": False}))
    assert c.get(path).status_code == 409
    assert c.post(PLANS + "/save", json=plan, headers=key).status_code == 409
    assert ok(c.get(PLANS + "/catalog"))["saved"] == [saved]
