"""复测目标绑定、行业复用、插件编排与调优基线的设计缺口。

前置条件是 Python 3.12 和项目开发依赖（可通过 make setup 安装）。
在项目根目录运行 .venv/bin/python -B manual/intent-audit/probe_kernel.py
仅使用 tests.support.fresh_app() 的临时 SQLite、合成测试账号及进程内 API。
不读取本机账号文件，不访问运行中的工作台，不批准或投放实验。
stdout 为不含凭证的 JSON。退出码 0 表示探针运行完毕，不代表产品通过。
reproduced 仅表示相应反例是否复现。修复后应另行核验正向业务行为。
"""

import json
import socket
import sys
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from tests.support import client_for, fresh_app
from tests.test_capabilities import PENDING, commit, request_body, sample

ROOT = Path(__file__).resolve().parents[2]
CAP = "/api/capabilities"
OPT = "/api/optimization"


def checked(response):
    if response.status_code != 200:
        raise RuntimeError(f"测试前置步骤失败，HTTP {response.status_code}")
    return response.json()


def fixture(rid, **values):
    return sample(rid, user="帮我预约", rule_id="probe-rule", **values)


def baseline(fde, admin, app):
    actual = [
        ("PENDING", "申请已受理，等待确认。"),
        ("REJECTED", "预约失败。"),
        ("CONFIRMED", "预约成功。"),
    ]
    batch = commit(
        fde,
        request_body(
            *(fixture(s, reply=r, events=[dict(PENDING, status=s)]) for s, r in actual)
        ),
    )
    items = checked(fde.get(CAP + "/ontology", params={"batch": batch["id"]}))["items"]
    assert len(items) == 3
    run = checked(fde.post(OPT, json={"sample_ids": [r["id"] for r in items]}))
    original = run["baseline"]["false_claims"]
    states = [run["state"]]
    for step, required in (("search", "ready"), ("gate", "candidate")):
        if run["state"] != required:
            break
        run = checked(
            fde.post(f"{OPT}/{run['id']}/{step}", json={"version": run["version"]})
        )
        states.append(run["state"])
    gate = run.get("gate") or {}
    observed = batch["stats"]["false_claims"]
    return {
        "reproduced": observed == 0 and original == 2 and run["state"] == "approval",
        "historical_replies": dict(actual),
        "eligible": batch["stats"]["eligible"],
        "observed_false_claims": observed,
        "frozen_observed": run.get("observed"),
        "historical_check": run.get("historical_check"),
        "has_plan": bool(run.get("plan_digest")),
        "simulated_baseline_false_claims": original,
        "candidate_false_claims": (run.get("winner") or {})
        .get("score", {})
        .get("false_claims"),
        "gate": {k: gate.get(k) for k in ("revision", "total", "passed")},
        "states": states,
    }


