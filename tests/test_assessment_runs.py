"""Compare saved evaluation results by registered method and common samples."""

import json
from dataclasses import replace
from math import inf, nextafter

import pytest

from fdg import assessment_ops
from fdg.assessment_runs import (
    Adapter,
    Metric,
    _adapters,
    calculate,
    catalog,
    compare_case_rows,
    compare_runs,
    register_adapter,
    resolve_plan,
)
from fdg.tau_interaction import score_interactions
from fdg.tau_voice import score_results

NATIVE = "inhouse@1"
TAU = "tau-voice@1"
EXTERNAL = "external@1"
CER = "tts.cer@1"
WER = "tts.wer@1"
RECEIPT = "service.task_success@1"
RECOVERY = "service.interruption_recovery@1"
INTENT = "service.reviewed_interruption_intent_accuracy@1"
IMPORTED = "external.task_success@1"


def calculate_for(adapter, metric_ids, payload, thresholds=None):
    thresholds = thresholds or {}
    defs = resolve_plan(adapter, metric_ids, thresholds)
    return calculate(adapter, defs, thresholds, payload)


def case(case_id, evidence, *, scenario="tts", annotations=()):
    return {
        "case_id": case_id,
        "sample": {
            "id": "private-sample-identifier",
            "locale": "en",
            "duration_ms": None,
            "scenario": scenario,
            "evidence": evidence,
        },
        "annotations": list(annotations),
    }


def version(
    ident, output, *, dataset="benchmark", revision="v1", namespace=None, profile=None
):
    return {
        "id": ident,
        "name": ident,
        "dataset": {"name": dataset, "version": revision, "case_namespace": namespace},
        "model": {"name": "model", "version": ident},
        "method_profile": profile,
        **output,
    }


def test_native_records_existing_ratio_measurements_and_unscored_separately():
    rows = [
        case("one", {"reference_text": "cats", "transcript": "cars"}),
        case("two", {"reference_text": "ab", "transcript": "xb"}),
        case("missing", {}),
        case("undefined", {"reference_text": "", "transcript": ""}),
    ]
    report = calculate_for(
        NATIVE,
        [CER],
        {"rows": rows},
        {CER: {"op": "lte", "value": 30}},
    )
    assert report["cases"] == {
        "one": {CER: {"numerator": 1, "denominator": 4}},
        "two": {CER: {"numerator": 1, "denominator": 2}},
    }
    metric = report["metrics"][CER]
    assert metric["value"] == pytest.approx(100 * 2 / 6)
    assert metric["gate"] == "failed"
    assert (metric["known"], metric["total"], metric["coverage"]) == (2, 4, 50)
    assert (metric["missing"], metric["undefined"], metric["errors"]) == (1, 1, 0)
    assert "private" not in json.dumps(report)


def test_all_three_layers_use_their_own_observation_units():
    rows = [
        case(
            "change-booking",
            {
                "expected_final_state": "rebooked",
                "observed_final_state": "rebooked",
                "outcome_reference": "hidden-booking-receipt",
                "predicted_interruption_intents": [{"turn": 1, "intent": "correction"}],
            },
            scenario="service",
            annotations=[
                {
                    "reviewer": "hidden-reviewer",
                    "ratings": {"interruption_recovery": 4},
                    "tags": [{"turn": 1, "key": "interruption_intent_clarification"}],
                }
            ],
        )
    ]
    report = calculate_for(NATIVE, [INTENT, RECOVERY, RECEIPT], {"rows": rows})
    values = report["metrics"]
    assert (values[INTENT]["layer"], values[INTENT]["value"]) == ("component", 0)
    assert (values[RECOVERY]["layer"], values[RECOVERY]["value"]) == ("conversation", 4)
    assert (values[RECEIPT]["layer"], values[RECEIPT]["value"]) == ("task", 100)
    assert "hidden-" not in json.dumps(report)


