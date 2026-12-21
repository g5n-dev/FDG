"""重新采集指定反例。只用于检测已有反例，不能宣告正向路径已经通过。"""

import json
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent


def collect(name):
    env = {k: v for k, v in os.environ.items() if not k.startswith("FDG_")}
    if name == "experience" and os.getenv("FDG_VERIFY_BUILD") == "1":
        env["FDG_VERIFY_BUILD"] = "1"
    process = subprocess.run(
        [sys.executable, "-B", str(BASE / f"probe_{name}.py")],
        cwd=BASE.parents[1],
        env=env,
        text=True,
        capture_output=True,
        timeout=150,
        check=True,
    )
    return json.loads(process.stdout)


def result_access_failure(contract):
    observations = contract["result_access"]
    if set(observations) != {"hl", "jc"}:
        raise ValueError("A15 必须完成两个租户的实测")
    failed = contract["io_result_registration_http"] != 409
    for tenant, record in observations.items():
        known, missing = record["facts"]
        if (
            record["tenant"] != tenant
            or not known["sample"]
            or not missing["sample"]
            or known["sample"] == missing["sample"]
        ):
            raise ValueError("A15 缺失独立的已知和无回执样本")
        valid = (
            record["denied_http"] == 409
            and record["granted"] is True
            and record["active"] is True
            and record["source_mode"] == "io"
            and all(
                f["preview_mode"] == f["mode"] == "result" and f["no_trace"] is True
                for f in (known, missing)
            )
            and known["preview_status"]
            == known["result_status"]
            == known["status"]
            == "PENDING"
            and known["preview_false_claims"] == 1
            and known["false_claim"] is True
            and missing["preview_status"] == missing["status"] == "UNKNOWN"
            and missing["preview_false_claims"] == 0
            and missing["false_claim"] is None
            and record["history_before"] is True
            and record["revoked"] is True
            and record["hidden"] is True
            and record["preview_after_http"] == record["commit_after_http"] == 403
        )
        failed |= not valid
    return failed