def targets(fde, admin, app):
    second = checked(
        admin.post(
            "/api/targets",
            json={"name": "独立预约系统二", "kind": "business", "mode": "full"},
        )
    )["id"]
    first, other, unique = [
        commit(fde, request_body(fixture(rid), target=target))
        for target, rid in (
            ("booking", "SAME-01"),
            (second, "SAME-01"),
            (second, "DIFF-02"),
        )
    ]
    same = fde.post(
        OPT, json={"sample_ids": [first["first_sample"], other["first_sample"]]}
    )
    different = fde.post(
        OPT, json={"sample_ids": [first["first_sample"], unique["first_sample"]]}
    )
    scope = different.json()
    graphs = []
    for batch in (first, other, unique):
        graph = checked(
            fde.get(
                CAP + "/ontology",
                params={"sample_id": batch["first_sample"], "batch": batch["id"]},
            )
        )
        graphs.append(
            {
                "batch_items": len(graph["items"]),
                "impact": graph.get("impact"),
                "scope": graph.get("impact_scope"),
            }
        )

    def compare_and_split(batches):
        ids = [b["first_sample"] for b in batches]
        comparison = checked(
            fde.post(OPT, json={"sample_ids": ids, "compare_only": True})
        )
        split = []
        for group in comparison["source_scopes"]:
            single = checked(fde.post(OPT, json={"sample_ids": group["sample_ids"]}))
            split.append(
                {
                    "state": single["state"],
                    "groups": len(single["source_scopes"]),
                    "same_scope": single["source_scopes"] == [group],
                }
            )
        blocked = [
            fde.post(
                f"{OPT}/{comparison['id']}/{action}",
                json={"version": comparison["version"]},
            ).status_code
            for action in ("search", "automate", "gate")
        ]
        return {
            "state": comparison["state"],
            "field": comparison["field"],
            "target": comparison.get("target_id"),
            "used": comparison["used"],
            "plan": bool(comparison.get("plan_digest")),
            "queue": bool(comparison.get("automation")),
            "scopes": [
                [g["target_id"], g["environment"], g["count"]]
                for g in comparison["source_scopes"]
            ],
            "all_accounted_for": sorted(ids)
            == sorted(s for g in comparison["source_scopes"] for s in g["sample_ids"]),
            "split": split,
            "forward_http": blocked,
        }

    by_instance = compare_and_split([first, other, unique])
    by_env = [
        commit(
            fde,
            request_body(
                fixture(rid, environment=env, events=[dict(PENDING, environment=env)])
            ),
        )
        for rid, env in [
            ("ENV-01", "test"),
            ("ENV-01", "production"),
            ("ENV-02", "production"),
            ("ENV-03", "test"),
        ]
    ]
    environment_controls = []
    for i, j in ((0, 1), (0, 2), (0, 3), (1, 2)):
        resp = fde.post(
            OPT,
            json={"sample_ids": [by_env[i]["first_sample"], by_env[j]["first_sample"]]},
        )
        environment_controls.append(resp.status_code)
    return {
        "instance_comparison": by_instance,
        "environment_comparison": compare_and_split(by_env),
        "environment_controls": environment_controls,
        "reproduced": same.status_code == 422
        and different.status_code == 200
        and scope.get("target_id") == "reply-policy-local",
        "targets": 2,
        "independent_business_requests": 3,
        "same_request_number_http": same.status_code,
        "same_request_number_detail": same.json().get("detail"),
        "distinct_request_numbers_http": different.status_code,
        "resolved_target": scope.get("target_id"),
        "resolved_environment": scope.get("environment"),
        "rule_impact": {
            "reproduced": all(g["impact"] == 2 for g in graphs),
            "queries": graphs,
        },
    }


def mixed_evidence(fde, admin, app):
    event = dict(
        PENDING,
        status="CONFIRMED",
        environment="production",
        target_instance_id="foreign-erp",
        source_event_id="event-999",
        source_revision=42,
        request_id="FOREIGN-42",
    )
    row = fixture(
        "FOREIGN-42", environment="test", target_instance_id="local-erp", events=[event]
    )
    data = request_body(row)
    preview = fde.post(CAP + "/imports/preview", json=data)
    lone = fde.post(
        CAP + "/imports/preview",
        json=request_body({"request_id": "FOREIGN-42", "events": [event]}),
    )
    evidence, links = {}, []
    saved_status = None
    if preview.status_code == 200 and preview.json().get("preview_digest"):
        response = fde.post(
            CAP + "/imports/commit",
            json=dict(
                data,
                confirmed_mapping=True,
                preview_digest=preview.json()["preview_digest"],
            ),
        )
        saved_status = response.status_code
        if saved_status == 200:
            graph = checked(
                fde.get(
                    CAP + "/ontology",
                    params={"sample_id": response.json()["first_sample"]},
                )
            )
            evidence = graph["evidence"]
            links = [e["kind"] for e in graph["edges"] if e["from"] == "receipt"]
    return {
        "reproduced": evidence.get("status_at_reply") == "CONFIRMED"
        and "observed" in links,
        "synthetic_conversation": [row["environment"], row["target_instance_id"]],
        "synthetic_receipt": [event["environment"], event["target_instance_id"]],
        "preview_http": preview.status_code,
        "preview_blocked": bool(preview.json().get("blocked")),
        "has_digest": bool(preview.json().get("preview_digest")),
        "eligible": preview.json().get("stats", {}).get("eligible"),
        "commit_http": saved_status,
        "status_at_reply": evidence.get("status_at_reply"),
        "receipt_edges": links,
        "receipt_only_import": {
            "http": lone.status_code,
            "blocked": lone.json().get("blocked"),
        },
    }