def test_compare_keeps_overall_and_matched_weighted_deltas_separate():
    baseline = calculate_for(
        NATIVE,
        [WER],
        {
            "rows": [
                case(
                    "shared", {"reference_text": "one two", "transcript": "one three"}
                ),
                case(
                    "only-left",
                    {"reference_text": "three four", "transcript": "five six"},
                ),
            ]
        },
    )
    candidate = calculate_for(
        NATIVE,
        [WER],
        {
            "rows": [
                case("shared", {"reference_text": "one two", "transcript": "one two"}),
                case("only-right", {"reference_text": "a b c", "transcript": "d e f"}),
            ]
        },
    )
    left = version(
        "baseline", baseline, dataset="retail-1", namespace="evaluate/bookings"
    )
    right = version(
        "candidate", candidate, dataset="retail-2", namespace="evaluate/bookings"
    )
    diff = compare_runs(left, right)["rows"][0]
    assert (diff["status"], diff["matched"]) == ("paired", 1)
    assert diff["delta"] == (60 - 75)
    assert (diff["paired_left"], diff["paired_right"], diff["paired_delta"]) == (
        50,
        0,
        -50,
    )
    right["dataset"]["case_namespace"] = "other"
    unpaired = compare_runs(left, right)["rows"][0]
    assert (unpaired["status"], unpaired["matched"], unpaired["paired_delta"]) == (
        "same_metric",
        0,
        None,
    )


def test_implicit_matching_requires_same_named_dataset_version():
    output = calculate_for(
        NATIVE, [CER], {"rows": [case("a", {"reference_text": "A", "transcript": "A"})]}
    )
    left = version("left", output)
    assert compare_runs(left, version("same", output))["rows"][0]["matched"] == 1
    assert (
        compare_runs(left, version("new", output, revision="v2"))["rows"][0]["matched"]
        == 0
    )
    assert (
        compare_runs(left, version("separate", output, dataset="other"))["rows"][0][
            "matched"
        ]
        == 0
    )


def test_zero_denominator_has_no_difference_or_gate():
    thresholds = {CER: {"op": "lte", "value": 0}}
    left, right = (
        calculate_for(NATIVE, [CER], {"rows": [case("same", evidence)]}, thresholds)
        for evidence in ({}, {"reference_text": "a", "transcript": "a"})
    )
    assert left["metrics"][CER]["gate"] == "unknown"
    assert right["metrics"][CER]["gate"] == "passed"
    result = compare_runs(version("left", left), version("right", right))["rows"][0]
    assert (result["status"], result["delta"], result["paired_delta"]) == (
        "missing",
        None,
        None,
    )


@pytest.mark.parametrize("op", ["gte", "lte"])
def test_percentage_gate_passes_at_exact_integer_count_boundary(op):
    run = calculate_for(
        EXTERNAL,
        [IMPORTED],
        {
            "metrics": {
                IMPORTED: {
                    "numerator": 29,
                    "denominator": 100,
                    "known": 100,
                    "total": 100,
                }
            }
        },
        {IMPORTED: {"op": op, "value": 29}},
    )
    assert run["metrics"][IMPORTED]["value"] == 29
    assert run["metrics"][IMPORTED]["gate"] == "passed"


def test_imported_macro_gate_tolerates_only_one_adjacent_float():
    key = "tau-voice.task_success@1"
    payload = {
        "report": {
            "benchmark": "tau-voice",
            "version": 1,
            "task": {
                "cells": [{"pass_hat_k": {"1": 0.29}}],
                "pass_hat_k": {"1": 0.29},
                "complete": True,
                "scored_trials": 100,
                "expected_trials": 100,
            },
        }
    }
    threshold = {key: {"op": "gte", "value": 29}}
    accepted = calculate_for(TAU, [key], payload, threshold)["metrics"][key]
    assert accepted["value"] == nextafter(29, -inf)
    assert accepted["gate"] == "passed"
    threshold[key]["value"] = nextafter(29, inf)
    rejected = calculate_for(TAU, [key], payload, threshold)["metrics"][key]
    assert rejected["gate"] == "failed"


