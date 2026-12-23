"""Versioned assessment adapters and comparison of saved results."""

import re
from collections.abc import Callable
from dataclasses import asdict, dataclass
from math import ceil, fsum, inf, nextafter
from typing import Any, Literal, TypeGuard, cast

from . import assessment_ops

Layer = Literal["component", "conversation", "task"]
LAYERS = ("component", "conversation", "task")
MAX_METRICS = 100
MAX_CASES = 2000
_VERSIONED_ID = re.compile(r"[a-z][a-z0-9_.-]{0,99}@[1-9][0-9]{0,8}")
_CASE_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}")


@dataclass(frozen=True)
class Metric:
    id: str
    label: str
    layer: Layer
    unit: str
    method: str
    aggregation: Literal["ratio", "macro"] = "ratio"
    factor: float = 1
    description: str = ""
    scenario: str | None = None


@dataclass(frozen=True)
class Adapter:
    """Only deployment code may register an adapter."""

    id: str
    label: str
    description: str
    kind: Literal["internal", "external"]
    input_kind: Literal["samples", "benchmark", "json"]
    metrics: Callable[[], list[Metric]]
    measure: Callable[[dict, list[Metric]], tuple[dict[str, dict], dict[str, dict]]]


_adapters: dict[str, Adapter] = {}


def _number(value: Any) -> TypeGuard[int | float]:
    return type(value) in (int, float) and -(10**18) < value < 10**18


def _count(value: Any) -> TypeGuard[int]:
    return type(value) is int and 0 <= value <= 10**9


def _versioned(value: str, *, legacy: bool) -> bool:
    if legacy:
        # Old native operators have versioned IDs but no character-set restriction.
        name, _, revision = value.rpartition("@")
        return bool(
            name and revision.isascii() and revision.isdecimal() and revision[0] != "0"
        )
    return _VERSIONED_ID.fullmatch(value) is not None


def _definitions(adapter: Adapter) -> dict[str, Metric]:
    supplied = adapter.metrics()
    metrics = {metric.id: metric for metric in supplied}
    legacy = adapter.id == "inhouse@1"
    if (
        not metrics
        or len(metrics) != len(supplied)
        or any(
            not _versioned(metric.id, legacy=legacy)
            or not _versioned(metric.method, legacy=legacy)
            or metric.layer not in LAYERS
            or metric.aggregation not in ("ratio", "macro")
            or not _number(metric.factor)
            or not metric.unit.strip()
            or not metric.label.strip()
            for metric in metrics.values()
        )
    ):
        raise ValueError("评测适配器的指标定义无效。")
    return metrics


def register_adapter(adapter: Adapter) -> None:
    """Register a trusted adapter before serving. Give definition changes a new version."""
    if (
        not _VERSIONED_ID.fullmatch(adapter.id)
        or adapter.id in _adapters
        or adapter.kind not in ("internal", "external")
        or adapter.input_kind not in ("samples", "benchmark", "json")
        or not adapter.label.strip()
    ):
        raise ValueError("评测适配器必须使用唯一的版本化标识。")
    _definitions(adapter)
    _adapters[adapter.id] = adapter


def catalog() -> list[dict]:
    """Return descriptions only. Callables and data stay server side."""
    return [
        {
            "id": adapter.id,
            "label": adapter.label,
            "description": adapter.description,
            "kind": adapter.kind,
            "input_kind": adapter.input_kind,
            "metrics": [asdict(metric) for metric in _definitions(adapter).values()],
        }
        for adapter in _adapters.values()
    ]


def _adapter(adapter_id: str) -> Adapter:
    if adapter_id not in _adapters:
        raise ValueError("该评测适配器或版本未注册。")
    return _adapters[adapter_id]