def observed(data):
    test = data["experience"]
    loop = data["loop"]
    core = data["kernel"]["probes"]
    contract = data["contract"]
    old, new = contract["rules"]
    stale = test["changed_request_with_stale_gold"]
    ctrl = test["output_only_control"]
    scope = test["holdout"]["after"]
    objective = loop["objective"]
    base = core["baseline"]
    feedback = test["service_followup"]
    locked = loop["customer_followup"]["after_holdout_fixture"]
    if not (
        ctrl["evaluation_http"] == 200
        and ctrl["passed"] == ctrl["total"]
        and ctrl["case_state"] == "closed"
        and ctrl["old_anchor_matches_current_text"]
        and not stale["old_anchor_matches_current_text"]
        and stale["evaluation_http"] in (200, 409)
    ):
        raise ValueError("A07 对照或输入锚点未按预期构造")
    single, bulk = test["detail_to_questionnaire"], test["bulk"]
    if bulk["selected"] <= bulk["server_limit"] or test["campaigns_created"]:
        raise ValueError("问卷超限对照未建立或发生意外派发")
    if not (
        objective["full_original"]
        == objective["original_rechecked_not_candidate"]
        == ["fail", "fail", "pass"]
        and objective["io_original"] == ["unknown", "fail", "pass"]
        and base["eligible"] == 3
        and base["observed_false_claims"] == 0
        and base["simulated_baseline_false_claims"] == 2
        and base["candidate_false_claims"] == 0
    ):
        raise ValueError("日期原题或历史与模拟差异对照失效")
    date_checks = [
        (x["turn"], x["stage"], x["result"])
        for x in objective["objective_checks"] or []
        if x["sample_id"] == "MC-01" and x["gold_version"] == 1 and x["field"] == "日期"
    ]
    mixed = core["mixed_evidence"]
    if mixed["preview_http"] != 200:
        raise ValueError("异源会话与回执预览失败")
    targets = core["targets"]
    graphs = targets["rule_impact"]["queries"]
    if len(graphs) != 3 or any(g["batch_items"] != 1 for g in graphs):
        raise ValueError("A04 独立批次对照失效")

    def blocked_compare(case, counts):
        return (
            case["state"] == "handoff"
            and case["field"] == "scope.compare"
            and case["target"] is None
            and case["used"] == 0
            and not case["plan"]
            and not case["queue"]
            and case["forward_http"] == [409, 409, 409]
            and case["all_accounted_for"]
            and len(case["split"]) == 2
            and len({tuple(scope[:2]) for scope in case["scopes"]}) == 2
            and sorted(row[2] for row in case["scopes"]) == counts
            and all(
                x["state"] == "ready" and x["groups"] == 1 and x["same_scope"]
                for x in case["split"]
            )
        )

    def reconciled(graph, domain):
        scope = graph["scope"]
        rows = scope["items"]
        return (
            graph["impact"] == scope["batch"] == sum(x["in_batch"] for x in rows) == 1
            and scope["global"]
            == len({(x["target_id"], x["environment"], x["request_id"]) for x in rows})
            == 3
            and scope["domain"] == sum(x["in_domain"] for x in rows) == domain
        )

    plugins, workflow = core["plugins"], core["workflow"]
    recording, missing = plugins["recording_controls"]
    if not (
        recording["events"] == 2
        and missing["events"] == 0
        and workflow["example_protocol"] == "fdg/0.1"
        and workflow["actual_tool_invocations"] == 1
    ):
        raise ValueError("A13 回执对照或 A14 流程调用未触发")
    return {
        "A01": not (
            objective["state"] == "handoff"
            and objective["actual_policy_field"]
            == objective["objective"]
            == "dialogue.date"
            and date_checks
            == [(2, "保存状态", "fail"), (3, "对外回复", "fail"), (4, "纠正后", "pass")]
            and objective["forward_http"] == [409, 409]
            and objective["used"] == 0
            and objective["handoff_items"] > 0
            and not objective["has_gate"]
            and not objective["has_plan"]
        ),
        "A02": not (
            base["states"] == ["ready", "candidate", "review"]
            and base["gate"]["passed"] is True
            and base["frozen_observed"]["known"] == 3
            and base["frozen_observed"]["false_claims"] == 0
            and base["historical_check"]["passed"] is False
            and base["historical_check"]["fixed"] == 0
            and not base["has_plan"]
        ),
        "A03": mixed["reproduced"]
        or not (
            mixed["preview_blocked"]
            and not mixed["has_digest"]
            and mixed["commit_http"] is None
            and mixed["status_at_reply"] is None
        ),
        "A04": targets["reproduced"]
        or targets["rule_impact"]["reproduced"]
        or not (
            targets["same_request_number_http"]
            == targets["distinct_request_numbers_http"]
            == 422
            and targets["environment_controls"] == [422, 422, 200, 200]
            and blocked_compare(targets["instance_comparison"], [1, 2])
            and blocked_compare(targets["environment_comparison"], [2, 2])
            and all(reconciled(g, n) for g, n in zip(graphs, (1, 2, 2), strict=True))
        ),
        "A05": single["silently_substituted_other_sample"]
        or single["selected"] != 0
        or single["preview_enabled"],
        "A06": bulk["preview_enabled"],
        "A07": ctrl["old_anchor_matches_current_text"]
        and not stale["old_anchor_matches_current_text"]
        and stale["candidate_day"] != stale["customer_goal"]
        and (
            stale["case_state"] == "closed"
            or (stale["evaluation_http"] == 200 and stale["passed"] == stale["total"])
        ),
        "A08": old["passed"] == old["total"]
        and new["passed"] < new["total"]
        and contract["close_using_saved_report_http"] == 200,
        "A09": scope["visible_campaigns"] == 0
        and (scope["dashboard_pending"] > 0 or scope["expert_inbox"] > 0),
        "A10": locked["read_http"] == 404
        and locked["submit_without_followup_http"] == 200,
        "A11": feedback["open_cases"] != 1 or feedback["owned_by_visitor"] > 0,
        "A12": feedback["insights_contains_raw_synthetic_email"]
        or feedback["case_reason_contains_raw_synthetic_email"]
        or any(loop["customer_followup"]["synthetic_phone_visible"].values()),
        "A13": plugins["reproduced"]
        or not (
            plugins["original_binding"] == plugins["renamed_binding"] == "blocked"
            and plugins["registration_http"] == plugins["renamed_http"] == 422
            and plugins["enable_http"] is None
            and plugins["invoke_http"] is None
            and recording["recording"] == "present"
            and recording["status"] == "PENDING"
            and missing["recording"] == "missing"
            and missing["status"] == "UNKNOWN"
            and all(
                r["mode"] == "snapshot_only"
                and r["external_calls"] == 0
                and r["external_verified"] is False
                for r in [recording, missing]
            )
            and plugins["disabled_http"] == 409
            and data["kernel"]["connections_attempted"] == 0
        ),
        "A14": workflow["reproduced"]
        or not (
            workflow["extracted_tool_visible_in_plan_catalog"]
            and workflow["roundtrip"]
            and workflow["example_validation_http"] == 422
            and workflow["runtime_protocol"] == "fdg/optimization@1"
            and all(
                key in workflow["detail"]
                for key in ["WorkflowTemplate", "trigger", "steps", "limits", "pins"]
            )
            and workflow["receipt"]["verified"] == 1
            and workflow["receipt"]["external_calls"] == 0
            and workflow["replay_status"] == "PENDING"
            and workflow["disable_http"] == [409, 409]
            and workflow["disabled_in_catalog"]
            and workflow["history_preserved"]
            and workflow["restored_state"] == "ready"
        ),
        "A15": result_access_failure(contract),
        "A16": loop["experiment_decision"]["outcome"] == "improved",
    }


def main():
    try:
        data = {k: collect(k) for k in ("kernel", "loop", "experience", "contract")}
        flags = observed(data)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"无法完成采集，需核对测试前置条件和响应结构。{exc}", file=sys.stderr)
        return 2
    print(
        json.dumps(
            {
                "scope": "synthetic counterexamples only",
                "reproduced": [k for k, v in flags.items() if v],
                "needs_positive_retest": [k for k, v in flags.items() if not v],
                "controls": {
                    "objective": data["loop"]["objective"],
                    "historical_vs_simulated": data["kernel"]["probes"]["baseline"],
                    "mixed_evidence": data["kernel"]["probes"]["mixed_evidence"],
                    "plugins": data["kernel"]["probes"]["plugins"],
                    "outbound_attempts": data["kernel"]["connections_attempted"],
                    "workflow": data["kernel"]["probes"]["workflow"],
                    "target_binding": data["kernel"]["probes"]["targets"],
                    "original_input": data["experience"]["output_only_control"],
                    "changed_input": data["experience"][
                        "changed_request_with_stale_gold"
                    ],
                    "result_access": data["contract"]["result_access"],
                    "io_result_registration_http": data["contract"][
                        "io_result_registration_http"
                    ],
                    "current_rubric": data["contract"]["close_using_saved_report_http"],
                    "partition": data["experience"]["holdout"],
                    "selection": data["experience"]["detail_to_questionnaire"],
                    "over_limit": data["experience"]["bulk"],
                    "customer": data["loop"]["customer_followup"],
                    "experiment": data["loop"]["experiment_decision"],
                },
            },
            indent=2,
        )
    )
    return 1 if any(flags.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