def test_external_aggregates_require_same_method_profile_for_deltas():
    def run(name, profile, units):
        output = calculate_for(
            EXTERNAL,
            [IMPORTED],
            {
                "metrics": {
                    IMPORTED: {
                        "numerator": units,
                        "denominator": 10,
                        "known": 10,
                        "total": 12,
                    }
                }
            },
        )
        return version(name, output, profile=profile)

    left = run("outside-a", "judgment-v2", 8)
    same = compare_runs(left, run("outside-b", "judgment-v2", 9))["rows"][0]
    assert same["status"] == "same_metric"
    assert same["delta"] == 10
    different = compare_runs(left, run("outside-c", "judgment-v3", 9))["rows"][0]
    assert (different["status"], different["delta"]) == ("incompatible", None)


@pytest.mark.parametrize(
    "patch",
    [
        {"numerator": 11},
        {"numerator": True},
        {"numerator": float("nan")},
        {"denominator": 20},
        {"known": 15},
        {"total": 2},
        {"task": "not accepted"},
    ],
)
def test_external_rejects_invalid_or_unexpected_measurements(patch):
    record = {"numerator": 8, "denominator": 10, "known": 10, "total": 12}
    with pytest.raises(ValueError):
        calculate_for(EXTERNAL, [IMPORTED], {"metrics": {IMPORTED: record | patch}})


def test_tau_reports_observed_macro_and_coverage_with_unknown_partial_gate():
    def input_cell(domain, rewards, trials):
        return {
            "info": {
                "environment_info": {"domain_name": domain},
                "language": "en",
                "num_trials": trials,
            },
            "tasks": [{"id": "a"}],
            "simulation_index": [
                {"task_id": "a", "trial": i, "reward": reward}
                for i, reward in enumerate(rewards)
            ],
        }

    task = score_results(
        [input_cell("retail", [0], 1), input_cell("airline", [1, 1], 3)]
    )
    key = "tau-voice.task_success@1"
    run = calculate_for(
        TAU,
        [key],
        {"report": {"benchmark": "tau-voice", "version": 1, "task": task}},
        {key: {"op": "gte", "value": 50}},
    )
    metric = run["metrics"][key]
    # Mean of per-language/domain values, independently of trial volume.
    assert (metric["value"], metric["aggregation"], metric["denominator"]) == (
        50,
        "macro",
        2,
    )
    assert (metric["known"], metric["total"], metric["gate"]) == (3, 4, "unknown")
    assert metric["partial"]
    assert run["cases"] == {}


@pytest.mark.parametrize(("op", "responses"), [("gte", 29), ("lte", 55)])
def test_tau_response_gate_uses_whole_event_counts_at_boundary(op, responses):
    key = "tau-voice.response_rate@1"
    report = {
        "benchmark": "tau-voice",
        "version": 1,
        "interaction": {
            "response_rate": responses / 100,
            "counts": {"response_total": 100, "n_simulations": 100},
        },
    }
    threshold = {key: {"op": op, "value": responses}}
    result = calculate_for(TAU, [key], {"report": report}, threshold)
    metric = result["metrics"][key]
    assert metric["numerator"] == metric["value"] == responses
    assert metric["gate"] == "passed"


def test_tau_latency_gate_uses_whole_ticks_at_boundary():
    key = "tau-voice.response_latency_mean@1"
    ticks = [
        {
            "user_chunk": {"contains_speech": state == "U"},
            "agent_chunk": {"contains_speech": state == "A"},
        }
        for state in "U...A"
    ]
    report = {
        "benchmark": "tau-voice",
        "version": 1,
        "interaction": score_interactions([{"ticks": ticks}], tick_seconds=0.2),
        "tick_duration_seconds": 0.2,
    }
    threshold = {key: {"op": "lte", "value": 600}}
    result = calculate_for(TAU, [key], {"report": report}, threshold)
    metric = result["metrics"][key]
    assert metric["numerator"] == metric["value"] == 600
    assert metric["gate"] == "passed"


