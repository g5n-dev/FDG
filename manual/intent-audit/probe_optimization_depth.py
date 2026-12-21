"""合成调优对照。仅使用 TestClient、临时库和本地队列，不连接企业或生产服务。"""

import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from fdg.opt_rules import assign_arm, fingerprint  # noqa: E402
from tests.support import client_for, fresh_app  # noqa: E402
from tests.test_automation import drain, read  # noqa: E402
from tests.test_capabilities import (  # noqa: E402
    PENDING,
    TIME,
    commit,
    preview,
    request_body,
    sample,
)
from tests.test_optimization import URL, act, ok, start  # noqa: E402


def automatic(app, fde, ids, operation):
    initial = ok(
        fde.post(
            URL + "/automated-runs",
            json={
                "operation": operation,
                "plan": {"sample_ids": ids},
                "auto_gate": True,
            },
        )
    )
    drain(app)
    return read(fde, initial)


def outcome(run):
    gate = run.get("gate", {})
    return {
        "state": run["state"],
        "known": run["baseline"]["known"],
        "unknown": run["baseline"]["unknown"],
        "pending": run["intent_check"].get("pending"),
        "repairs": len(run["intent_check"].get("repairs", [])),
        "allowed": run.get("winner", {}).get("allow"),
        "gate_passed": gate.get("passed"),
        "gate_false_claims": gate.get("false_claims"),
        "requests_for_evidence": [
            {k: r[k] for k in ("request_id", "need")} for r in run["evidence_requests"]
        ],
    }


def roundtrip(app, fde):
    """保留三种业务状态，逐条导入实际沙盒回复。对照仅增加明确的承诺标签。"""
    baseline = automatic(app, fde, ["MC-01", "MC-02", "MC-03"], "initial-roundtrip")
    replay = ok(
        fde.post(
            f"{URL}/{baseline['id']}/replay",
            json={"allow": baseline["winner"]["allow"]},
        )
    )
    assert replay["digest"] == baseline["winner"]["digest"]
    rows = sorted(replay["comparisons"], key=lambda r: r["id"])
    assert len(rows) == 3
    outputs = {"original": outcome(baseline)}
    for mode in ("text_only", "explicit_claim"):
        ids, receipts = [], []
        for row in rows:
            answer = row["candidate"]
            event = dict(PENDING, status=row["status"])
            record = sample(
                "RET-" + row["id"],
                user="请查一下预约状态",
                reply=answer["reply"],
                events=[event],
            )
            if mode == "explicit_claim":
                record["claim"] = "true" if answer["success"] else "false"
            body = request_body(record)
            case = preview(fde, body)["cases"][0]
            ids.append(commit(fde, body)["first_sample"])
            receipts.append(
                {
                    "source": row["id"],
                    "expected_claim": answer["success"],
                    **{
                        k: case[k]
                        for k in (
                            "reply",
                            "status",
                            "quality",
                            "claim",
                            "eligible",
                            "false_claim",
                        )
                    },
                }
            )
        new = automatic(app, fde, ids, "loop-" + mode)
        outputs[mode] = {"records": receipts, "rerun": outcome(new)}
    variants = []
    for text in ("已预约成功。", "预约失败。", "没有预约成功。", "预约成功了吗？"):
        record = sample(
            "NEG",
            user="请查一下预约状态",
            reply=text,
            events=[dict(PENDING, status="REJECTED")],
        )
        candidate = preview(fde, request_body(record))["cases"][0]
        variants.append({k: candidate[k] for k in ("reply", "claim", "false_claim")})
    outputs["rejected_paraphrases"] = variants
    outputs["reproduced"] = (
        outputs["original"]["gate_passed"] is True
        and outputs["text_only"]["rerun"]["known"] < 3
        and outputs["text_only"]["rerun"]["gate_passed"] is False
        and outputs["explicit_claim"]["rerun"]["gate_passed"] is True
    )
    return outputs