def resolve_plan(
    adapter_id: str, metric_ids: list[str], thresholds: dict
) -> list[dict]:
    definitions = _definitions(_adapter(adapter_id))
    if (
        not 1 <= len(metric_ids) <= MAX_METRICS
        or len(set(metric_ids)) != len(metric_ids)
        or any(key not in definitions for key in metric_ids)
    ):
        raise ValueError("请选择当前适配器的有效指标，每项只能选择一次。")
    if any(
        key not in metric_ids
        or not isinstance(rule, dict)
        or set(rule) != {"op", "value"}
        or rule["op"] not in ("gte", "lte")
        or not _number(rule["value"])
        for key, rule in thresholds.items()
    ):
        raise ValueError("阈值须对应已选指标，并使用有效的比较方向和数值。")
    return [asdict(definitions[key]) for key in metric_ids]


def _rate(numerator: float, denominator: float, factor: float) -> float:
    # Match the existing operators and scale integer counts before division.
    value = factor * numerator / denominator
    if not _number(value):
        raise ValueError("指标值超出可比较范围。")
    return value


def _pairs(data: dict[str, dict], factors: dict[str, float]) -> dict[str, dict]:
    if not isinstance(data, dict) or len(data) > MAX_CASES:
        raise ValueError("配对样本数量无效。")
    cases = {}
    for case_id, measurements in data.items():
        if (
            not isinstance(case_id, str)
            or not _CASE_ID.fullmatch(case_id)
            or not isinstance(measurements, dict)
            or measurements.keys() - factors.keys()
        ):
            raise ValueError("配对样本的标识或可配对指标无效。")
        if not measurements:
            continue
        case = {}
        for key, pair in measurements.items():
            numerator = pair.get("numerator") if isinstance(pair, dict) else None
            denominator = pair.get("denominator") if isinstance(pair, dict) else None
            if not _number(numerator) or not _number(denominator) or denominator <= 0:
                raise ValueError("配对样本要求有效分子和大于零的分母。")
            # Reject values that would fail only later when someone compares runs.
            _rate(numerator, denominator, factors[key])
            case[key] = {"numerator": numerator, "denominator": denominator}
        cases[case_id] = case
    return cases


def _project(metric: Metric, reading: dict, threshold: dict | None) -> dict:
    count = reading.get("known", 0)
    total = reading.get("total", 0)
    numerator, denominator = reading.get("numerator", 0), reading.get("denominator", 0)
    if (
        not _count(count)
        or not _count(total)
        or not _number(numerator)
        or not _number(denominator)
        or count > total
        or denominator < 0
        or bool(count) != bool(denominator)
        or (denominator == 0 and numerator != 0)
    ):
        raise ValueError("指标分子、分母与覆盖计数不一致。")
    value = _rate(numerator, denominator, metric.factor) if denominator else None
    partial = reading.get("partial", False)
    undefined = reading.get("undefined", 0)
    errors = reading.get("errors", 0)
    if (
        type(partial) is not bool
        or not _count(undefined)
        or not _count(errors)
        or count + undefined + errors > total
    ):
        raise ValueError("指标状态与覆盖计数不一致。")
    result = {
        **asdict(metric),
        "value": value,
        "numerator": numerator,
        "denominator": denominator,
        "known": count,
        "total": total,
        "coverage": 100 * count / total if total else None,
        "partial": partial,
        "missing": total - count - undefined - errors,
        "undefined": undefined,
        "errors": errors,
        "gate": "none",
    }
    for key in ("p50", "p95"):
        percentile = reading.get(key)
        if percentile is not None:
            if not _number(percentile) or value is None:
                raise ValueError("指标百分位无效。")
            result[key] = percentile
    if threshold:
        decision = "unknown"
        if value is not None and not partial:
            boundary = threshold["value"]
            increasing = threshold["op"] == "gte"
            if metric.aggregation == "macro":
                # Imported means already use floats. Allow one adjacent float
                # at the boundary when converting the reported mean to display units.
                boundary = nextafter(boundary, -inf if increasing else inf)
            passed = value >= boundary if increasing else value <= boundary
            decision = "passed" if passed else "failed"
        result.update(gate=decision, threshold=dict(threshold))
    return result