def test_tau_interaction_uses_actual_event_count_and_latency_units():
    response = "tau-voice.response_rate@1"
    latency = "tau-voice.response_latency_mean@1"
    absent = "tau-voice.yield_rate@1"
    report = {
        "benchmark": "tau-voice",
        "version": 1,
        "interaction": {
            "response_rate": 0.75,
            "response_latency_mean": 0.2,
            "yield_rate": None,
            "counts": {"response_total": 4, "yield_total": 0, "n_simulations": 1},
        },
    }
    result = calculate_for(TAU, [response, latency, absent], {"report": report})
    items = result["metrics"]
    assert (items[response]["value"], items[response]["denominator"]) == (75, 4)
    assert (items[latency]["value"], items[latency]["denominator"]) == (200, 3)
    assert (items[latency]["known"], items[latency]["total"]) == (3, 4)
    assert items[absent]["value"] is None


def test_trusted_adapter_can_share_definition_and_use_projected_measurements(
    monkeypatch,
):
    custom = "fixture@1"
    monkeypatch.setitem(_adapters, custom, _adapters[NATIVE])
    monkeypatch.delitem(_adapters, custom)
    metric = Metric(**resolve_plan(NATIVE, [CER], {})[0])
    adapter = Adapter(
        custom,
        "Compatible fixture",
        "Trusted native CER-compatible adapter.",
        "external",
        "json",
        lambda: [metric],
        lambda _payload, metrics: (
            {metrics[0].id: {"numerator": 2, "denominator": 4, "known": 1, "total": 1}},
            {
                "one": {
                    metrics[0].id: {
                        "numerator": 2,
                        "denominator": 4,
                        "private": "excluded",
                    }
                }
            },
        ),
    )
    register_adapter(adapter)
    assert any(a["id"] == custom for a in catalog())
    with pytest.raises(ValueError):
        register_adapter(adapter)
    original = calculate_for(
        NATIVE,
        [CER],
        {"rows": [case("one", {"reference_text": "cats", "transcript": "cars"})]},
    )
    external = calculate_for(custom, [CER], {"external": "raw"})
    diff = compare_runs(version("original", original), version("external", external))[
        "rows"
    ][0]
    assert diff["status"] == "paired" and diff["paired_delta"] == 25
    assert "private" not in json.dumps(external)

    definitions = resolve_plan(custom, [CER], {})
    _adapters[custom] = replace(adapter, metrics=lambda: [replace(metric, factor=1)])
    with pytest.raises(ValueError, match="不一致"):
        calculate(custom, definitions, {}, {})


@pytest.mark.parametrize("numerator,denominator", [(10**17, 0.001), (10**16, 1)])
def test_rejects_unreadable_paired_ratio_when_adapter_calculates(
    monkeypatch,
    numerator,
    denominator,
):
    custom = "bad-case-fixture@1"
    monkeypatch.setitem(_adapters, custom, _adapters[NATIVE])
    monkeypatch.delitem(_adapters, custom)
    metric = Metric(**resolve_plan(NATIVE, [CER], {})[0])
    adapter = Adapter(
        custom,
        "Out-of-range fixture",
        "Aggregate fits even when the case value does not.",
        "external",
        "json",
        lambda: [metric],
        lambda _payload, _metrics: (
            {CER: {"numerator": 2, "denominator": 4, "known": 1, "total": 1}},
            {"one": {CER: {"numerator": numerator, "denominator": denominator}}},
        ),
    )
    register_adapter(adapter)
    with pytest.raises(ValueError, match="超出"):
        calculate_for(custom, [CER], {})