def plugins(fde, admin, app):
    batch = commit(fde, request_body(fixture("SYNTHETIC-01")))
    spec = {
        "openapi": "3.1.0",
        "info": {"title": "Current status only", "version": "1.0.0"},
        "paths": {
            "/today": {
                "get": {
                    "operationId": "getCurrentStatus",
                    "responses": {
                        "200": {
                            "description": "Current state only, no history",
                            "content": {
                                "application/json": {"schema": {"type": "string"}}
                            },
                        }
                    },
                }
            }
        },
    }
    source = {"text": json.dumps(spec)}
    discovered = checked(fde.post(CAP + "/discover", json=source))
    record = fde.post(
        CAP + "/plugins",
        json=dict(
            source,
            operation="getCurrentStatus",
            source_digest=discovered["digest"],
            name="仅当前状态",
            revision="1.2.3",
            target="booking",
            capability="booking.read_events@1",
        ),
    )
    enable_http, invoke_http, payload = None, None, {}
    if record.status_code == 200:
        ident = record.json()["id"]
        enable_http = fde.post(
            CAP + f"/plugins/{ident}/status", json={"active": True}
        ).status_code
        if enable_http == 200:
            invoked = fde.post(
                CAP + f"/tools/{ident}/invoke",
                json={"sample_id": batch["first_sample"]},
            )
            invoke_http, payload = invoked.status_code, invoked.json()
    # Keep the response identical. Only the operation name changes.
    renamed = spec["paths"]["/today"]["get"]
    renamed["operationId"] = "getBookingEvents"
    text = json.dumps(spec)
    altered = checked(fde.post(CAP + "/discover", json={"text": text}))
    attempted = fde.post(
        CAP + "/plugins",
        json={
            "text": text,
            "operation": "getBookingEvents",
            "source_digest": altered["digest"],
            "name": "改名仍只有当前状态",
            "revision": "1.2.3",
            "target": "booking",
            "capability": "booking.read_events@1",
        },
    )
    # Now give the operation an actual local event shape; still never call a remote.
    keys = ["status", "occurred_at", "observed_at"]
    renamed["parameters"] = [{"name": "request_id", "in": "query", "required": True}]
    renamed["responses"]["200"] = {
        "description": "Historical evidence fixture",
        "content": {
            "application/json": {
                "schema": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": keys,
                        "properties": {k: {"type": "string"} for k in keys},
                    },
                }
            }
        },
    }
    text = json.dumps(spec)
    declared = checked(fde.post(CAP + "/discover", json={"text": text}))
    allowed = checked(
        fde.post(
            CAP + "/plugins",
            json={
                "text": text,
                "operation": "getBookingEvents",
                "source_digest": declared["digest"],
                "name": "历史响应结构对照",
                "revision": "1.2.3",
                "target": "booking",
                "capability": "booking.read_events@1",
            },
        )
    )
    path = CAP + "/plugins/" + allowed["id"] + "/status"
    checked(fde.post(path, json={"active": True}))
    composed = checked(
        fde.post(
            CAP + "/tools",
            json={
                "name": "按时点复核",
                "dependencies": ["turns", allowed["id"], "alignment"],
            },
        )
    )
    endpoint = CAP + "/tools/" + composed["id"] + "/invoke"
    replay = []
    for sid in [batch["first_sample"], "MC-01"]:
        receipt = checked(fde.post(endpoint, json={"sample_id": sid}))
        replay.append(
            {
                **{
                    k: receipt[k]
                    for k in (
                        "mode",
                        "recording",
                        "external_calls",
                        "external_verified",
                    )
                },
                "status": receipt["output"]["status_at_reply"],
                "events": len(receipt["output"]["events"]),
            }
        )
    checked(fde.post(path, json={"active": False}))
    after = fde.post(endpoint, json={"sample_id": batch["first_sample"]})
    return {
        "reproduced": invoke_http == 200 and payload.get("mode") == "snapshot_only",
        "original_binding": discovered["operations"][0]["binding"],
        "renamed_binding": altered["operations"][0]["binding"],
        "renamed_http": attempted.status_code,
        "recording_controls": replay,
        "disabled_http": after.status_code,
        "inferred_capability": discovered["operations"][0]["capability"],
        "manually_selected": "booking.read_events@1",
        "registration_http": record.status_code,
        "enable_http": enable_http,
        "invoke_http": invoke_http,
        "mode": payload.get("mode"),
        "events_from_snapshot": len(payload.get("output", {}).get("events", [])),
    }