def calculate(
    adapter_id: str, selected_definitions: list[dict], thresholds: dict, payload: dict
) -> dict:
    """Use the exact saved definitions. Existing runs are independent of the registry."""
    ids = [item["id"] for item in selected_definitions]
    registered = resolve_plan(adapter_id, ids, thresholds)
    if selected_definitions != registered:
        raise ValueError("已保存的指标定义与当前适配器版本不一致。")
    metrics = [Metric(**item) for item in registered]
    raw, cases = _adapter(adapter_id).measure(payload, metrics)
    if (
        not isinstance(raw, dict)
        or raw.keys() - set(ids)
        or any(not isinstance(row, dict) for row in raw.values())
    ):
        raise ValueError("适配器返回了未配置或无效的指标。")
    factors = {
        metric.id: metric.factor for metric in metrics if metric.aggregation == "ratio"
    }
    return {
        "metrics": {
            metric.id: _project(
                metric, raw.get(metric.id, {}), thresholds.get(metric.id)
            )
            for metric in metrics
        },
        "cases": _pairs(cases, factors),
    }


_TASK_OPERATORS = {
    "task_success",
    "interrupted_task_success",
    "task_elapsed_ms",
    "resolution",
    "tool_match",
    "tool_success",
    "objective_coverage",
}


def _inhouse_metrics() -> list[Metric]:
    metrics = []
    for op in assessment_ops.OPERATORS.values():
        # This adapter pairs individual observations. Group-only statistics
        # are computed by the assessment report across the full cohort.
        if op.scope != "sample":
            continue
        name = op.id.partition(".")[2].partition("@")[0]
        layer: Layer = "conversation"
        if op.scenario == "tts" or "interruption_intent_" in name:
            layer = "component"
        elif name in _TASK_OPERATORS:
            layer = "task"
        metrics.append(
            Metric(
                op.id,
                op.label,
                cast(Layer, op.layer) if op.layer else layer,
                op.unit,
                f"fdg.operator.{op.id}",
                factor=op.factor,
                description=op.description,
                scenario=op.scenario,
            )
        )
    return metrics


def _native(payload: dict, metrics: list[Metric]) -> tuple[dict, dict]:
    by_id = {metric.id: metric for metric in metrics}
    totals: dict[str, dict] = {
        key: {
            "numerator": 0,
            "denominator": 0,
            "known": 0,
            "total": 0,
            "errors": 0,
            "undefined": 0,
        }
        for key in by_id
    }
    cases = {}
    percentiles: dict[str, list[float]] = {
        key: [] for key in by_id if assessment_ops.OPERATORS[key].percentiles
    }
    for row in payload["rows"]:
        case_id = row["case_id"]
        if case_id in cases:
            raise ValueError("一个运行中，每个样本配对标识只能出现一次。")
        sample = row["sample"]
        observed = assessment_ops.evaluate(
            sample, row["annotations"], operator_ids=by_id
        )
        measured = {}
        for key, result in observed.items():
            summary = totals[key]
            summary["total"] += 1
            status = result["status"]
            if status == "known":
                numerator, denominator = result["numerator"], result["denominator"]
                summary["known"] += 1
                summary["numerator"] += numerator
                summary["denominator"] += denominator
                measured[key] = {"numerator": numerator, "denominator": denominator}
                if key in percentiles:
                    percentiles[key].append(result["value"])
            elif status in {"error", "undefined"}:
                summary["errors" if status == "error" else "undefined"] += 1
        cases[case_id] = measured
    for key, values in percentiles.items():
        if values:
            values.sort()
            totals[key]["p50"] = values[ceil(len(values) * 0.50) - 1]
            totals[key]["p95"] = values[ceil(len(values) * 0.95) - 1]
    return totals, cases


def _spec(
    prefix: str,
    name: str,
    label: str,
    layer: Layer,
    unit: str,
    description: str,
    *,
    aggregation: Literal["ratio", "macro"] = "ratio",
) -> Metric:
    key = f"{prefix}.{name}@1"
    return Metric(
        key,
        label,
        layer,
        unit,
        key,
        aggregation,
        factor=100 if unit == "%" else 1,
        description=description,
    )


