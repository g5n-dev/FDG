"""Versioned offline operators for speech and conversation assessments."""

from collections import Counter, defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
import json
import logging
from math import ceil, isfinite
import re
from typing import Any
from unicodedata import category

from .voice_evidence import valid_reference
from .voice_evaluation import _distance, _text

LOG = logging.getLogger(__name__)


def _rating(label, description):
    return {"label": label, "description": description}


def _field(kind, label, description, *, example=None, restricted=False):
    result = {"kind": kind, "label": label, "description": description}
    if example is not None:
        result["example"] = example
    if restricted:
        result["restricted"] = True
    return result


TURNS = _field(
    "object_list",
    "对话轮次",
    "按原顺序导入。证据轮次从 1 开始，支持 user、assistant、agent、customer、system、tool。",
    example=[
        {"role": "user", "text": "我想改约。"},
        {"role": "assistant", "text": "请问您希望改到哪天？"},
    ],
)
TOOL_EXAMPLE = [{"name": "booking.lookup", "arguments": {"id": "demo-01"}}]
COMMON_TAGS = {
    "unsupported_claim": "缺少依据",
    "context_loss": "上下文遗漏",
    "policy_violation": "违反规范",
    "wrong_tool": "工具调用错误",
}
SCENARIOS: dict[str, dict[str, Any]] = {
    "tts": {
        "version": 1,
        "label": "语音合成（TTS）",
        "ratings": {
            "naturalness": _rating(
                "自然度（听评 MOS）",
                "综合评估语音自然流畅的程度，1 分很不自然，5 分非常自然。",
            ),
            "human_likeness": _rating(
                "拟人度",
                "评估声音是否有真人说话的连贯性、变化和自然停连，1 分机器感明显，5 分很像真人。",
            ),
            "intelligibility": _rating(
                "可懂度", "评估在无需反复重听的情况下听懂内容的程度。"
            ),
            "pronunciation": _rating(
                "发音准确性", "核对读音、数字、专名、重音和多音字。"
            ),
            "prosody": _rating(
                "韵律", "评估节奏、音高变化、停顿和语调是否符合上下文。"
            ),
            "style_fit": _rating(
                "风格契合度", "在有目标风格或应用情境时，评估语速、情绪和表达方式。"
            ),
            "speaker_similarity": _rating(
                "音色相似度", "有目标音色参照时，比较音色与说话人特征。"
            ),
        },
        "evidence": {
            "reference_text": _field(
                "text",
                "合成参考文本",
                "按预期口播形式填写，用于计算 CER；涉及数字和简称时先按数据集要求统一写法。",
            ),
            "transcript": _field(
                "text",
                "音频转写文本",
                "可提供人工或 ASR 转写。空字符串表示已确认没有转写内容。",
            ),
            "transcript_source": _field(
                "text",
                "转写来源",
                "记录人工转写或识别模型及版本，便于核对错字和比较模型。",
            ),
            "target_style": _field(
                "text",
                "目标风格",
                "记录样本的场景、情绪、语速或音色要求，作为听评参考。",
            ),
            "reference_words": _field(
                "text_list",
                "参考词元",
                "中文、日文、泰文等可填写外部分词结果。与转写词元成对提交，用于 WER。",
                example=["我", "想", "改期"],
            ),
            "transcript_words": _field(
                "text_list",
                "转写词元",
                "与参考词元使用同一切分口径。空列表表示已确认没有词元。",
                example=["我", "要", "改期"],
            ),
            "first_audio_ms": _field(
                "number",
                "首段音频延迟（ms）",
                "从提交合成请求到收到首段可播放音频的实测时间。",
            ),
            "synthesis_ms": _field(
                "number", "合成耗时（ms）", "从提交合成请求到完整音频输出的实测时间。"
            ),
        },
        "tags": {
            "mispronunciation": "错读",
            "omission": "漏读",
            "insertion": "增读",
            "pause": "停顿异常",
            "prosody": "韵律异常",
            "artifact": "音频伪影",
        },
    },
    "service": {
        "version": 1,
        "label": "智能客服",
        "ratings": {
            "groundedness": _rating(
                "答案有据性", "核对结论是否能由会话证据、知识依据或工具回执支持。"
            ),
            "context": _rating(
                "多轮上下文保持", "核对是否正确继承和更新前文中的意图、槽位与限制。"
            ),
            "policy": _rating(
                "业务规范遵守", "核对流程、权限、必要确认和承诺是否符合场景要求。"
            ),
            "helpfulness": _rating(
                "服务有效性", "评估澄清、解释及下一步是否具体，能否帮助用户推进任务。"
            ),
        },
        "evidence": {
            "turns": TURNS,
            "receipt_id": _field(
                "text",
                "业务回执编号",
                "来自目标系统的业务结果证据标识。",
                restricted=True,
            ),
            "resolved": _field(
                "boolean",
                "回执确认已解决",
                "回执确认真实业务状态达成时填写是。与回执编号成对计分。",
                restricted=True,
            ),
            "expected_escalation": _field(
                "boolean", "预期转人工", "按金标规则判断是否应转人工。"
            ),
            "escalated": _field("boolean", "实际转人工", "按实际记录填写。"),
            "expected_tool_calls": _field(
                "object_list",
                "预期工具轨迹",
                "按顺序列出参考工具名与参数。空列表表示不应调用工具。",
                example=TOOL_EXAMPLE,
                restricted=True,
            ),
            "tool_calls": _field(
                "object_list",
                "实际工具轨迹",
                "按顺序导入完整工具调用。每项可附 success 布尔执行结果。",
                example=TOOL_EXAMPLE,
                restricted=True,
            ),
        },
        "tags": {
            **COMMON_TAGS,
            "wrong_escalation": "转人工错误",
            "wrong_outcome": "业务结果不符",
        },
    },
    "qa": {
        "version": 1,
        "label": "智能质检",
        "ratings": {
            "evidence_quality": _rating(
                "违规证据质量", "核对引用的对话是否足以支持违规判定。"
            ),
            "severity_accuracy": _rating("严重程度准确性", "按业务规范核对违规等级。"),
            "review_helpfulness": _rating(
                "质检反馈可用性", "评估结论是否清晰、具体并可复核。"
            ),
        },
        "evidence": {
            "turns": TURNS,
            "expected_violations": _field(
                "text_list",
                "金标违规规则 ID",
                "样本级完整标签，空列表表示已确认无违规。",
                example=["identity-check"],
            ),
            "detected_violations": _field(
                "text_list",
                "检出的违规规则 ID",
                "模型对相同样本给出的完整标签。",
                example=["identity-check"],
            ),
            "critical_violations": _field(
                "text_list",
                "金标严重违规规则 ID",
                "金标违规的子集。其漏检单列统计。",
                example=["identity-check"],
            ),
        },
        "tags": {
            "false_positive": "误报",
            "false_negative": "漏报",
            "weak_evidence": "证据不充分",
            "wrong_severity": "严重程度有误",
        },
    },
    "coaching": {
        "version": 1,
        "label": "智能陪练",
        "ratings": {
            "scenario_fidelity": _rating(
                "场景与角色一致性", "评估角色、业务限制和难度是否符合陪练脚本。"
            ),
            "feedback_specificity": _rating(
                "反馈具体性", "评估反馈能否指出具体对话、行为和原因。"
            ),
            "feedback_actionability": _rating(
                "改进建议可执行性", "评估是否给出可实践的下一步、话术或示范。"
            ),
            "scoring_quality": _rating(
                "评分依据", "评估给出的分数是否与量表和对话证据一致。"
            ),
        },
        "evidence": {
            "turns": TURNS,
            "scenario_brief": _field(
                "text", "陪练情境与要求", "记录角色任务、约束和场景难度。"
            ),
            "feedback": _field(
                "text", "陪练反馈文本", "导入待评的反馈。人工可核对原始对话和量表要求。"
            ),
            "expected_objectives": _field(
                "text_list",
                "量表必评目标 ID",
                "填写当前场景应覆盖的目标。",
                example=["confirm-intent", "clarify-options"],
            ),
            "covered_objectives": _field(
                "text_list",
                "报告已覆盖目标 ID",
                "填写报告实际覆盖的量表目标。",
                example=["confirm-intent"],
            ),
        },
        "tags": {
            "out_of_role": "角色偏离",
            "missed_objective": "漏评目标",
            "generic_feedback": "反馈空泛",
            "wrong_score": "评分依据不足",
        },
    },
}

