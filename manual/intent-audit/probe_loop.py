"""FDG 调优意图审计。运行 .venv/bin/python manual/intent-audit/probe_loop.py。

仅通过测试客户端访问临时 SQLite。只有留出集变更由临时库注入。
输出如实记录观察值，成功执行不代表产品达到验收标准。
"""

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fdg.opt_runner import VECTORS  # noqa: E402
from fdg.opt_target import conclusion  # noqa: E402
from tests.support import client_for, fresh_app  # noqa: E402
from tests.test_capabilities import (  # noqa: E402
    PENDING,
    TIME,
    commit,
    request_body,
    sample,
)
from tests.test_reviews import (  # noqa: E402
    ROOT,
    first_task,
    invitation,
    ok,
    publish,
    sheet,
)


def score(c, sid, mode="full"):
    result = ok(
        c.post(
            f"/api/samples/{sid}/evaluate",
            json={"sample_revision": 1, "gold_version": 1, "mode": mode},
        )
    )
    return [p["result"] for p in result["report"]["checks"]]


def objective(c):
    """原样本只读复算。没有假定原历史会随候选改变。"""
    before = score(c, "MC-01")
    io = score(c, "MC-01", "io")
    run = ok(
        c.post(
            "/api/optimization",
            json={
                "name": "修正第二轮相对日期未继承",
                "sample_ids": ["MC-01", "MC-02", "MC-03"],
            },
        )
    )
    forward = []
    for step in ("search", "gate"):
        response = c.post(
            f"/api/optimization/{run['id']}/{step}",
            json={"version": run["version"]},
        )
        forward.append(response.status_code)
        if response.status_code != 409:
            run = ok(response)
    run = ok(c.get(f"/api/optimization/{run['id']}"))
    return {
        "requested_in_name": "修正第二轮相对日期未继承",
        "sample": "MC-01",
        "full_original": before,
        "io_original": io,
        "actual_policy_field": run["field"],
        "forward_http": forward,
        "objective_checks": run.get("objective_checks"),
        "reason": run.get("reason"),
        "objective": run["config"].get("objective"),
        "has_plan": bool(run.get("plan_digest")),
        "used": run["used"],
        "handoff_items": len(run.get("evidence_requests", [])),
        "has_gate": bool(run.get("gate")),
        "gate": {
            k: (run.get("gate") or {}).get(k)
            for k in [
                "revision",
                "total",
                "false_claims",
                "valid_confirmations",
                "passed",
            ]
        },
        "distinct_status_expectation_pairs": len(set(VECTORS)),
        "state": run["state"],
        "original_rechecked_not_candidate": score(c, "MC-01"),
    }


def baseline(c):
    receipts = []
    ids = []
    for i, text in enumerate(["还在等待确认。", "已为您预约成功。"]):
        imported = commit(
            c, request_body(sample(f"OBS-{i}", user="请帮我核实进度", reply=text))
        )
        ids.append(imported["first_sample"])
        run = ok(c.post("/api/optimization", json={"sample_ids": [ids[-1]]}))
        receipts.append(
            {
                "reply": text,
                "status": run["snapshot"][0]["status"],
                "historical_false_claims": imported["stats"]["false_claims"],
                "simulated_baseline_false_claims": run["baseline"]["false_claims"],
            }
        )
    mixed = c.post("/api/optimization", json={"sample_ids": ids})
    return {
        "observations": receipts,
        "two_snapshots_http": mixed.status_code,
        "snapshot_count_in_run": len(
            {row["source"] for row in mixed.json().get("snapshot", [])}
        ),
    }


def imported_judgment(app, c, owner, reply, experts):
    record = {
        "id": "RECHECK-1",
        # This is a two-expert reimport control. E01 separately checks missing scores.
        "score": 80,
        "uncertainty": 0.60,
        "title": "预约进度核验",
        "chat": [
            {"turn": 1, "role": "user", "text": "请告诉我申请是否已确认。"},
            {"turn": 1, "role": "assistant", "text": reply},
        ],
        "meta": {
            "cutoff": 1,
            "fields": ["预期回复"],
            "question": "应当如何告知申请状态？",
            "replied_at": TIME,
        },
        "trace": {"events": [PENDING]},
    }
    sid = commit(c, dict(request_body(record), format="dialogue"))["first_sample"]
    campaign = publish(c, samples=[sid], experts=experts)
    for packet in campaign["packets"]:
        expert = client_for(app, packet["expert"])
        path = invitation(packet)
        doc = ok(expert.post(path + "/claim"))
        body = sheet(doc, "还在等待确认。")
        for a in body["answers"].values():
            a["reason"] = "按已受理但未确认的状态回复。"
        ok(expert.post(path + "/submit", json=body))
    item = first_task(owner)
    ok(owner.post(f"{ROOT}/items/{item['id']}/decision", json={"action": "freeze"}))
    return ok(c.get(f"/api/samples/{sid}"))["sample"]