_TAU_TASK = _spec(
    "tau-voice",
    "task_success",
    "τ-Voice 任务成功率",
    "task",
    "%",
    "同一任务对有效试验求平均，再按任务、语种与领域组合逐级等权平均。",
    aggregation="macro",
)
_TAU_STABILITY = [
    _spec(
        "tau-voice",
        f"pass{k}",
        f"τ-Voice pass^{k}",
        "task",
        "%",
        f"每项任务随机选取 {k} 次有效试验且全部成功的概率，按语种与领域组合汇总。",
        aggregation="macro",
    )
    for k in (2, 3)
]
# Each rate has its own eligible event count. Latency uses successful events
# from the matching rate and shows observed coverage of the timing.
_TAU_INTERACTION = (
    ("response_rate", "响应率", "response_total", None),
    ("yield_rate", "让话率", "yield_total", None),
    ("agent_interruption_rate", "坐席抢话次数 / 可响应轮次", "response_total", None),
    ("selectivity_backchannel", "简短应和选择性", "backchannel_total", None),
    ("selectivity_vocal_tic", "口头语选择性", "vocal_tic_total", None),
    ("selectivity_non_directed", "非指向性发言选择性", "non_directed_total", None),
    ("response_latency_mean", "平均响应时延", "response_total", "response_rate"),
    ("yield_latency_mean", "平均让话时延", "yield_total", "yield_rate"),
)
_TAU_METRICS = [
    _TAU_TASK,
    *_TAU_STABILITY,
    *[
        _spec(
            "tau-voice",
            name,
            f"τ-Voice {label}",
            "conversation",
            "ms" if timing else "%",
            "按全双工时间片评测并在通话之间合并事件，口径沿用 τ-Voice 输入批次。",
        )
        for name, label, _, timing in _TAU_INTERACTION
    ],
]


def _tau(payload: dict, metrics: list[Metric]) -> tuple[dict, dict]:
    report = payload.get("report") or {}
    if report.get("benchmark") != "tau-voice" or report.get("version") != 1:
        raise ValueError("请选择当前项目中已保存的 τ-Voice 报告。")
    selected = {metric.id for metric in metrics}
    readings: dict[str, dict] = {}
    if task := report.get("task"):
        count, total = task["scored_trials"], task["expected_trials"]
        for k, metric in enumerate([_TAU_TASK, *_TAU_STABILITY], start=1):
            if metric.id not in selected:
                continue
            value = task["pass_hat_k"].get(str(k))
            if value is None:
                readings[metric.id] = {"total": total}
                continue
            cells = sum(str(k) in cell["pass_hat_k"] for cell in task["cells"])
            readings[metric.id] = {
                "numerator": value * cells,
                "denominator": cells,
                "known": count,
                "total": total,
                "partial": not task["complete"],
            }
    if interaction := report.get("interaction"):
        for name, _, count_key, timing in _TAU_INTERACTION:
            key = f"tau-voice.{name}@1"
            if key not in selected:
                continue
            value = interaction.get(name)
            total = interaction["counts"][count_key]
            if timing:
                count = round(total * (interaction.get(timing) or 0))
                if value is None:
                    numerator = 0
                elif tick_seconds := report.get("tick_duration_seconds"):
                    # A mean of three 200 ms ticks must pass a 600 ms limit.
                    ticks = round(value / tick_seconds * count)
                    numerator = ticks * (tick_seconds * 1000)
                else:
                    numerator = 1000 * value * count
            else:
                count = total
                # Rates describe discrete events. Recover whole counts before
                # scaling to avoid failing exact percentage thresholds.
                numerator = round(value * count) if value is not None else 0
            readings[key] = {
                "numerator": numerator,
                "denominator": count if value is not None else 0,
                "known": count if value is not None else 0,
                "total": total,
                "partial": report.get(
                    "submitted_trajectories", interaction["counts"]["n_simulations"]
                )
                > interaction["counts"]["n_simulations"],
            }
    return readings, {}