MAX_MS = 7_200_000
MAX_LIST_ITEMS = 250
MAX_TEXT = 32_000
TURN_ROLES = frozenset({"user", "assistant", "agent", "customer", "system", "tool"})
EXPLICIT_WORD_LOCALES = {"zh", "yue", "ja", "th", "lo", "km", "my"}
EXPLICIT_WORD_SCRIPT = re.compile(
    r"[\u0e00-\u0eff\u1000-\u109f\u1780-\u17ff\u3040-\u30ff\u3400-\u9fff\U00020000-\U000323af]"
)


def _valid_json(value, depth=0):
    if depth > 6:
        return False
    if isinstance(value, dict):
        return len(value) <= 50 and all(
            isinstance(key, str)
            and 0 < len(key) <= 120
            and _valid_json(item, depth + 1)
            for key, item in value.items()
        )
    if isinstance(value, list):
        return len(value) <= 50 and all(_valid_json(item, depth + 1) for item in value)
    if isinstance(value, str):
        return len(value) <= 4000
    if type(value) is int:
        return abs(value) < 10**16
    if type(value) is float:
        return isfinite(value) and abs(value) < 10**16
    return value is None or type(value) is bool


def _valid_object_list(key, value):
    if not isinstance(value, list) or len(value) > MAX_LIST_ITEMS:
        return False
    for item in value:
        if not isinstance(item, dict):
            return False
        if key == "turns":
            if (
                set(item) != {"role", "text"}
                or not isinstance(item["role"], str)
                or item["role"] not in TURN_ROLES
                or not isinstance(item["text"], str)
                or len(item["text"]) > 4000
                or not item["text"].strip()
            ):
                return False
        elif (
            set(item) not in ({"name", "arguments"}, {"name", "arguments", "success"})
            or not isinstance(item["name"], str)
            or not 0 < len(item["name"].strip()) <= 160
            or not isinstance(item["arguments"], dict)
            or not _valid_json(item["arguments"])
            or (
                "success" in item
                and (key != "tool_calls" or type(item["success"]) is not bool)
            )
        ):
            return False
    return True