def test_legacy_operator_names_and_more_than_one_hundred_available_metrics(monkeypatch):
    for i in range(42):
        op = assessment_ops.Operator(
            f"tts.Legacy Fixture {i}@1",
            "tts",
            "已注册算子",
            "比较测试",
            "%",
            lambda *_: assessment_ops.Measurement(1),
            layer="component",
        )
        monkeypatch.setitem(assessment_ops.OPERATORS, op.id, op)
    result = resolve_plan(NATIVE, [op.id], {})
    assert result[0]["id"] == op.id and result[0]["layer"] == "component"
    assert len(catalog()[0]["metrics"]) > 100


def test_exact_native_and_external_task_receipts_can_compare_per_case():
    internal = calculate_for(
        NATIVE,
        [RECEIPT],
        {
            "rows": [
                case(
                    "shared",
                    {
                        "expected_final_state": "changed",
                        "observed_final_state": "changed",
                        "outcome_reference": "hidden-local",
                    },
                    scenario="service",
                ),
                case("incomplete", {}, scenario="service"),
            ]
        },
    )
    external = calculate_for(
        "task-receipt@1",
        [RECEIPT],
        {
            "scenario": "service",
            "cases": [
                {
                    "case_id": "shared",
                    "expected_final_state": "changed",
                    "observed_final_state": "pending",
                    "outcome_reference": "hidden-remote",
                },
                {"case_id": "incomplete", "expected_final_state": "changed"},
            ],
        },
    )
    assert (
        external["metrics"][RECEIPT]["known"],
        external["metrics"][RECEIPT]["total"],
    ) == (1, 2)
    assert (
        external["metrics"][RECEIPT]["method"] == internal["metrics"][RECEIPT]["method"]
    )
    assert "hidden-" not in json.dumps(external)
    left = version("history", internal, dataset="internal", namespace="task-id-v3")
    right = version("outside", external, dataset="external", namespace="task-id-v3")
    summary = compare_runs(left, right)["rows"][0]
    assert (summary["status"], summary["matched"], summary["paired_delta"]) == (
        "paired",
        1,
        -100,
    )
    cases = compare_case_rows(left, right, RECEIPT)
    assert cases == [
        {
            "case_id": "shared",
            "left_value": 100,
            "right_value": 0,
            "left_denominator": 1,
            "right_denominator": 1,
            "delta": -100,
        }
    ]
    assert (
        compare_case_rows(left, right | {"method_profile": "other-method"}, RECEIPT)
        == []
    )
    assert (
        compare_case_rows(
            left, right | {"dataset": {"name": "other", "version": "1"}}, RECEIPT
        )
        == []
    )


@pytest.mark.parametrize(
    "payload",
    [
        {"scenario": "qa", "cases": [{"case_id": "task"}]},
        {"scenario": "service", "cases": [{"case_id": " "}]},
        {
            "scenario": "service",
            "cases": [{"case_id": "task", "transcript": "private"}],
        },
        {
            "scenario": "service",
            "cases": [{"case_id": "task", "observed_final_state": True}],
        },
        {"scenario": "service", "cases": [{"case_id": "task"}, {"case_id": "task"}]},
    ],
)
def test_external_task_receipts_reject_wrong_scenario_and_invalid_evidence(payload):
    with pytest.raises(ValueError):
        calculate_for("task-receipt@1", [RECEIPT], payload)


def test_native_pairing_omits_group_only_operators():
    native = next(adapter for adapter in catalog() if adapter["id"] == NATIVE)
    paired = {metric["id"] for metric in native["metrics"]}
    cohort = {
        key for key, op in assessment_ops.OPERATORS.items() if op.scope == "cohort"
    }
    assert cohort and paired.isdisjoint(cohort)
    assert paired == set(assessment_ops.OPERATORS) - cohort
    with pytest.raises(ValueError):
        resolve_plan(NATIVE, [min(cohort)], {})
    assert RECEIPT in paired and INTENT in paired