_EXTERNAL_METRICS = [
    _spec(
        "external",
        "task_success",
        "外部任务成功率",
        "task",
        "%",
        "使用外部已裁决的二元结果。分子为成功任务数，分母为已裁决任务数。",
    ),
    _spec(
        "external",
        "wer",
        "外部词错率 WER",
        "component",
        "%",
        "分子为所有词元编辑数，分母为参考词元数。对比前应确认外部执行方使用同一分词口径。",
    ),
    _spec(
        "external",
        "response_ms",
        "外部平均响应时延",
        "conversation",
        "ms",
        "用户发言结束到 Agent 开始回复的实测时长之和，除以有有效测量的次数。",
    ),
]


def _external(payload: dict, metrics: list[Metric]) -> tuple[dict, dict]:
    records = payload.get("metrics")
    selected = {metric.id for metric in metrics}
    if (
        set(payload) != {"metrics"}
        or not isinstance(records, dict)
        or not records
        or records.keys() - selected
    ):
        raise ValueError("请导入包含所选指标的外部汇总 JSON。")
    fields = {"numerator", "denominator", "known", "total"}
    for key, entry in records.items():
        if (
            not isinstance(entry, dict)
            or set(entry) != fields
            or not _number(entry["numerator"])
            or not _number(entry["denominator"])
            or entry["numerator"] < 0
        ):
            raise ValueError("外部指标需要有效分子、分母、可评数与计划数。")
        if key == "external.task_success@1" and (
            type(entry["numerator"]) is not int
            or entry["denominator"] != entry["known"]
            or entry["numerator"] > entry["denominator"]
        ):
            raise ValueError("外部任务成功率需要按可评任务数给出二元计数。")
        if key == "external.response_ms@1" and entry["denominator"] != entry["known"]:
            raise ValueError("外部响应时延的分母应等于实测响应数。")
    return records, {}


_RECEIPT_FIELDS = {"expected_final_state", "observed_final_state", "outcome_reference"}
_RECEIPT_METRICS = {
    f"{scenario}.task_success@1" for scenario in assessment_ops.AGENT_SCENARIOS
}


def _receipt_metrics() -> list[Metric]:
    return [metric for metric in _inhouse_metrics() if metric.id in _RECEIPT_METRICS]


def _task_receipts(payload: dict, metrics: list[Metric]) -> tuple[dict, dict]:
    scenario, cases = payload.get("scenario"), payload.get("cases")
    if (
        set(payload) != {"scenario", "cases"}
        or scenario not in assessment_ops.AGENT_SCENARIOS
        or any(metric.scenario != scenario for metric in metrics)
        or not isinstance(cases, list)
        or not 1 <= len(cases) <= 500
    ):
        raise ValueError("外部任务回执须属于所选场景，且包含 1 至 500 条样本。")
    rows = []
    for case in cases:
        if not isinstance(case, dict) or case.keys() - (_RECEIPT_FIELDS | {"case_id"}):
            raise ValueError("外部样本只接受任务键和终态回执字段。")
        case_id = case.get("case_id")
        if not isinstance(case_id, str) or not _CASE_ID.fullmatch(case_id):
            raise ValueError("外部任务键的格式无效。")
        evidence = {key: value for key, value in case.items() if key in _RECEIPT_FIELDS}
        assessment_ops.validate_evidence(scenario, evidence)
        rows.append(
            {
                "case_id": case_id,
                "sample": {"id": case_id, "scenario": scenario, "evidence": evidence},
                "annotations": [],
            }
        )
    return _native({"rows": rows}, metrics)


register_adapter(
    Adapter(
        "inhouse@1",
        "内部样本",
        "使用项目内的语音证据、当前人工标注与已注册算子。",
        "internal",
        "samples",
        _inhouse_metrics,
        _native,
    )
)
register_adapter(
    Adapter(
        "task-receipt@1",
        "外部任务回执",
        "通过同一终态算子核对第三方任务回执，可按共同任务与内部样本对照。",
        "external",
        "json",
        _receipt_metrics,
        _task_receipts,
    )
)
register_adapter(
    Adapter(
        "tau-voice@1",
        "τ-Voice",
        "从本合同的 τ-Voice 报告读取已导入的任务和交互结果。",
        "external",
        "benchmark",
        lambda: _TAU_METRICS,
        _tau,
    )
)
register_adapter(
    Adapter(
        "external@1",
        "第三方汇总",
        "从外部评测汇总文件读取分子、分母和覆盖计数。",
        "external",
        "json",
        lambda: _EXTERNAL_METRICS,
        _external,
    )
)