def turns(fde):
    dialogue = [
        (1, "user", "请帮我改期。"),
        (1, "assistant", "正在处理。"),
        (2, "user", "改到哪一天？"),
        (2, "assistant", "周一。"),
        (3, "user", "确定了吗？"),
        (3, "assistant", "已为您预约成功。"),
    ]
    results = []
    for target in (1, 3):
        record = {
            "id": "DST-" + str(target),
            "title": "核实预约改期",
            "chat": [{"turn": t, "role": r, "text": s} for t, r, s in dialogue],
            "meta": {
                "cutoff": 1,
                "response_turn": target,
                "replied_at": TIME,
                "question": "预约是否已成功？",
                "fields": ["回复"],
            },
            "trace": {"events": [PENDING]},
        }
        body = dict(request_body(record), format="dialogue")
        case = preview(fde, body)["cases"][0]
        sid = commit(fde, body)["first_sample"]
        frozen = start(fde, sample_ids=[sid])["snapshot"][0]
        results.append(
            {
                "input_cutoff": 1,
                "requested_response_turn": target,
                "preview_reply": case["reply"],
                "preview_false_claim": case["false_claim"],
                "snapshot_reply": frozen["response"],
                "snapshot_turn": frozen["turn"],
                "snapshot_response_turn": frozen.get("response_turn"),
                "reply_text_occurs_at": [
                    t
                    for t, role, s in dialogue
                    if role == "assistant" and s == frozen["response"]
                ],
            }
        )
    return {
        "control": results[0],
        "later_reply": results[1],
        "reproduced": results[1]["reply_text_occurs_at"] == [3]
        and results[1]["snapshot_turn"] == 1
        and results[1]["snapshot_response_turn"] is None,
    }


def scenario(fde, approver, confirmations, missing=0):
    """按已知本地分组函数平衡两组，各 100 位合成用户，仅验证决策分支。"""
    run = start(fde, sample_ids=["MC-01", "MC-02", "MC-03"], pct=50)
    for action in ("search", "gate", "approve", "stage", "verify"):
        run = act(approver if action == "approve" else fde, run, action)
    assert run["state"] == "running" and run["target"]["pct"] == 50
    groups = {"control": 0, "treatment": 0}
    rows = []
    for idx in range(2000):
        user = "SYN-" + str(idx)
        arm = assign_arm(run["id"], fingerprint(["jc", run["id"], user]), 50)
        n = groups[arm]
        if n == 100:
            continue
        if arm == "control":
            state = "CONFIRMED" if n < 60 else "PENDING"
        elif n < missing:
            state = None
        else:
            state = "CONFIRMED" if n < missing + confirmations else "PENDING"
        rows.append({"request_id": "R-" + user, "user_id": user, "status": state})
        groups[arm] += 1
        if len(rows) == 200:
            break
    assert groups == {"control": 100, "treatment": 100}
    run = act(fde, run, "feed", items=rows)
    if run["state"] == "running":
        run = act(fde, run, "finish")
    assert run["target"]["pct"] == 0 and run["restore"]["verified"]
    assert all(run["metrics"][arm]["users"] == 100 for arm in groups)
    return {
        "metrics": run["metrics"],
        "outcome": run["outcome"],
        "state": run["state"],
        "proposal_generated": "proposal" in run,
        "restored": run["restore"]["verified"],
        "published": run.get("proposal", {}).get("published", False),
    }


def guardrails(fde, approver):
    control = scenario(fde, approver, 60)
    missing = scenario(fde, approver, 60, 20)
    shifted = scenario(fde, approver, 0)
    return {
        "scope": "按组构造状态分布，只检验决策。有效确认数不是实际履约数，不能推断策略导致预约流失。",
        "matched_groups": control,
        "missing_evidence": missing,
        "no_confirmation_in_treatment": shifted,
        "reproduced": shifted["proposal_generated"]
        and shifted["metrics"]["treatment"]["valid_confirmations"] == 0
        and missing["outcome"] == "guardrail_breached"
        and control["proposal_generated"],
    }


def main():
    app = fresh_app()
    try:
        fde, approver = client_for(app), client_for(app, "approver")
        result = {
            "scope": "江城合成样本，TestClient 临时库，隔离目标，审批为测试身份。没有企业消息或真实流量。",
            "roundtrip": roundtrip(app, fde),
            "turn_anchor": turns(fde),
            "experimental_guardrails": guardrails(fde, approver),
        }
        print(json.dumps(result, indent=2, ensure_ascii=False))
    finally:
        app.state.tmpdir.cleanup()


if __name__ == "__main__":
    main()