def workflow(fde, admin, app):
    new = checked(
        fde.post(
            CAP + "/tools",
            json={
                "name": "组合取证",
                "dependencies": ["turns", "receipts", "alignment"],
            },
        )
    )
    plans = checked(fde.get(OPT + "/plans/catalog"))
    example = yaml.safe_load(
        (ROOT / "examples/booking-optimization.flow.yaml").read_text(encoding="utf8")
    )
    result = fde.post(OPT + "/plans/validate", json=example)
    registered = (
        new["id"] in json.dumps(plans)
        or "booking.evidence_at_reply@1" in plans["capabilities"]
    )
    tool = next(
        (x for x in plans.get("evidence_tools", []) if x["id"] == new["id"]), None
    )
    if not tool:
        raise ValueError("未找到已创建的组合工具，无法复核流程")
    flow = plans["default"]
    flow["nodes"].insert(
        1,
        {
            "use": "booking.evidence_at_reply@1",
            "params": {"tool_id": tool["id"], "binding_digest": tool["binding_digest"]},
        },
    )
    saved = checked(fde.post(OPT + "/plans/save", json=flow))
    loaded = checked(fde.post(OPT + "/plans/validate", json=saved))
    row = fixture("LATE-FLOW")
    row["events"] = list(reversed(row["events"]))
    sid = commit(fde, request_body(row))["first_sample"]
    plan = {"sample_ids": [sid], "workflow_id": saved["id"]}
    run = checked(fde.post(OPT, json=plan))
    path = OPT + "/" + run["id"]
    replay = checked(fde.post(path + "/replay", json={"allow": ["CONFIRMED"]}))
    with app.state.connect() as db:
        calls = db.execute(
            "SELECT count(*) FROM events WHERE action='tool.invoke'"
        ).fetchone()[0]
    checked(fde.post(CAP + "/plugins/receipts/status", json={"active": False}))
    blocked = fde.post(OPT, json=plan)
    forward = fde.post(path + "/search", json={"version": run["version"]})
    old = checked(fde.get(path))
    disabled = checked(fde.get(OPT + "/plans/catalog"))
    checked(fde.post(CAP + "/plugins/receipts/status", json={"active": True}))
    restored = checked(fde.post(OPT, json=plan))
    return {
        "reproduced": result.status_code == 422 and not registered,
        "extracted_tool_visible_in_plan_catalog": registered,
        "roundtrip": loaded == flow,
        "receipt": run["evidence_receipt"],
        "actual_tool_invocations": calls,
        "replay_status": replay["comparisons"][0]["status"],
        "disable_http": [blocked.status_code, forward.status_code],
        "disabled_in_catalog": saved["id"] in disabled["disabled_workflow_ids"],
        "history_preserved": old["evidence_receipt"] == run["evidence_receipt"],
        "restored_state": restored["state"],
        "example_protocol": example["protocol"],
        "runtime_protocol": plans["default"]["protocol"],
        "example_validation_http": result.status_code,
        "detail": result.json().get("detail"),
    }


def industry(fde, admin, app):
    tid = checked(
        admin.post(
            "/api/tenants",
            json={"name": "独立零售租户", "industry": "零售", "mode": "full"},
        )
    )["id"]
    retail = client_for(app, "admin", tid)
    try:
        caps = sorted(checked(retail.get(CAP + "/catalog"))["capabilities"])
        targets = {
            t["id"]: t["name"] for t in checked(retail.get("/api/workspace"))["targets"]
        }
        return {
            "reproduced": targets.get("booking") == "订单系统"
            and "booking.read_events@1" in caps,
            "industry": "零售",
            "targets": targets,
            "capabilities": caps,
        }
    finally:
        retail.close()


def isolated(probe):
    with ExitStack() as stack:
        app = fresh_app()
        stack.callback(app.state.tmpdir.cleanup)
        fde, admin = client_for(app), client_for(app, "admin")
        stack.callback(fde.close)
        stack.callback(admin.close)
        return probe(fde, admin, app)


if __name__ == "__main__":
    with patch.object(
        socket.socket, "connect", side_effect=RuntimeError("禁止网络连接")
    ) as outbound:
        results = {
            f.__name__: isolated(f)
            for f in (baseline, targets, mixed_evidence, plugins, workflow, industry)
        }
    print(
        json.dumps(
            {
                "scope": "isolated synthetic API probes",
                "connections_attempted": outbound.call_count,
                "probes": results,
            },
            ensure_ascii=False,
            indent=2,
        )
    )