def validate_evidence(scenario, evidence):
    """Validate declarative sample evidence before persisting it."""
    fields = SCENARIOS[scenario]["evidence"]
    if not isinstance(evidence, dict):
        raise ValueError("样本证据必须是 JSON 对象。")
    if set(evidence) - fields.keys():
        raise ValueError("样本证据包含当前场景未声明的字段。")
    for key, value in evidence.items():
        kind = fields[key]["kind"]
        if kind == "text":
            valid = isinstance(value, str) and len(value) <= MAX_TEXT
            if key == "receipt_id":
                valid = valid and len(value) <= 250 and valid_reference(value)
        elif kind == "number":
            minimum = fields[key].get("minimum", 0)
            maximum = fields[key].get("maximum", MAX_MS)
            valid = type(value) in (int, float) and minimum <= value <= maximum
        elif kind == "boolean":
            valid = type(value) is bool
        elif kind == "text_list":
            valid = (
                isinstance(value, list)
                and len(value) <= MAX_LIST_ITEMS
                and all(
                    isinstance(item, str) and 0 < len(item.strip()) <= 160
                    for item in value
                )
            )
        else:
            valid = _valid_object_list(key, value)
        if not valid:
            raise ValueError(f"{fields[key]['label']}的类型或范围有误。")
    try:
        encoded = json.dumps(evidence, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("样本证据包含无法编码的字符。") from exc
    if len(encoded) > 512_000:
        raise ValueError("样本证据过大。")
    if "first_audio_ms" in evidence and evidence["first_audio_ms"] > evidence.get(
        "synthesis_ms", MAX_MS
    ):
        raise ValueError("首段音频延迟不能超过合成耗时。")
    if "critical_violations" in evidence and not set(
        evidence["critical_violations"]
    ) <= set(evidence.get("expected_violations", ())):
        raise ValueError("严重违规规则 ID 必须属于金标违规。")


@dataclass(frozen=True)
class Measurement:
    """Additive sufficient statistics for a metric.

    Return a zero denominator when evidence is present but the ratio is
    undefined. Missing evidence is expressed by returning None instead.
    """

    numerator: float
    denominator: float = 1
    ratings: tuple[int, ...] = ()


@dataclass(frozen=True)
class Operator:
    id: str
    scenario: str
    label: str
    description: str
    unit: str
    measure: Callable[[dict, list[dict]], Measurement | None]
    source: str = "automatic"
    factor: float = 1
    percentiles: bool = False
    restricted: bool = False


OPERATORS: dict[str, Operator] = {}


def register(
    operator: Operator,
    *,
    evidence_fields: Mapping[str, dict] | None = None,
):
    """Register a versioned operator from trusted Python code before serving."""
    name, separator, version = operator.id.rpartition("@")
    if (
        not name
        or separator != "@"
        or not version.isascii()
        or not version.isdecimal()
        or version.startswith("0")
    ):
        raise ValueError("Operator IDs must end with a positive version such as @1.")
    if operator.id in OPERATORS or operator.scenario not in SCENARIOS:
        raise ValueError(f"Duplicate operator ID or unknown scenario: {operator.id}")
    if operator.source not in {"automatic", "human"} or not isfinite(operator.factor):
        raise ValueError("Invalid source or factor.")
    catalog = SCENARIOS[operator.scenario]["evidence"]
    additional_fields = {}
    for key, spec in (evidence_fields or {}).items():
        if (
            not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", key)
            or (key in catalog and catalog[key] != spec)
            or spec.get("kind") not in {"text", "number", "boolean", "text_list"}
            or not all(
                isinstance(spec.get(name), str) and spec[name].strip()
                for name in ("label", "description")
            )
            or (spec.get("restricted") and not operator.restricted)
        ):
            raise ValueError(f"Invalid or conflicting evidence field: {key}")
        if spec["kind"] == "number":
            bounds = (spec.get("minimum", 0), spec.get("maximum", MAX_MS))
            if not (
                all(
                    type(bound) in (int, float) and -(10**16) < bound < 10**16
                    for bound in bounds
                )
                and bounds[0] <= bounds[1]
            ):
                raise ValueError(f"Invalid numeric bounds: {key}")
        additional_fields[key] = dict(spec)
    catalog.update(additional_fields)
    OPERATORS[operator.id] = operator


def _operator(
    scenario,
    name,
    label,
    description,
    unit,
    measure,
    *,
    percentiles=False,
    source="automatic",
    restricted=False,
):
    register(
        Operator(
            f"{scenario}.{name}@1",
            scenario,
            label,
            description,
            unit,
            measure,
            source=source,
            factor=100 if unit == "%" else 1,
            percentiles=percentiles,
            restricted=restricted,
        )
    )


def _reviewer_ratings(key):
    def measure(sample, annotations):
        scores = tuple(
            review["ratings"][key] for review in annotations if key in review["ratings"]
        )
        return Measurement(sum(scores), len(scores), scores) if scores else None

    return measure


def _has(evidence, *keys):
    return all(key in evidence for key in keys)


def _edit_rate(reference, observed):
    if not reference:
        return Measurement(0, 0)
    edits = _distance(reference, observed)
    if edits is None:
        raise ValueError("Edit distance exceeds the exact calculation bound")
    return Measurement(edits, len(reference))


def _cer(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "reference_text", "transcript"):
        return _edit_rate(
            _text([{"text": evidence["reference_text"]}]),
            _text([{"text": evidence["transcript"]}]),
        )


def _words(text):
    # Word boundaries are whitespace after punctuation removal. Explicitly
    # segmented tokens are required for languages with other word boundaries.
    return tuple(
        word
        for word in (
            "".join(ch for ch in token if not category(ch).startswith("P"))
            for token in text.casefold().split()
        )
        if word
    )


def _wer(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "reference_words", "transcript_words"):
        return _edit_rate(
            tuple(word.strip().casefold() for word in evidence["reference_words"]),
            tuple(word.strip().casefold() for word in evidence["transcript_words"]),
        )
    locale = sample.get("locale", "").lower().replace("_", "-").split("-")[0]
    if (
        not {"reference_words", "transcript_words"} & evidence.keys()
        and locale not in EXPLICIT_WORD_LOCALES
        and _has(evidence, "reference_text", "transcript")
        and not EXPLICIT_WORD_SCRIPT.search(
            evidence["reference_text"] + evidence["transcript"]
        )
    ):
        return _edit_rate(
            _words(evidence["reference_text"]), _words(evidence["transcript"])
        )


def _first_audio(sample, _):
    latency = sample["evidence"].get("first_audio_ms")
    return Measurement(latency) if latency is not None else None


def _rtf(sample, _):
    latency = sample["evidence"].get("synthesis_ms")
    duration = sample.get("duration_ms")
    return Measurement(latency, duration) if latency is not None and duration else None


def _resolved(sample, _):
    evidence = sample["evidence"]
    return (
        Measurement(int(evidence["resolved"]))
        if _has(evidence, "receipt_id", "resolved")
        else None
    )


def _escalation(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_escalation", "escalated"):
        return Measurement(
            int(evidence["expected_escalation"] == evidence["escalated"])
        )


def _tool_path(calls):
    return [
        (call["name"], json.dumps(call["arguments"], sort_keys=True)) for call in calls
    ]


def _tool_match(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_tool_calls", "tool_calls"):
        return Measurement(
            int(
                _tool_path(evidence["expected_tool_calls"])
                == _tool_path(evidence["tool_calls"])
            )
        )


def _tool_success(sample, _):
    calls = sample["evidence"].get("tool_calls")
    if calls is not None and all("success" in call for call in calls):
        return Measurement(sum(call["success"] for call in calls), len(calls))


def _qa_counts(sample):
    evidence = sample["evidence"]
    if _has(evidence, "expected_violations", "detected_violations"):
        expected, found = (
            set(evidence["expected_violations"]),
            set(evidence["detected_violations"]),
        )
        return len(expected & found), len(expected), len(found)


def _qa_metric(kind):
    def measure(sample, _):
        data = _qa_counts(sample)
        if data is None:
            return None
        matched, expected, found = data
        if kind == "precision":
            return Measurement(matched, found)
        if kind == "recall":
            return Measurement(matched, expected)
        return Measurement(2 * matched, expected + found)

    return measure


def _qa_exact(sample, _):
    data = _qa_counts(sample)
    if data is not None:
        matched, expected, found = data
        return Measurement(int(matched == expected == found))


def _critical_miss(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "critical_violations", "detected_violations"):
        critical = set(evidence["critical_violations"])
        return Measurement(
            len(critical - set(evidence["detected_violations"])), len(critical)
        )


def _objective_coverage(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_objectives", "covered_objectives"):
        expected = set(evidence["expected_objectives"])
        return Measurement(
            len(expected & set(evidence["covered_objectives"])), len(expected)
        )


for _scenario, _spec in SCENARIOS.items():
    for _key, _rubric in _spec["ratings"].items():
        _operator(
            _scenario,
            _key,
            _rubric["label"],
            _rubric["description"],
            "分",
            _reviewer_ratings(_key),
            source="human",
        )

_operator(
    "tts",
    "cer",
    "字错率 CER",
    "总字符编辑数 ÷ 总参考字符数。忽略标点、大小写和空白。",
    "%",
    _cer,
)
_operator(
    "tts",
    "wer",
    "词错率 WER",
    "总词元编辑数 ÷ 总参考词元数。无显式词元时按空白分词，忽略大小写和标点。",
    "%",
    _wer,
)
_operator(
    "tts",
    "first_audio",
    "首段音频延迟",
    "从合成请求到首段可播放音频的实测耗时。",
    "ms",
    _first_audio,
    percentiles=True,
)
_operator(
    "tts",
    "rtf",
    "实时率 RTF",
    "总合成耗时 ÷ 总音频时长。",
    "倍",
    _rtf,
    percentiles=True,
)
_operator(
    "service",
    "resolution",
    "回执确认解决率",
    "回执确认已解决的样本数 ÷ 有回执且有明确结论的样本数。",
    "%",
    _resolved,
    restricted=True,
)
_operator(
    "service",
    "escalation",
    "转人工决策准确率",
    "转人工与金标一致的样本数 ÷ 同时记录两者的样本数。",
    "%",
    _escalation,
)
_operator(
    "service",
    "tool_match",
    "工具轨迹匹配率",
    "按顺序核对工具名、参数和调用次数，参数对象键的顺序不影响匹配。",
    "%",
    _tool_match,
    restricted=True,
)
_operator(
    "service",
    "tool_success",
    "工具执行成功率",
    "成功调用数 ÷ 有完整执行结果的样本中的调用数。",
    "%",
    _tool_success,
    restricted=True,
)
_operator(
    "qa",
    "precision",
    "微平均精确率",
    "检出且命中金标的规则数 ÷ 全部检出规则数。",
    "%",
    _qa_metric("precision"),
)
_operator(
    "qa",
    "recall",
    "微平均召回率",
    "检出且命中金标的规则数 ÷ 全部金标违规规则数。",
    "%",
    _qa_metric("recall"),
)
_operator(
    "qa",
    "f1",
    "微平均 F1",
    "两倍命中规则数 ÷ 金标和检出规则数之和。",
    "%",
    _qa_metric("f1"),
)
_operator(
    "qa",
    "exact",
    "规则集合完全匹配率",
    "检出规则集合与金标完全相同的样本占比，两者均为空时视为完全匹配。",
    "%",
    _qa_exact,
)
_operator(
    "qa",
    "critical_miss",
    "严重违规漏检率",
    "未检出的金标严重违规数 ÷ 金标严重违规数。",
    "%",
    _critical_miss,
)
_operator(
    "coaching",
    "objective_coverage",
    "量表目标覆盖率",
    "已覆盖的必评目标数 ÷ 全部必评目标数。",
    "%",
    _objective_coverage,
)


def _metadata(op):
    return {
        "label": op.label,
        "description": op.description,
        "unit": op.unit,
        "source": op.source,
        "restricted": op.restricted,
    }


def operator_catalog(*, include_restricted: bool = True) -> dict:
    return {
        key: {"scenario": op.scenario, **_metadata(op)}
        for key, op in OPERATORS.items()
        if include_restricted or not op.restricted
    }


def _value(op, numerator, denominator):
    return op.factor * numerator / denominator if denominator else None


def evaluate(
    sample: dict, annotations: list[dict], *, include_restricted: bool = True
) -> dict:
    """Compute one result per registered operator for this sample's scenario."""
    results = {}
    for key, op in OPERATORS.items():
        if op.scenario != sample["scenario"] or (
            op.restricted and not include_restricted
        ):
            continue
        status = "missing"
        reason: str | None = "缺少计算证据或评分。"
        measurement = None
        value = None
        try:
            observed = op.measure(sample, annotations)
            if observed is not None:
                if not (
                    isfinite(observed.numerator)
                    and isfinite(observed.denominator)
                    and observed.denominator >= 0
                    and all(
                        type(score) is int and 1 <= score <= 5
                        for score in observed.ratings
                    )
                ):
                    raise ValueError("Invalid measurement")
                value = _value(op, observed.numerator, observed.denominator)
                if value is not None and not isfinite(value):
                    raise ValueError("Nonfinite measurement")
                measurement = observed
                status, reason = (
                    ("known", None)
                    if observed.denominator
                    else ("undefined", "分母为零。")
                )
        except Exception:
            LOG.warning("Assessment operator %s failed on sample %s", key, sample["id"])
            value = None
            status, reason = "error", "算子未能完成计算。"
        numerator, denominator = (
            (measurement.numerator, measurement.denominator)
            if measurement
            else (None, None)
        )
        results[key] = {
            **_metadata(op),
            "value": value,
            "numerator": numerator,
            "denominator": denominator,
            "status": status,
            "reason": reason,
            "distribution": dict(sorted(Counter(measurement.ratings).items()))
            if measurement and measurement.ratings
            else None,
        }
    return results


def _metric_summary(op: Operator, observations: list[dict], total: int) -> dict:
    status = Counter(item["status"] for item in observations)
    known = status["known"]
    numerator = sum(
        item["numerator"] for item in observations if item["status"] == "known"
    )
    denominator = sum(
        item["denominator"] for item in observations if item["status"] == "known"
    )
    distribution: Counter[int] = Counter()
    for item in observations:
        distribution.update(item["distribution"] or {})
    values = (
        sorted(item["value"] for item in observations if item["value"] is not None)
        if op.percentiles
        else []
    )
    return {
        **_metadata(op),
        "value": _value(op, numerator, denominator),
        "numerator": numerator,
        "denominator": denominator,
        "known": known,
        "undefined": status["undefined"],
        "missing": total - known - status["error"] - status["undefined"],
        "errors": status["error"],
        "total": total,
        "coverage": 100 * known / total if total else None,
        "distribution": dict(sorted(distribution.items())) or None,
        "p50": values[ceil(len(values) * 0.50) - 1] if values else None,
        "p95": values[ceil(len(values) * 0.95) - 1] if values else None,
    }


def _summarize(rows, scenario, include_restricted):
    metrics, tags, reviewers = defaultdict(list), Counter(), set()
    for row in rows:
        for key, result in row["metrics"].items():
            metrics[key].append(result)
        tags.update(
            {tag["key"] for review in row["annotations"] for tag in review["tags"]}
        )
        reviewers.update(review["reviewer"] for review in row["annotations"])
    return {
        "total": len(rows),
        "annotated": sum(bool(row["annotations"]) for row in rows),
        "reviewers": len(reviewers),
        "metrics": {
            key: _metric_summary(op, metrics[key], len(rows))
            for key, op in OPERATORS.items()
            if op.scenario == scenario and (include_restricted or not op.restricted)
        },
        "tags": {key: tags[key] for key in SCENARIOS[scenario]["tags"]},
    }


def summarize(
    rows: list[dict], scenario: str | None = None, *, include_restricted: bool = True
) -> dict:
    """Aggregate one scenario, with exact model–version–locale slices."""
    if scenario is None:
        if not rows:
            raise ValueError("Specify the scenario for an empty report.")
        scenario = rows[0]["sample"]["scenario"]
    groups: dict[tuple[str, str, str], list[dict]] = defaultdict(list)
    for row in rows:
        sample = row["sample"]
        if sample["scenario"] != scenario:
            raise ValueError("A report must contain samples from only one scenario.")
        groups[sample["model"], sample["version"], sample["locale"]].append(row)
    return {
        **_summarize(rows, scenario, include_restricted),
        "groups": [
            {
                "model": model,
                "version": version,
                "locale": locale,
                **_summarize(group, scenario, include_restricted),
            }
            for (model, version, locale), group in sorted(groups.items())
        ],
    }