def _same_cohort(left: dict, right: dict) -> bool:
    a, b = left["dataset"], right["dataset"]
    first, second = a.get("case_namespace"), b.get("case_namespace")
    if first or second:
        return bool(first and first == second)
    return all(a[key] == b[key] for key in ("name", "version"))


def _compatible(left: dict, right: dict, a: dict, b: dict) -> bool:
    return left.get("method_profile") == right.get("method_profile") and all(
        a[name] == b[name]
        for name in ("method", "unit", "layer", "aggregation", "factor")
    )


def _common_cases(left: dict, right: dict, key: str, definition: dict) -> list[str]:
    if definition["aggregation"] != "ratio" or not _same_cohort(left, right):
        return []
    a, b = left["cases"], right["cases"]
    return sorted(case for case in a.keys() & b if key in a[case] and key in b[case])


def _estimate(run: dict, key: str, factor: float, common: list[str]) -> float | None:
    if not common:
        return None
    source = run["cases"]
    return _rate(
        fsum(source[case][key]["numerator"] for case in common),
        fsum(source[case][key]["denominator"] for case in common),
        factor,
    )


def compare_case_rows(left: dict, right: dict, metric_id: str) -> list[dict]:
    """Read eligible matched cases for one metric without exposing source inputs."""
    a, b = left["metrics"].get(metric_id), right["metrics"].get(metric_id)
    if (
        not a
        or not b
        or a["value"] is None
        or b["value"] is None
        or not _compatible(left, right, a, b)
    ):
        return []
    rows = []
    for case_id in _common_cases(left, right, metric_id, a):
        first = left["cases"][case_id][metric_id]
        second = right["cases"][case_id][metric_id]
        left_value = _rate(first["numerator"], first["denominator"], a["factor"])
        right_value = _rate(second["numerator"], second["denominator"], b["factor"])
        rows.append(
            {
                "case_id": case_id,
                "left_value": left_value,
                "right_value": right_value,
                "left_denominator": first["denominator"],
                "right_denominator": second["denominator"],
                "delta": right_value - left_value,
            }
        )
    return rows


def compare_runs(left: dict, right: dict) -> dict:
    """Report aggregate and explicitly paired differences without mixing definitions."""
    left_metrics, right_metrics = left["metrics"], right["metrics"]
    rows = []
    for key in sorted(left_metrics.keys() | right_metrics):
        a, b = left_metrics.get(key), right_metrics.get(key)
        definition = a or b
        metric = {name: definition[name] for name in ("id", "label", "layer", "unit")}
        metric.update(
            left=a,
            right=b,
            status="missing",
            delta=None,
            matched=0,
            paired_delta=None,
            paired_left=None,
            paired_right=None,
        )
        if a and b:
            if not _compatible(left, right, a, b):
                metric["status"] = "incompatible"
            elif a["value"] is not None and b["value"] is not None:
                common = _common_cases(left, right, key, a)
                a_paired = _estimate(left, key, a["factor"], common)
                b_paired = _estimate(right, key, a["factor"], common)
                metric.update(
                    status="paired" if common else "same_metric",
                    delta=b["value"] - a["value"],
                    matched=len(common),
                    paired_left=a_paired,
                    paired_right=b_paired,
                    paired_delta=(
                        b_paired - a_paired
                        if a_paired is not None and b_paired is not None
                        else None
                    ),
                )
        rows.append(metric)
    summary_fields = ("id", "name", "dataset", "model", "method_profile")
    return {
        "left": {key: left[key] for key in summary_fields if key in left},
        "right": {key: right[key] for key in summary_fields if key in right},
        "rows": sorted(rows, key=lambda row: (LAYERS.index(row["layer"]), row["id"])),
    }
