"""Compare two offline outputs against one reference per case, without domain rules."""

from collections import Counter
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from .cap_alignment import MAX_BYTES, canonical, reject

# Round-trip case identities and numbers through both Python and a browser.
MAX_SAFE_INTEGER = 2**53 - 1
# Pydantic may also validate an integer via the float branch of a strict union.
Number = Annotated[int | float, Field(ge=-MAX_SAFE_INTEGER, le=MAX_SAFE_INTEGER)]
Text = Annotated[str, StringConstraints(max_length=2000, pattern=r"^[^\x00]*$")]
Scalar = Text | Number | bool | None
Column = Annotated[
    str,
    StringConstraints(
        min_length=1, max_length=100, pattern=r"^[^\s\x00](?:[^\x00\r\n]*[^\s\x00])?$"
    ),
]
Version = Annotated[
    str,
    StringConstraints(
        strip_whitespace=True, min_length=1, max_length=80, pattern=r"^[^\x00-\x1f]+$"
    ),
]


class _Envelope(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, allow_inf_nan=False)


class DebugMapping(_Envelope):
    case_id: Column
    expected: Column
    baseline: Column
    candidate: Column


class DebugBatch(_Envelope):
    target: str = Field(min_length=1, max_length=128, pattern=r"^\S+$")
    binding: str = Field(pattern=r"^[0-9a-f]{64}$")
    baseline_version: Version
    candidate_version: Version
    mapping: DebugMapping
    records: list[dict[Column, Scalar]] = Field(min_length=1, max_length=500)
    lesson_id: str = Field(default="", max_length=128, pattern=r"^\S*$")


def _validate_batch(body: DebugBatch) -> None:
    if body.baseline_version == body.candidate_version:
        reject("原版本和候选版本必须不同。")
    selected = list(body.mapping.model_dump().values())
    if len(set(selected)) != len(selected):
        reject("映射字段重复，请为编号、预期值和两份输出分别选择不同的列。")
    columns = {key for record in body.records for key in record}
    if len(columns) > 100:
        reject("整批数据最多支持 100 列。")
    if not columns.issuperset(selected):
        reject("找不到所选字段，请重新核对列名和映射。")
    if len(canonical(body.records).encode("utf-8")) > MAX_BYTES:
        reject("调试数据不得超过 3 MiB，请分批核对。")


def _case_id(value: Scalar, index: int) -> str:
    if type(value) is int:
        return str(value)
    if isinstance(value, str) and 1 <= len(value.strip()) <= 200:
        return value.strip()
    reject(f"第 {index} 行编号须为非空文本（最多 200 字）或安全整数。")


def _matches(output: Scalar, expected: Scalar) -> bool:
    # Python treats 0 == False and 1 == True. Those values are distinct outputs.
    return type(output) is type(expected) and output == expected


def _verdict(expected: Scalar, baseline: Scalar, candidate: Scalar) -> str:
    for value in (expected, baseline, candidate):
        if value is None or (isinstance(value, str) and not value.strip()):
            return "missing"
    if _matches(baseline, expected):
        return "passed" if _matches(candidate, expected) else "regressed"
    return "fixed" if _matches(candidate, expected) else "failed"


def compare_rounds(
    previous: list[dict], current: list[dict]
) -> tuple[dict, list[dict]]:
    """Compare candidates on the intersection of two validated, same-basis runs."""
    by_id = {row["case_id"]: row for row in previous}
    counts: Counter[str] = Counter()
    rows = []
    for row in current:
        before = by_id[row["case_id"]]
        # A missing reference or frozen baseline excludes the case in both rounds.
        if before["verdict"] == "missing":
            change = "neither" if row["verdict"] == "missing" else "gained"
        elif row["verdict"] == "missing":
            change = "lost"
        else:
            change = _verdict(row["expected"], before["candidate"], row["candidate"])
        counts[change] += 1
        rows.append(dict(row, previous=before["candidate"], change=change))

    summary = {
        key: counts[key]
        for key in (
            "fixed",
            "regressed",
            "passed",
            "failed",
            "lost",
            "gained",
            "neither",
        )
    }
    summary.update(
        paired=len(rows) - counts["lost"] - counts["gained"] - counts["neither"],
        previous_correct=counts["passed"] + counts["regressed"],
        candidate_correct=counts["passed"] + counts["fixed"],
    )
    return summary, rows


def evaluate(body: DebugBatch) -> dict:
    """Reject ambiguous mappings, then score only the intersection of available cases."""
    _validate_batch(body)
    mapping = body.mapping
    seen: set[str] = set()
    rows = []
    counts: Counter[str] = Counter()
    for index, record in enumerate(body.records, 1):
        ident = _case_id(record.get(mapping.case_id), index)
        if ident in seen:
            reject(f"第 {index} 行编号重复，每笔业务只能有一对输出。")
        seen.add(ident)
        expected = record.get(mapping.expected)
        baseline = record.get(mapping.baseline)
        candidate = record.get(mapping.candidate)
        verdict = _verdict(expected, baseline, candidate)
        counts[verdict] += 1
        rows.append(
            {
                "case_id": ident,
                "expected": expected,
                "baseline": baseline,
                "candidate": candidate,
                "verdict": verdict,
            }
        )

    summary = {
        "total": len(rows),
        "paired": len(rows) - counts["missing"],
        "fixed": counts["fixed"],
        "regressed": counts["regressed"],
        "passed": counts["passed"],
        "failed": counts["failed"],
        "missing": counts["missing"],
        "baseline_correct": counts["passed"] + counts["regressed"],
        "candidate_correct": counts["passed"] + counts["fixed"],
    }
    if counts["missing"]:
        outcome = "incomplete"
    elif counts["regressed"]:
        outcome = "regression"
    elif counts["fixed"]:
        outcome = "improved"
    else:
        outcome = "unchanged"
    return {"rows": rows, "summary": summary, "outcome": outcome}
