"""Synthetic, domain-independent paired evaluations. No API, tenant or database."""

import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from fdg.debug_adapter import DebugBatch, compare_rounds, evaluate

FIELDS = {
    "case_id": "单号",
    "expected": "真值",
    "baseline": "旧输出",
    "candidate": "新输出",
}


def record(key="W-1", expected="乙", baseline="甲", candidate="乙"):
    return dict(zip(FIELDS.values(), (key, expected, baseline, candidate)))


def batch(**overrides):
    return DebugBatch.model_validate(
        {
            "target": "routing-system",
            "binding": "a" * 64,
            "baseline_version": "v1",
            "candidate_version": "v2",
            "mapping": FIELDS,
            "records": [record()],
            **overrides,
        }
    )


def test_counts_and_diagnostics_stay_paired_and_do_not_echo_unmapped_data():
    rows = [
        {**record(), "私有说明": "不回传的内容"},
        record("W-2", 0, 0, False),
        record("W-3", False, False, False),
        record(4, "42", 42, "42 "),
        record("W-5", None, "原版", "候选"),
        record("W-6", 0, "", 0),
        record("W-7", "甲", "甲", "  "),
        {"单号": "W-8", "旧输出": "甲", "新输出": "乙"},
    ]
    data = batch(records=rows)
    result = evaluate(data)
    assert result == evaluate(data)
    assert data.records == rows
    assert result["outcome"] == "incomplete"
    assert result["summary"] == {
        "total": 8,
        "paired": 4,
        "fixed": 1,
        "regressed": 1,
        "passed": 1,
        "failed": 1,
        "missing": 4,
        "baseline_correct": 2,
        "candidate_correct": 2,
    }
    assert result["rows"][0] == {
        "case_id": "W-1",
        "expected": "乙",
        "baseline": "甲",
        "candidate": "乙",
        "verdict": "fixed",
    }
    assert [r["verdict"] for r in result["rows"]] == [
        "fixed",
        "regressed",
        "passed",
        "failed",
        "missing",
        "missing",
        "missing",
        "missing",
    ]
    assert result["rows"][3]["case_id"] == "4"
    assert result["rows"][-1]["expected"] is None
    assert "私有说明" not in str(result) and "不回传的内容" not in str(result)


@pytest.mark.parametrize(
    "records,outcome",
    [
        ([record("1"), record("2"), record("3", True, True, False)], "regression"),
        ([record("1", 0, False, 0), record("2", True, 1, True)], "improved"),
        ([record("1", "A", "B", "C"), record("2", 0, 0, 0)], "unchanged"),
        ([record("1", None, None, None)], "incomplete"),
    ],
)
def test_more_fixes_cannot_hide_a_regression_or_absent_evidence(records, outcome):
    result = evaluate(batch(records=records))
    assert result["outcome"] == outcome
    if outcome == "incomplete":
        assert result["summary"]["paired"] == 0


def test_custom_mapping_version_and_case_identity():
    mapping = dict(zip(FIELDS, ("id", "truth", "old", "new")))
    data = batch(
        mapping=mapping,
        records=[{"id": " 0001 ", "truth": 1.5, "old": "1.5", "new": 1.5}],
        baseline_version=" A ",
        lesson_id="method_1",
    )
    assert data.baseline_version == "A"
    assert data.lesson_id == "method_1"
    row = evaluate(data)["rows"][0]
    assert row["case_id"] == "0001"
    assert row["verdict"] == "fixed"


@pytest.mark.parametrize(
    "overrides",
    [
        {"target": ""},
        {"target": "x" * 129},
        {"binding": "a" * 63},
        {"binding": "G" * 64},
        {"candidate_version": " "},
        {"baseline_version": "v" * 81},
        {"lesson_id": "x" * 129},
        {"mapping": {**FIELDS, "extra": "字段"}},
        {"mapping": {**FIELDS, "expected": " "}},
        {"mapping": {**FIELDS, "baseline": "A" * 101}},
        {"mapping": {k: v for k, v in FIELDS.items() if k != "expected"}},
        {"records": []},
        {"records": [record(n) for n in range(501)]},
        {"records": [record(candidate={"result": "甲"})]},
        {"records": [record(expected=["甲"])]},
        {"records": [record(baseline=float("inf"))]},
        {"records": [record(candidate=float("nan"))]},
        {"records": [record(candidate="a" * 2001)]},
        {"records": [record(candidate=2**53)]},
        {"records": [record(candidate=-float(2**53))]},
        {"records": [{**record(), "x" + chr(0): "bad"}]},
        {"records": [{**record(), " 单号": 3}]},
        {"records": [record(candidate="a" + chr(0))]},
        {"summary": {"fixed": 1}},
    ],
)
def test_invalid_envelope_or_unrepresentable_record(overrides):
    with pytest.raises(ValidationError):
        batch(**overrides)


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"candidate_version": " v1 "}, "版本"),
        ({"mapping": {**FIELDS, "baseline": "真值"}}, "重复"),
        ({"mapping": {**FIELDS, "candidate": "新版本"}}, "找不到"),
        ({"records": [record(1), record(" 1 ")]}, "重复"),
        ({"records": [record(" ")]}, "编号"),
        ({"records": [record(True)]}, "编号"),
        ({"records": [record(None)]}, "编号"),
        ({"records": [record(1.5)]}, "编号"),
        ({"records": [record("x" * 201)]}, "编号"),
        ({"records": [record(), {"新输出": 1}]}, "编号"),
        ({"records": [{**record(), **{str(i): 0 for i in range(97)}}]}, "100"),
        (
            {
                "records": [
                    record(n, "甲" * 2000, "乙" * 2000, "丙" * 2000) for n in range(200)
                ]
            },
            "3 MiB",
        ),
    ],
)
def test_ambiguous_inputs_are_rejected_before_scoring(overrides, reason):
    with pytest.raises(HTTPException) as caught:
        evaluate(batch(**overrides))
    assert caught.value.status_code == 422
    assert reason in caught.value.detail


def test_valid_batch_boundaries():
    result = evaluate(batch(records=[record(n) for n in range(500)]))
    assert result["summary"]["fixed"] == 500
    assert result["rows"][0]["case_id"] == "0"


def test_round_comparison_partitions_the_batch_and_reverses_by_id():
    # Correct, incorrect and missing. A numeric 1 must not match boolean True.
    values = [True, 1, None]
    pairs = [(left, right) for left in values for right in values]

    def evaluate_side(side):
        return evaluate(
            batch(
                records=[
                    record(i, True, False, pair[side]) for i, pair in enumerate(pairs)
                ]
            )
        )["rows"]

    before, after = evaluate_side(0), evaluate_side(1)
    summary, rows = compare_rounds(before[::-1], after)
    assert [r["change"] for r in rows] == [
        "passed",
        "regressed",
        "lost",
        "fixed",
        "failed",
        "lost",
        "gained",
        "gained",
        "neither",
    ]
    assert summary["paired"] == 4
    assert summary["previous_correct"] == summary["candidate_correct"] == 2
    assert sum(summary[k] for k in ("paired", "lost", "gained", "neither")) == len(
        pairs
    )
    assert all("change" not in r and "previous" not in r for r in before + after)