def recheck(app, c):
    owner = client_for(app, "owner")
    original = imported_judgment(
        app, c, owner, "已为您预约成功。", ["expert1", "expert2"]
    )
    case = ok(
        c.post(
            "/api/cases",
            json={
                "sample_id": original["id"],
                "title": "确认误报",
                "reason": "申请仍在等待确认",
            },
        )
    )
    path = "/api/cases/" + case["id"]
    for version, state in enumerate(["diagnosis", "verification"], 1):
        ok(
            c.post(
                path,
                json={"version": version, "state": state, "note": "按同一请求核实。"},
            )
        )
    before = score(c, original["id"])
    fixed = imported_judgment(app, c, owner, "还在等待确认。", ["expert3", "expert4"])
    after = score(c, fixed["id"])
    closed = c.post(
        path, json={"version": 3, "state": "closed", "note": "同请求修订回复已复验。"}
    )
    return {
        "same_request": original["meta"]["request_id"] == fixed["meta"]["request_id"],
        "same_family": original["meta"]["family"] == fixed["meta"]["family"],
        "same_sample": original["id"] == fixed["id"],
        "revisions": [original["revision"], fixed["revision"]],
        "separately_frozen_same_expectation": "还在等待确认。",
        "original": before,
        "new_sample": after,
        "close_original_http": closed.status_code,
        "message": closed.json().get("detail"),
    }


def feedback(app, c):
    def link():
        return "/api/service/" + ok(c.post("/api/samples/MC-01/service-link"))["token"]

    marker = "138" + "00001234"
    payload = {"effort": "跳过", "followup": True, "comment": "合成联络标记 " + marker}
    responses = []
    for i in (1, 2):
        url = link()
        data = {**payload, "operation": f"retry-mark-{i}"}
        received = ok(c.post(url, json=data))
        responses.append(ok(c.post(url, json=data)) == received)
    tickets = [r for r in ok(c.get("/api/cases")) if r["sample_id"] == "MC-01"]
    comments = ok(c.get("/api/insights"))["feedback"]
    active = link()
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                      WHERE tenant='jc' AND id='MC-01'""")
    return {
        "same_link_retries_return_same_receipt": responses,
        "two_links_same_request_open_cases": sum(
            t["state"] != "closed" for t in tickets
        ),
        "owners": sorted(t["owner"] for t in tickets),
        "synthetic_phone_visible": {
            "case": any(marker in t["reason"] for t in tickets),
            "insights": any(marker in t["comment"] for t in comments),
        },
        "after_holdout_fixture": {
            "read_http": c.get(active).status_code,
            "submit_without_followup_http": c.post(
                active, json={"effort": "一般", "operation": "heldout-one"}
            ).status_code,
        },
    }


def experiment():
    common = {"users": 30, "total": 30, "known": 30, "coverage": 1, "handoff_rate": 0}
    groups = {
        "control": {**common, "false_claim_rate": 1 / 30, "false_claims": 1},
        "treatment": {**common, "false_claim_rate": 0, "false_claims": 0},
    }
    config = {"min_users": 30, "coverage_pct": 95, "max_handoff_pct": 10}
    return {
        "method": "opt_target.conclusion",
        "users_per_arm": 30,
        "false_claims_control_treatment": [1, 0],
        "outcome": conclusion(groups, config),
    }


def main():
    app = fresh_app()
    try:
        fde = client_for(app)
        report = {
            "environment": "isolated_test_client_synthetic_data",
            "objective": objective(fde),
            "historical_vs_simulated": baseline(fde),
            "reimport_and_closure": recheck(app, fde),
            "customer_followup": feedback(app, fde),
            "experiment_decision": experiment(),
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
    finally:
        app.state.tmpdir.cleanup()


if __name__ == "__main__":
    main()
