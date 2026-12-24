"""Versioned offline operators for speech and conversation assessments."""

from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from itertools import combinations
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


def _field(
    kind,
    label,
    description,
    *,
    example=None,
    restricted=False,
    minimum=None,
    maximum=None,
):
    result = {"kind": kind, "label": label, "description": description}
    if example is not None:
        result["example"] = example
    if restricted:
        result["restricted"] = True
    if minimum is not None:
        result["minimum"] = minimum
    if maximum is not None:
        result["maximum"] = maximum
    return result


TURNS = _field(
    "object_list",
    "对话轮次",
    "按原顺序导入，证据轮次从 1 开始。语音轮次可成对填写 start_ms 和 end_ms。",
    example=[
        {"role": "user", "text": "我想改约。"},
        {"role": "assistant", "text": "请问您希望改到哪天？"},
    ],
)
INPUT_KEY = _field(
    "text",
    "输入配对键",
    "同一测试输入在不同模型或版本下使用相同键，用于基线与候选的共同可判对照。缺省按样本编号配对。",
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
            "emotion": _rating(
                "情感表现力",
                "评估语气、重音和情绪起伏是否贴合语境，1 分全程平淡，5 分情感自然到位。",
            ),
        },
        "evidence": {
            "input_key": INPUT_KEY,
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
            "reference_pinyin": _field(
                "text_list",
                "参考拼音音节",
                "按口播正字化后的参考文本逐字注音（如 zhong1），多音字按词组消歧。与转写拼音成对提交。",
                example=["bao1", "guo3"],
            ),
            "transcript_pinyin": _field(
                "text_list",
                "转写拼音音节",
                "对实际音频转写逐字注音，与参考拼音使用同一注音口径。",
                example=["bao1", "guo3"],
            ),
            "clipped_samples": _field(
                "number",
                "削波采样点数",
                "导入侧信号处理统计的满幅采样点数，与总采样点数成对提交。",
            ),
            "total_samples": _field(
                "number",
                "总采样点数",
                "音频的采样点总数（按声道合计或单声道口径须一致）。",
            ),
            "silence_ms": _field(
                "number",
                "静音时长（ms）",
                "VAD 判定的静音总时长，阈值与最小静音长度由采集方记录。",
            ),
            "pause_ms": _field(
                "number",
                "词间停顿时长（ms）",
                "默认统计 ≥200 ms 的词间停顿合计，口径变更须在采集说明中注明。",
            ),
            "syllable_count": _field(
                "number", "口播音节数", "按口播正字化后的参考文本统计的音节总数。"
            ),
            "loudness_lufs": _field(
                "number",
                "积分响度（LUFS）",
                "BS.1770 K 加权门控积分响度，由导入侧离线计算。",
                minimum=-70,
                maximum=0,
            ),
            "snr_db": _field(
                "number",
                "信噪比（dB）",
                "导入侧估计的信噪比，估计方法（如 WADA-SNR）由采集方记录。",
                minimum=-20,
                maximum=100,
            ),
            "utmos_v2": _field(
                "number",
                "UTMOSv2 预测分",
                "UTMOSv2 离线预测的自然度分，1–5。须同时记录模型权重版本。",
                minimum=1,
                maximum=5,
            ),
            "utmos_model": _field(
                "text",
                "UTMOS 权重版本",
                "记录预测所用模型与权重版本，跨批次比较前须核对一致。",
            ),
            "dnsmos_sig": _field(
                "number",
                "DNSMOS SIG 分",
                "DNSMOS P.835 语音失真分量预测分，1–5。",
                minimum=1,
                maximum=5,
            ),
            "dnsmos_bak": _field(
                "number",
                "DNSMOS BAK 分",
                "DNSMOS P.835 背景噪声分量预测分，1–5。",
                minimum=1,
                maximum=5,
            ),
            "dnsmos_ovrl": _field(
                "number",
                "DNSMOS OVRL 分",
                "DNSMOS P.835 整体质量分量预测分，1–5。",
                minimum=1,
                maximum=5,
            ),
            "dnsmos_model": _field(
                "text", "DNSMOS 权重版本", "记录 DNSMOS ONNX 模型的权重版本。"
            ),
            "secs_wavlm": _field(
                "number",
                "WavLM 说话人相似度",
                "说话人编码器嵌入余弦相似度，−1 到 1。须与参考音色标识成对提交。",
                minimum=-1,
                maximum=1,
            ),
            "speaker_ref_id": _field(
                "text", "参考音色标识", "目标音色参考样本的编号，不含个人信息。"
            ),
            "secs_model": _field(
                "text", "说话人编码器权重", "记录相似度计算所用编码器与权重版本。"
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
            "emotion_flat": "情感平淡",
            "speed": "语速异常",
            "noise": "底噪或杂音",
            "clipping": "削波失真",
            "timbre_drift": "音色漂移",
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
            "input_key": INPUT_KEY,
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
            "expected_intents": _field(
                "text_list",
                "金标意图序列",
                "按客户诉求出现顺序填写参考意图 ID，空列表表示已确认无明确诉求。",
                example=["query-progress", "reschedule"],
            ),
            "detected_intents": _field(
                "text_list",
                "识别意图序列",
                "按相同顺序导入系统实际识别的意图 ID。",
                example=["query-progress"],
            ),
            "expected_slots": _field(
                "text_list",
                "金标槽位",
                "填写应抽取的槽位，格式为 槽位名=值，例如 日期=周日。",
                example=["日期=周日", "时刻=09:00"],
            ),
            "extracted_slots": _field(
                "text_list",
                "实际抽取槽位",
                "按相同格式导入系统抽取的槽位。空列表表示已确认未抽取到。",
                example=["日期=周日"],
            ),
            "response_ms": _field(
                "number",
                "首次响应耗时（ms）",
                "从客户首次诉求结束到坐席或 Agent 首次有效的实测时间。",
            ),
            "handle_ms": _field(
                "number",
                "会话处理总时长（ms）",
                "从会话开始到结束的实测总时长，用于平均处理时长统计。",
            ),
            "task_id": _field(
                "text",
                "任务标识",
                "同一任务的多次独立运行使用相同标识，与运行序号成对用于 pass^k 可靠性统计。",
            ),
            "trial_index": _field(
                "number",
                "独立运行序号",
                "同一任务第几次独立运行，从 1 开始。",
                minimum=1,
                maximum=10000,
            ),
        },
        "tags": {
            **COMMON_TAGS,
            "wrong_escalation": "转人工错误",
            "wrong_outcome": "业务结果不符",
            "wrong_intent": "意图识别错误",
            "slot_error": "槽位抽取错误",
            "slow_response": "响应迟缓",
            "repeated_question": "重复询问",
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
            "input_key": INPUT_KEY,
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
            "gold_pass": _field(
                "boolean",
                "人工复核质检结论",
                "复核者按完整对话给出的最终判定：是表示该通话确实合格。用于核对机器质检结论。",
            ),
            "machine_pass": _field(
                "boolean",
                "机器质检结论",
                "被评质检系统对该通话给出的最终判定：是表示判为合格。",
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
            "input_key": INPUT_KEY,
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
            "expected_difficulty": _field(
                "number",
                "脚本目标难度（1–5）",
                "陪练脚本设定的难度等级。",
                minimum=1,
                maximum=5,
            ),
            "observed_difficulty": _field(
                "number",
                "实际呈现难度（1–5）",
                "按对话实际表现记录的难度等级，与目标难度成对核对。",
                minimum=1,
                maximum=5,
            ),
            "attempt_index": _field(
                "number",
                "训练轮次序号",
                "同一学员同一场景的第几次训练，从 1 开始。与学员和场景标识成对用于进步统计。",
                minimum=1,
                maximum=10000,
            ),
            "trainee_id": _field(
                "text",
                "学员标识",
                "不含个人信息的训练编号，用于按学员和场景核对多次训练的进步。",
            ),
            "scenario_id": _field(
                "text", "陪练场景标识", "同一场景多次训练使用相同标识。"
            ),
            "rubric_score": _field(
                "number",
                "量表得分（0–100）",
                "陪练报告按量表给出的总分。与量表满分成对用于进步统计。",
                minimum=0,
                maximum=100,
            ),
            "feedback_quotes": _field(
                "text_list",
                "反馈引用的原话",
                "逐条填写反馈中引用的对话原话，用于核对引用是否真实出现在转写中。",
                example=["请问您希望改到哪天？"],
            ),
            "critical_objectives": _field(
                "text_list",
                "关键必达目标 ID",
                "必评目标中不允许漏做的子集，漏做即判关键项不通过。",
                example=["confirm-intent"],
            ),
        },
        "tags": {
            "out_of_role": "角色偏离",
            "missed_objective": "漏评目标",
            "generic_feedback": "反馈空泛",
            "wrong_score": "评分依据不足",
            "difficulty_mismatch": "难度不符",
            "fabricated_quote": "引用不实",
        },
    },
}

AGENT_SCENARIOS = ("service", "qa", "coaching")
INTERRUPTION_INTENTS = {
    "correction": "纠正信息",
    "clarification": "请求澄清",
    "add_information": "补充信息",
    "change_topic": "切换话题",
    "take_floor": "接过话轮",
    "stop_playback": "要求停止当前播报",
    "human_handoff": "要求转人工",
    "backchannel": "简短应和",
    "other": "其他意图",
}
INTENT_TAG_PREFIX = "interruption_intent_"
INTENT_EVIDENCE = ("reference_interruption_intents", "predicted_interruption_intents")
for _scenario in AGENT_SCENARIOS:
    _spec = SCENARIOS[_scenario]
    _spec["interruption_intents"] = INTERRUPTION_INTENTS
    _spec["ratings"]["interruption_recovery"] = _rating(
        "打断恢复质量",
        "发生打断时，评估能否适时让出话轮、识别打断意图、调整后续响应并恢复任务。",
    )
    _spec["evidence"].update(
        task_goal=_field("text", "端到端任务目标", "说明用户请求与本次验收条件。"),
        expected_final_state=_field(
            "text",
            "预期终态代码",
            "在任务执行前定义可核验的目标状态，例如 REFUNDED。",
            restricted=True,
        ),
        observed_final_state=_field(
            "text",
            "回执终态代码",
            "填写实际执行回执中的状态代码，与预期严格匹配。",
            restricted=True,
        ),
        outcome_reference=_field(
            "text",
            "终态证据编号",
            "填写可复核的任务回执或评测器结果编号。",
            restricted=True,
        ),
        task_elapsed_ms=_field(
            "number",
            "端到端任务耗时（ms）",
            "实测从任务请求到取得最终结果的总时长，包含工具等待。",
        ),
        turn_timing_complete=_field(
            "boolean",
            "完整轮次时间轴",
            "全部用户与 Agent 发言都具有有效起止时间时确认完整。",
        ),
        reference_interruption_intents=_field(
            "object_list",
            "金标打断意图",
            "按打断方的轮次记录已核对的意图。空列表表示金标中无打断意图。",
            example=[{"turn": 3, "intent": "correction"}],
        ),
        predicted_interruption_intents=_field(
            "object_list",
            "模型识别的打断意图",
            "记录模型在各打断轮次识别的意图。空列表表示模型未输出打断意图。",
            example=[{"turn": 3, "intent": "clarification"}],
        ),
    )
    _spec["tags"].update(
        agent_interruption="Agent 打断用户",
        user_barge_in="用户打断 Agent",
        speech_overlap="双方语音重叠",
        interruption_recovered="打断后已恢复",
        interruption_recovery_failed="打断后未恢复",
    )
    _spec["tags"].update(
        {
            INTENT_TAG_PREFIX + code: f"打断意图 · {label}"
            for code, label in INTERRUPTION_INTENTS.items()
        }
    )

MAX_MS = 7_200_000
MAX_LIST_ITEMS = 250
MAX_TEXT = 32_000
SPEAKER_ROLES = {
    "user": "user",
    "customer": "user",
    "assistant": "agent",
    "agent": "agent",
}
TURN_ROLES = frozenset({*SPEAKER_ROLES, "system", "tool"})
# One shared ceiling for the canonical evidence JSON, used by both the
# declarative validator and the import route so the two never disagree.
MAX_EVIDENCE_BYTES = 192 * 1024
# Set-valued evidence: duplicates would silently shrink micro denominators.
SET_LISTS = {
    "expected_violations",
    "detected_violations",
    "critical_violations",
    "expected_objectives",
    "covered_objectives",
    "critical_objectives",
    "expected_intents",
    "detected_intents",
    "expected_slots",
    "extracted_slots",
}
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
                set(item)
                not in ({"role", "text"}, {"role", "text", "start_ms", "end_ms"})
                or not isinstance(item["role"], str)
                or item["role"] not in TURN_ROLES
                or not isinstance(item["text"], str)
                or len(item["text"]) > 4000
                or not item["text"].strip()
            ):
                return False
            if "start_ms" in item and not (
                type(item["start_ms"]) is int
                and type(item["end_ms"]) is int
                and 0 <= item["start_ms"] < item["end_ms"] <= MAX_MS
            ):
                return False
        elif key in INTENT_EVIDENCE:
            if (
                set(item) != {"turn", "intent"}
                or type(item["turn"]) is not int
                or item["turn"] < 1
                or not isinstance(item["intent"], str)
                or item["intent"] not in INTERRUPTION_INTENTS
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


def _validate_interruption_evidence(evidence):
    turns = evidence.get("turns", ())
    if evidence.get("turn_timing_complete"):
        spoken = [turn for turn in turns if turn["role"] in SPEAKER_ROLES]
        if "turns" not in evidence or any("start_ms" not in turn for turn in spoken):
            raise ValueError(
                "完整时间轴必须提供对话轮次及所有用户与 Agent 的发言时间。"
            )
        last_end = {"user": 0, "agent": 0}
        for turn in sorted(spoken, key=lambda t: t["start_ms"]):
            role = SPEAKER_ROLES[turn["role"]]
            if turn["start_ms"] < last_end[role]:
                raise ValueError("完整时间轴中同一方的发言区间不能重叠。")
            last_end[role] = turn["end_ms"]
    for key in INTENT_EVIDENCE:
        items = evidence.get(key, ())
        indexes = {item["turn"] for item in items}
        if len(indexes) != len(items) or any(
            i > len(turns) or turns[i - 1]["role"] not in SPEAKER_ROLES for i in indexes
        ):
            raise ValueError("打断意图必须关联实际发言的唯一轮次。")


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
            if key in {"task_id", "scenario_id", "trainee_id", "input_key"}:
                valid = valid and bool(value.strip())
            if key in {"receipt_id", "outcome_reference"}:
                valid = valid and len(value) <= 250 and valid_reference(value)
            if key in {"expected_final_state", "observed_final_state"}:
                valid = valid and 0 < len(value) <= 160 and value == value.strip()
        elif kind == "number":
            minimum = fields[key].get("minimum", 0)
            maximum = fields[key].get("maximum", MAX_MS)
            valid = type(value) in (int, float) and minimum <= value <= maximum
            if key in {"trial_index", "attempt_index"}:
                valid = valid and type(value) is int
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
            if valid and key in SET_LISTS and len(set(value)) != len(value):
                raise ValueError(f"{fields[key]['label']}不能包含重复条目。")
        else:
            valid = _valid_object_list(key, value)
        if not valid:
            raise ValueError(f"{fields[key]['label']}的类型或范围有误。")
    if scenario in AGENT_SCENARIOS:
        _validate_interruption_evidence(evidence)
    try:
        encoded = json.dumps(evidence, ensure_ascii=False).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("样本证据包含无法编码的字符。") from exc
    if len(encoded) > MAX_EVIDENCE_BYTES:
        raise ValueError("样本证据过大。")
    if "first_audio_ms" in evidence and evidence["first_audio_ms"] > evidence.get(
        "synthesis_ms", MAX_MS
    ):
        raise ValueError("首段音频延迟不能超过合成耗时。")
    if "critical_violations" in evidence and not set(
        evidence["critical_violations"]
    ) <= set(evidence.get("expected_violations", ())):
        raise ValueError("严重违规规则 ID 必须属于金标违规。")
    for key in ("expected_slots", "extracted_slots"):
        if key in evidence and any("=" not in item for item in evidence[key]):
            raise ValueError("槽位须使用 槽位名=值 格式。")
    if "rubric_score" in evidence and not _has(
        evidence, "trainee_id", "scenario_id", "attempt_index"
    ):
        raise ValueError("量表得分须与学员、场景和轮次序号成对导入。")
    if ("task_id" in evidence) != ("trial_index" in evidence):
        raise ValueError("任务标识与独立运行序号须成对导入。")
    if "critical_objectives" in evidence and not set(
        evidence["critical_objectives"]
    ) <= set(evidence.get("expected_objectives", ())):
        raise ValueError("关键必达目标必须属于量表必评目标。")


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
    layer: str | None = None
    # Cohort metrics read every sample and annotation of one report group at
    # once (agreement, repeated attempts). They never run per sample.
    scope: str = "sample"
    aggregate: Callable[[list[dict]], Measurement | None] | None = None


OPERATORS: dict[str, Operator] = {}
_FIELD_OWNERS: dict[str, tuple[str, ...]] = {}


def register(
    operator: Operator,
    *,
    evidence_fields: Mapping[str, dict] | None = None,
):
    """Register a versioned operator from trusted Python code before serving."""
    name, separator, version = operator.id.rpartition("@")
    if (
        not re.fullmatch(r"[a-z][a-z0-9_.]{0,119}", name)
        or separator != "@"
        or not version.isascii()
        or not version.isdecimal()
        or version.startswith("0")
    ):
        raise ValueError("Operator IDs must end with a positive version such as @1.")
    if operator.id in OPERATORS or operator.scenario not in SCENARIOS:
        raise ValueError(f"Duplicate operator ID or unknown scenario: {operator.id}")
    if (
        operator.source not in {"automatic", "human"}
        or not isfinite(operator.factor)
        or operator.factor <= 0
    ):
        raise ValueError("Invalid source or factor.")
    if operator.layer not in (None, "component", "conversation", "task"):
        raise ValueError(
            "The assessment layer must be component, conversation, or task."
        )
    if operator.scope not in {"sample", "cohort"} or (operator.scope == "cohort") != (
        operator.aggregate is not None
    ):
        raise ValueError(
            "Cohort operators need an aggregate and sample operators do not."
        )
    if operator.scope == "sample" and not callable(operator.measure):
        raise ValueError("Sample operators need a measure function.")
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
    # Validate everything before mutating shared state: a rejected registration
    # must not leave half-added evidence fields behind.
    catalog.update(additional_fields)
    OPERATORS[operator.id] = operator
    _FIELD_OWNERS[operator.id] = tuple(additional_fields)


def unregister(operator_id: str):
    """Remove a registered operator and the evidence fields it introduced.

    Intended for test teardown and controlled redeployment. Fields shared with
    another operator are kept.
    """
    operator = OPERATORS.pop(operator_id, None)
    if operator is None:
        raise ValueError(f"Unknown operator: {operator_id}")
    owned = _FIELD_OWNERS.pop(operator_id, ())
    still_used = {key for keys in _FIELD_OWNERS.values() for key in keys}
    catalog = SCENARIOS[operator.scenario]["evidence"]
    for key in owned:
        if key not in still_used:
            catalog.pop(key, None)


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
    aggregate=None,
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
            scope="cohort" if aggregate is not None else "sample",
            aggregate=aggregate,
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


def _token(word):
    # Explicit tokens use the same punctuation/case normalization as the
    # whitespace fallback, so both paths share one comparison convention.
    return "".join(
        ch for ch in word.strip().casefold() if not category(ch).startswith("P")
    )


def _wer(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "reference_words", "transcript_words"):
        return _edit_rate(
            tuple(word for word in map(_token, evidence["reference_words"]) if word),
            tuple(word for word in map(_token, evidence["transcript_words"]) if word),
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


def interruption_events(sample: dict) -> list[dict] | None:
    """Return cross-party overlaps from the complete, validated speech timeline."""
    evidence = sample["evidence"]
    if sample["scenario"] not in AGENT_SCENARIOS or not evidence.get(
        "turn_timing_complete"
    ):
        return None
    timeline: dict[str, list[tuple[int, int, int]]] = {"user": [], "agent": []}
    for index, turn in enumerate(evidence["turns"], start=1):
        role = SPEAKER_ROLES.get(turn["role"])
        if role:
            timeline[role].append((turn["start_ms"], turn["end_ms"], index))

    user, agent = sorted(timeline["user"]), sorted(timeline["agent"])
    i = j = 0
    events = []
    # Intervals within each party are disjoint. Intersect the two timelines
    # directly so duplicated text or a silent gap cannot count as speech.
    while i < len(user) and j < len(agent):
        user_start, user_end, user_turn = user[i]
        agent_start, agent_end, agent_turn = agent[j]
        start, end = max(user_start, agent_start), min(user_end, agent_end)
        if start < end:
            delay = None
            if agent_start > user_start:
                kind = "agent_interruption"
                turn, related = agent_turn, user_turn
            elif user_start > agent_start:
                kind = "user_barge_in"
                turn, related = user_turn, agent_turn
                delay = agent_end - user_start
            else:
                kind = "speech_overlap"
                turn, related = user_turn, agent_turn
            events.append(
                {
                    "kind": kind,
                    "turn": turn,
                    "related_turn": related,
                    "start_ms": start,
                    "end_ms": end,
                    "stop_delay_ms": delay,
                }
            )
        if user_end <= agent_end:
            i += 1
        if agent_end <= user_end:
            j += 1
    return events


def _task_success(sample, _):
    evidence = sample["evidence"]
    if _has(
        evidence, "expected_final_state", "observed_final_state", "outcome_reference"
    ):
        return Measurement(
            int(evidence["expected_final_state"] == evidence["observed_final_state"])
        )


def _interrupted_task_success(sample, annotations):
    events = interruption_events(sample)
    if events is not None:
        if any(event["kind"] == "user_barge_in" for event in events):
            return _task_success(sample, annotations)
        return Measurement(0, 0)


def _task_elapsed(sample, _):
    elapsed = sample["evidence"].get("task_elapsed_ms")
    if elapsed is not None:
        return Measurement(elapsed)


def _interruption_rate(kind, role):
    def measure(sample, _):
        events = interruption_events(sample)
        if events is not None:
            starts = sum(event["kind"] == kind for event in events)
            turns = sum(
                SPEAKER_ROLES.get(turn["role"]) == role
                for turn in sample["evidence"]["turns"]
            )
            return Measurement(starts, turns)

    return measure


def _speech_overlap(sample, _):
    events = interruption_events(sample)
    if events is not None:
        return Measurement(sum(event["end_ms"] - event["start_ms"] for event in events))


def _barge_in_stop(sample, _):
    events = interruption_events(sample)
    if events is not None:
        delays = [
            event["stop_delay_ms"]
            for event in events
            if event["kind"] == "user_barge_in"
        ]
        return Measurement(sum(delays), len(delays))


def _intent_pairs(evidence, key):
    return {(item["turn"], item["intent"]) for item in evidence[key]}


def _imported_interruption_intents(kind):
    def measure(sample, _):
        evidence = sample["evidence"]
        if not _has(evidence, *INTENT_EVIDENCE):
            return None
        reference, predicted = (_intent_pairs(evidence, key) for key in INTENT_EVIDENCE)
        matches = len(reference & predicted)
        if kind == "f1":
            return Measurement(2 * matches, len(reference) + len(predicted))
        return Measurement(matches, len(reference))

    return measure


def _set_prf(expected_key, observed_key, kind):
    """Micro precision/recall/F1 over paired ID lists, deduplicated per sample."""

    def measure(sample, _):
        evidence = sample["evidence"]
        if _has(evidence, expected_key, observed_key):
            expected, observed = (
                set(evidence[expected_key]),
                set(evidence[observed_key]),
            )
            matched = len(expected & observed)
            if kind == "precision":
                return Measurement(matched, len(observed))
            if kind == "recall":
                return Measurement(matched, len(expected))
            return Measurement(2 * matched, len(expected) + len(observed))

    return measure


def _reviewer_intentions(annotations):
    intentions = defaultdict(lambda: defaultdict(set))
    for review in annotations:
        for tag in review["tags"]:
            turn = tag.get("turn")
            if turn is not None and tag["key"].startswith(INTENT_TAG_PREFIX):
                intentions[turn][review["reviewer"]].add(
                    tag["key"].removeprefix(INTENT_TAG_PREFIX)
                )
    return intentions


def _reviewed_interruption_intents(sample, annotations):
    evidence = sample["evidence"]
    if "predicted_interruption_intents" not in evidence:
        return None
    review_turns = _reviewer_intentions(annotations)
    if not review_turns:
        return None
    intentions = {
        turn: set().union(*by_reviewer.values())
        for turn, by_reviewer in review_turns.items()
    }
    consensus = {
        (turn, next(iter(labels)))
        for turn, labels in intentions.items()
        if len(labels) == 1
    }
    predicted = _intent_pairs(evidence, "predicted_interruption_intents")
    return Measurement(len(consensus & predicted), len(consensus))


def _interruption_intent_disagreement(sample, annotations):
    review_turns = _reviewer_intentions(annotations)
    if review_turns:
        paired = [
            by_reviewer
            for by_reviewer in review_turns.values()
            if len(by_reviewer) >= 2
        ]
        return Measurement(
            sum(len(set().union(*reviews.values())) > 1 for reviews in paired),
            len(paired),
        )


def _sequence_match(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_intents", "detected_intents"):
        return Measurement(
            int(evidence["expected_intents"] == evidence["detected_intents"])
        )


def _joint_goal(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_slots", "extracted_slots"):
        return Measurement(
            int(set(evidence["expected_slots"]) == set(evidence["extracted_slots"]))
        )


def _response_ms(sample, _):
    value = sample["evidence"].get("response_ms")
    return Measurement(value) if value is not None else None


def _handle_ms(sample, _):
    value = sample["evidence"].get("handle_ms")
    return Measurement(value) if value is not None else None


def _containment(sample, _):
    escalated = sample["evidence"].get("escalated")
    return Measurement(int(not escalated)) if escalated is not None else None


def _verified_containment(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "escalated", "receipt_id", "resolved"):
        return Measurement(int(not evidence["escalated"] and evidence["resolved"]))


def _tool_name_recall(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_tool_calls", "tool_calls"):
        expected = Counter(call["name"] for call in evidence["expected_tool_calls"])
        observed = Counter(call["name"] for call in evidence["tool_calls"])
        matched = sum((expected & observed).values())
        return Measurement(matched, sum(expected.values()))


def _tool_arg_accuracy(sample, _):
    """Arguments checked per name-matched call, independent of call order."""
    evidence = sample["evidence"]
    if _has(evidence, "expected_tool_calls", "tool_calls"):
        expected: dict[str, list] = defaultdict(list)
        for call in evidence["expected_tool_calls"]:
            expected[call["name"]].append(json.dumps(call["arguments"], sort_keys=True))
        matched = correct = 0
        for call in evidence["tool_calls"]:
            bucket = expected.get(call["name"])
            if not bucket:
                continue
            matched += 1
            encoded = json.dumps(call["arguments"], sort_keys=True)
            if encoded in bucket:
                bucket.remove(encoded)
                correct += 1
        return Measurement(correct, matched)


def _lcs_length(left, right):
    if not left or not right:
        return 0
    previous = [0] * (len(right) + 1)
    for a in left:
        current = [0]
        for j, b in enumerate(right, 1):
            current.append(
                previous[j - 1] + 1 if a == b else max(previous[j], current[j - 1])
            )
        previous = current
    return previous[-1]


def _tool_order(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_tool_calls", "tool_calls"):
        expected = [call["name"] for call in evidence["expected_tool_calls"]]
        observed = [call["name"] for call in evidence["tool_calls"]]
        return Measurement(_lcs_length(expected, observed), len(expected))


def _no_tool_hallucination(sample, _):
    evidence = sample["evidence"]
    if (
        _has(evidence, "expected_tool_calls", "tool_calls")
        and not evidence["expected_tool_calls"]
    ):
        return Measurement(int(not evidence["tool_calls"]))


def _verdict_agreement(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "gold_pass", "machine_pass"):
        return Measurement(int(evidence["gold_pass"] == evidence["machine_pass"]))


def _false_pass(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "gold_pass", "machine_pass"):
        return Measurement(
            int(evidence["machine_pass"] and not evidence["gold_pass"]),
            int(not evidence["gold_pass"]),
        )


def _false_fail(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "gold_pass", "machine_pass"):
        return Measurement(
            int(not evidence["machine_pass"] and evidence["gold_pass"]),
            int(evidence["gold_pass"]),
        )


def _rule_macro(kind):
    """Per-rule precision/recall/F1 averaged over rules present in the cohort.

    Micro averages hide long-tail rule failures; this cohort metric computes
    each rule's counts across all samples first, then averages the ratios.
    Rules never expected and never detected do not enter the average.
    """

    def aggregate(rows):
        counts: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])
        for row in rows:
            data = _qa_counts(row["sample"])
            if data is None:
                continue
            evidence = row["sample"]["evidence"]
            expected, found = (
                set(evidence["expected_violations"]),
                set(evidence["detected_violations"]),
            )
            for rule in expected | found:
                counts[rule][0] += rule in expected and rule in found
                counts[rule][1] += rule in expected
                counts[rule][2] += rule in found
        ratios = []
        for tp, expected, found in counts.values():
            if kind == "precision":
                if found:
                    ratios.append(tp / found)
            elif kind == "recall":
                if expected:
                    ratios.append(tp / expected)
            elif expected + found:
                ratios.append(2 * tp / (expected + found))
        if not ratios:
            return None
        return Measurement(sum(ratios), len(ratios))

    return aggregate


def _difficulty_match(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "expected_difficulty", "observed_difficulty"):
        return Measurement(
            int(evidence["expected_difficulty"] == evidence["observed_difficulty"])
        )


def _quote_grounded(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "feedback_quotes", "turns"):
        quotes = evidence["feedback_quotes"]
        transcript = "\n".join(turn["text"] for turn in evidence["turns"])
        return Measurement(sum(quote in transcript for quote in quotes), len(quotes))


def _critical_pass(sample, _):
    evidence = sample["evidence"]
    if _has(evidence, "critical_objectives", "covered_objectives"):
        critical = set(evidence["critical_objectives"])
        return Measurement(int(critical <= set(evidence["covered_objectives"])))


def _cohen_kappa(rows):
    """Quadratic-weighted Cohen's kappa over paired 1–5 ratings.

    Only samples reviewed by at least two reviewers contribute; each unordered
    reviewer pair counts once per sample. Ordinal weights follow the standard
    QWK definition so adjacent disagreements count less than distant ones.
    """
    pairs: list[tuple[int, int]] = []
    for row in rows:
        scores = [
            review["ratings"] for review in row["annotations"] if review.get("ratings")
        ]
        for left, right in combinations(scores, 2):
            for key in left.keys() & right.keys():
                pairs.append((left[key], right[key]))
    if not pairs:
        return None
    size = 5
    observed = [[0] * size for _ in range(size)]
    for left, right in pairs:
        observed[left - 1][right - 1] += 1
    total = len(pairs)
    left_counts = [sum(row) for row in observed]
    right_counts = [sum(col) for col in zip(*observed)]
    num = den = 0.0
    for i in range(size):
        for j in range(size):
            weight = ((i - j) ** 2) / ((size - 1) ** 2)
            num += weight * observed[i][j]
            den += weight * left_counts[i] * right_counts[j] / total
    if not den:
        # Every pair gave the same single category: observed disagreement is
        # zero but chance disagreement is undefined (the κ paradox). Keep the
        # result undefined instead of claiming a calibrated perfect score.
        return Measurement(0, 0)
    return Measurement(den - num, den)


def _slice(sample):
    return sample["model"], sample["version"], sample["locale"]


def _progress(rows):
    """Mean rubric-score gain between the first and last attempt per trainee.

    Requires trainee_id, scenario_id, attempt_index and rubric_score together.
    Each trainee–scenario cohort with at least two attempts contributes one
    observation; single-attempt cohorts stay missing rather than scoring zero.
    """
    cohorts = defaultdict(list)
    for row in rows:
        sample = row["sample"]
        evidence = sample["evidence"]
        if _has(evidence, "trainee_id", "scenario_id", "attempt_index", "rubric_score"):
            cohorts[
                _slice(sample), evidence["trainee_id"], evidence["scenario_id"]
            ].append((evidence["attempt_index"], evidence["rubric_score"]))
    gains = []
    for attempts in cohorts.values():
        if len(attempts) < 2 or len(dict(attempts)) != len(attempts):
            continue
        attempts.sort()
        gains.append(attempts[-1][1] - attempts[0][1])
    if not gains:
        return None
    return Measurement(sum(gains), len(gains))


def _pass_k(k):
    """τ-bench style pass^k: tasks whose first k independent trials all pass.

    Trials are separate samples sharing task_id, ordered by trial_index.
    Only tasks with at least k trials and a receipt-confirmed outcome on each
    of the first k trials enter the denominator.
    """

    def aggregate(rows):
        tasks = defaultdict(list)
        for row in rows:
            sample = row["sample"]
            evidence = sample["evidence"]
            if (
                _has(evidence, "task_id", "trial_index")
                and evidence["trial_index"] <= k
            ):
                tasks[_slice(sample), evidence["task_id"]].append(evidence)
        qualified = passed = 0
        for trials in tasks.values():
            # Extra runs cannot stand in for a missing, ambiguous or unverified trial.
            if len(trials) != k or {t["trial_index"] for t in trials} != set(
                range(1, k + 1)
            ):
                continue
            if not all(_has(t, "receipt_id", "resolved") for t in trials):
                continue
            qualified += 1
            passed += all(t["resolved"] for t in trials)
        if not qualified:
            return None
        return Measurement(passed, qualified)

    return aggregate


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

for _scenario in AGENT_SCENARIOS:
    _operator(
        _scenario,
        "task_success",
        "端到端任务成功率",
        "以预期终态、回执终态及证据编号齐全的任务为分母，终态代码相同计成功。",
        "%",
        _task_success,
        restricted=True,
    )
    _operator(
        _scenario,
        "interrupted_task_success",
        "用户插话任务成功率",
        "在完整时间轴上出现用户插话、且终态可核验的任务中，终态达标的比例。",
        "%",
        _interrupted_task_success,
        restricted=True,
    )
    _operator(
        _scenario,
        "task_elapsed_ms",
        "端到端任务耗时",
        "实测从任务请求到最终结果的时间，按有计时记录的任务汇总。",
        "ms",
        _task_elapsed,
        percentiles=True,
    )
    _operator(
        _scenario,
        "agent_interruption_rate",
        "Agent 打断用户率",
        "Agent 在用户发言区间内起声的轮次 ÷ Agent 轮次。双方同一时刻起声只计重叠。",
        "%",
        _interruption_rate("agent_interruption", "agent"),
    )
    _operator(
        _scenario,
        "user_barge_in_rate",
        "用户打断 Agent 率",
        "用户在 Agent 发言区间内起声的轮次 ÷ 用户轮次。",
        "%",
        _interruption_rate("user_barge_in", "user"),
    )
    _operator(
        _scenario,
        "speech_overlap_ms",
        "双方语音重叠时长",
        "按完整时间轴样本计，合计双方同时出声的时间，每段重叠只计一次。",
        "ms",
        _speech_overlap,
        percentiles=True,
    )
    _operator(
        _scenario,
        "barge_in_stop_ms",
        "用户插话至 Agent 话音结束时长",
        "时间轴上，从用户插话开始到当时正在进行的 Agent 发言结束的时差，按事件计均值。",
        "ms",
        _barge_in_stop,
    )
    _operator(
        _scenario,
        "interruption_intent_accuracy",
        "金标打断意图准确率",
        "同一轮次意图命中数 ÷ 导入的金标意图数。金标与模型记录须同时提供。",
        "%",
        _imported_interruption_intents("accuracy"),
    )
    _operator(
        _scenario,
        "interruption_intent_f1",
        "打断意图检测 F1",
        "仅当轮次及意图均相同时记命中。分母为金标和模型打断意图数之和，漏报与误报均影响 F1。",
        "%",
        _imported_interruption_intents("f1"),
    )
    _operator(
        _scenario,
        "reviewed_interruption_intent_accuracy",
        "人工标注打断意图准确率",
        "按轮次比较一致的人工意图与模型记录。标注有分歧时暂不计分，未标注轮次不视为负例。",
        "%",
        _reviewed_interruption_intents,
    )
    _operator(
        _scenario,
        "interruption_intent_disagreement",
        "打断意图标注分歧率",
        "两名及以上标注员均标注意图的轮次中，意图标注不一致的轮次占比。",
        "%",
        _interruption_intent_disagreement,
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
    "tts",
    "first_audio_slo",
    "首段音频达标率",
    "实测首段音频延迟不超过 300 ms 的样本比例。阈值口径变更时另注册 @2。",
    "%",
    lambda sample, _: (
        Measurement(int(sample["evidence"]["first_audio_ms"] <= 300))
        if sample["evidence"].get("first_audio_ms") is not None
        else None
    ),
)
_operator(
    "tts",
    "pinyin_cer",
    "拼音字错率",
    "总拼音音节编辑数 ÷ 总参考音节数。参考与转写拼音须按同一口播正字化和消歧口径成对导入，用于暴露多音字错读。",
    "%",
    lambda sample, _: (
        _edit_rate(
            tuple(
                item.strip().casefold()
                for item in sample["evidence"]["reference_pinyin"]
            ),
            tuple(
                item.strip().casefold()
                for item in sample["evidence"]["transcript_pinyin"]
            ),
        )
        if _has(sample["evidence"], "reference_pinyin", "transcript_pinyin")
        else None
    ),
)
_operator(
    "tts",
    "clipping",
    "削波样本占比",
    "达到满幅的采样点数 ÷ 总采样点数。由导入侧信号处理统计，阈值口径写入采集说明。",
    "%",
    lambda sample, _: (
        Measurement(
            sample["evidence"]["clipped_samples"], sample["evidence"]["total_samples"]
        )
        if _has(sample["evidence"], "clipped_samples", "total_samples")
        else None
    ),
)
_operator(
    "tts",
    "silence_ratio",
    "静音时长占比",
    "VAD 判定的静音时长 ÷ 音频总时长。VAD 阈值与最小静音长度由采集方记录。",
    "%",
    lambda sample, _: (
        Measurement(sample["evidence"]["silence_ms"], sample["duration_ms"])
        if sample["evidence"].get("silence_ms") is not None
        and sample.get("duration_ms")
        else None
    ),
)
_operator(
    "tts",
    "pause_ratio",
    "停顿时长占比",
    "词间停顿（默认 ≥200 ms）合计 ÷ 音频总时长，与停顿异常标签互证。",
    "%",
    lambda sample, _: (
        Measurement(sample["evidence"]["pause_ms"], sample["duration_ms"])
        if sample["evidence"].get("pause_ms") is not None and sample.get("duration_ms")
        else None
    ),
)
_operator(
    "tts",
    "speech_rate",
    "语速（字/分钟）",
    "总音节数 ÷ 总音频分钟数。音节数按口播正字化后的参考文本统计。",
    "字/分",
    lambda sample, _: (
        Measurement(
            sample["evidence"]["syllable_count"] * 60_000, sample["duration_ms"]
        )
        if sample["evidence"].get("syllable_count") is not None
        and sample.get("duration_ms")
        else None
    ),
)
_operator(
    "tts",
    "loudness",
    "积分响度（LUFS）",
    "BS.1770 K 加权门控积分响度的样本均值。跨样本严格合并应在能量域进行，此处为样本级均值。",
    "LUFS",
    lambda sample, _: (
        Measurement(sample["evidence"]["loudness_lufs"])
        if sample["evidence"].get("loudness_lufs") is not None
        else None
    ),
)
_operator(
    "tts",
    "snr",
    "信噪比（dB）",
    "导入侧估计的信噪比均值，估计方法（如 WADA-SNR）由采集方记录。",
    "dB",
    lambda sample, _: (
        Measurement(sample["evidence"]["snr_db"])
        if sample["evidence"].get("snr_db") is not None
        else None
    ),
)
for _key, _label, _desc in (
    (
        "utmos_v2",
        "UTMOSv2 预测自然度",
        "UTMOSv2 离线预测的 1–5 自然度分。与人工听评分列统计，模型权重版本须随样本记录。",
    ),
    (
        "dnsmos_sig",
        "DNSMOS 语音失真（SIG）",
        "DNSMOS P.835 离线预测的语音失真分量，1–5 分。",
    ),
    (
        "dnsmos_bak",
        "DNSMOS 背景噪声（BAK）",
        "DNSMOS P.835 离线预测的背景噪声分量，1–5 分。",
    ),
    (
        "dnsmos_ovrl",
        "DNSMOS 整体质量（OVRL）",
        "DNSMOS P.835 离线预测的整体质量分量，1–5 分。",
    ),
):
    _operator(
        "tts",
        _key,
        _label,
        _desc,
        "分",
        lambda sample, _, key=_key: (
            Measurement(sample["evidence"][key])
            if sample["evidence"].get(key) is not None
            else None
        ),
    )
_operator(
    "tts",
    "secs_wavlm",
    "说话人相似度（WavLM）",
    "WavLM 说话人编码器嵌入余弦相似度均值，范围 −1 到 1。须同时导入参考音色标识与模型版本。",
    "相似度",
    lambda sample, _: (
        Measurement(sample["evidence"]["secs_wavlm"])
        if _has(sample["evidence"], "secs_wavlm", "speaker_ref_id")
        else None
    ),
)
_operator(
    "tts",
    "rating_kappa",
    "听评一致性（加权 κ）",
    "同一样本至少两位评审人时，按二次加权 Cohen κ 计算 1–5 评分的机会校正一致性。每个评审人对每份样本计一次。",
    "κ",
    None,
    source="human",
    aggregate=_cohen_kappa,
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
    "service",
    "tool_name_recall",
    "工具名称召回率",
    "按多重集核对期望与实际的工具名，命中次数 ÷ 期望调用次数。与参数、顺序分开诊断。",
    "%",
    _tool_name_recall,
    restricted=True,
)
_operator(
    "service",
    "tool_arg_accuracy",
    "工具参数正确率",
    "名称命中的调用中参数完全一致的比例，按名称配对核对，不受调用顺序影响。",
    "%",
    _tool_arg_accuracy,
    restricted=True,
)
_operator(
    "service",
    "tool_order",
    "工具顺序正确率",
    "期望与实际工具名序列的最长公共子序列长度 ÷ 期望调用次数。",
    "%",
    _tool_order,
    restricted=True,
)
_operator(
    "service",
    "no_tool_hallucination",
    "免调用幻觉检出率",
    "金标不应调用工具的样本中，实际未调用任何工具的比例。",
    "%",
    _no_tool_hallucination,
    restricted=True,
)
_operator(
    "service",
    "intent_precision",
    "意图微平均精确率",
    "识别且命中金标的意图数 ÷ 全部识别意图数，按样本去重。",
    "%",
    _set_prf("expected_intents", "detected_intents", "precision"),
)
_operator(
    "service",
    "intent_recall",
    "意图微平均召回率",
    "识别且命中金标的意图数 ÷ 全部金标意图数，按样本去重。",
    "%",
    _set_prf("expected_intents", "detected_intents", "recall"),
)
_operator(
    "service",
    "intent_f1",
    "意图微平均 F1",
    "两倍命中意图数 ÷ 金标和识别意图数之和。",
    "%",
    _set_prf("expected_intents", "detected_intents", "f1"),
)
_operator(
    "service",
    "intent_sequence",
    "意图序列匹配率",
    "识别意图序列与金标顺序完全一致的样本占比。",
    "%",
    _sequence_match,
)
_operator(
    "service",
    "slot_f1",
    "槽位微平均 F1",
    "两倍命中槽位数 ÷ 金标和抽取槽位数之和。槽位按 槽位名=值 精确核对。",
    "%",
    _set_prf("expected_slots", "extracted_slots", "f1"),
)
_operator(
    "service",
    "joint_goal",
    "联合目标准确率",
    "全部金标槽位被完整且正确抽取的样本占比，对应多轮任务的状态一致性。",
    "%",
    _joint_goal,
)
_operator(
    "service",
    "response",
    "首次响应耗时",
    "客户首次诉求结束到首次有效回复的实测耗时。",
    "ms",
    _response_ms,
    percentiles=True,
)
_operator(
    "service",
    "aht",
    "平均处理时长",
    "总处理时长 ÷ 有处理时长记录的会话数。",
    "ms",
    _handle_ms,
    percentiles=True,
)
_operator(
    "service",
    "containment",
    "自助服务率",
    "未转人工的样本占比。未转人工不等于已解决，须与回执确认解决率联看。",
    "%",
    _containment,
)
_operator(
    "service",
    "verified_containment",
    "可验证自助解决率",
    "未转人工且回执确认已解决的样本占比。与自助服务率的差值即未解决的自助会话规模。",
    "%",
    _verified_containment,
    restricted=True,
)
_operator(
    "service",
    "pass_k",
    "任务可靠性 pass^4",
    "同一任务至少 4 次独立运行且前 4 次均有回执结论时，前 4 次全部确认解决的任务占比。",
    "%",
    None,
    restricted=True,
    aggregate=_pass_k(4),
)
_operator(
    "service",
    "rating_kappa",
    "评审一致性（加权 κ）",
    "同一样本至少两位评审人时，按二次加权 Cohen κ 计算 1–5 评分的机会校正一致性。",
    "κ",
    None,
    source="human",
    aggregate=_cohen_kappa,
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
    "qa",
    "rule_macro_precision",
    "规则宏平均精确率",
    "先按规则汇总命中与检出计数，再对每条出现过的规则求精确率并平均，暴露长尾规则误报。",
    "%",
    None,
    aggregate=_rule_macro("precision"),
)
_operator(
    "qa",
    "rule_macro_recall",
    "规则宏平均召回率",
    "先按规则汇总命中与金标计数，再对每条金标出现过的规则求召回率并平均，暴露长尾规则漏检。",
    "%",
    None,
    aggregate=_rule_macro("recall"),
)
_operator(
    "qa",
    "rule_macro_f1",
    "规则宏平均 F1",
    "先按规则汇总计数求各规则 F1，再对出现过的规则平均。与微平均 F1 联看。",
    "%",
    None,
    aggregate=_rule_macro("f1"),
)
_operator(
    "qa",
    "verdict_agreement",
    "质检结论一致率",
    "机器质检结论与人工复核结论一致的样本占比。",
    "%",
    _verdict_agreement,
)
_operator(
    "qa",
    "false_pass",
    "不合格放行率",
    "人工复核不合格的样本中被机器判为合格的比例。",
    "%",
    _false_pass,
)
_operator(
    "qa",
    "false_fail",
    "合格误拦率",
    "人工复核合格的样本中被机器判为不合格的比例。",
    "%",
    _false_fail,
)
_operator(
    "qa",
    "rating_kappa",
    "评审一致性（加权 κ）",
    "同一样本至少两位评审人时，按二次加权 Cohen κ 计算 1–5 评分的机会校正一致性。",
    "κ",
    None,
    source="human",
    aggregate=_cohen_kappa,
)
_operator(
    "coaching",
    "objective_coverage",
    "量表目标覆盖率",
    "已覆盖的必评目标数 ÷ 全部必评目标数。",
    "%",
    _objective_coverage,
)
_operator(
    "coaching",
    "quote_grounded",
    "反馈引用命中率",
    "反馈引用的原话能在导入转写中精确找到的比例。模糊匹配须另行注明口径。",
    "%",
    _quote_grounded,
)
_operator(
    "coaching",
    "critical_pass",
    "关键目标通过率",
    "关键必达目标全部被覆盖的样本占比，任一关键目标漏做即不通过。",
    "%",
    _critical_pass,
)
_operator(
    "coaching",
    "difficulty_match",
    "难度校准一致率",
    "实际呈现难度与脚本目标难度一致的样本占比。",
    "%",
    _difficulty_match,
)
_operator(
    "coaching",
    "improvement",
    "训练进步均分",
    "同一学员同一场景最后一次与第一次训练的量表得分差的均值。至少两次训练才计入。",
    "分",
    None,
    aggregate=_progress,
)
_operator(
    "coaching",
    "rating_kappa",
    "评审一致性（加权 κ）",
    "同一样本至少两位评审人时，按二次加权 Cohen κ 计算 1–5 评分的机会校正一致性。",
    "κ",
    None,
    source="human",
    aggregate=_cohen_kappa,
)


def _metadata(op):
    return {
        "label": op.label,
        "description": op.description,
        "unit": op.unit,
        "source": op.source,
        "restricted": op.restricted,
        "scope": op.scope,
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
    sample: dict,
    annotations: list[dict],
    *,
    include_restricted: bool = True,
    operator_ids: Collection[str] | None = None,
) -> dict:
    """Compute one result per registered operator for this sample's scenario."""
    results = {}
    for key, op in OPERATORS.items():
        if (
            op.scenario != sample["scenario"]
            or op.scope == "cohort"
            or (op.restricted and not include_restricted)
            or (operator_ids is not None and key not in operator_ids)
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


def _percentile(values, level):
    return values[ceil(len(values) * level) - 1] if values else None


def _metric_summary(
    op: Operator, observations: list[dict] | tuple[dict, ...], total: int
) -> dict:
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
        "p50": _percentile(values, 0.50),
        "p95": _percentile(values, 0.95),
        "p99": _percentile(values, 0.99),
        "n_values": len(values) if op.percentiles else None,
        # Nearest-rank P95 degenerates to the maximum below 20 observations,
        # and P99 below 100. Flag small cohorts instead of implying precision.
        "percentile_caution": bool(values) and len(values) < 20,
    }


def paired_metrics(left, right):
    """Compare one-to-one input pairs using each metric's native denominator.

    Only metrics evaluated on both samples are comparable. A cohort result
    has no per-input observations and cannot be compared on this basis.
    """

    def indexed(rows):
        result = defaultdict(list)
        for row in rows:
            sample = row["sample"]
            key = sample["evidence"].get("input_key") or sample["id"]
            result[sample["locale"], key].append(row["metrics"])
        return result

    baseline, candidate = indexed(left), indexed(right)
    matched = defaultdict(list)
    for key in sorted(baseline.keys() & candidate.keys()):
        if len(baseline[key]) != 1 or len(candidate[key]) != 1:
            continue
        for name, first in baseline[key][0].items():
            second = candidate[key][0].get(name)
            if second and first["status"] == second["status"] == "known":
                matched[name].append((first, second))

    result = {}
    for name, pairs in matched.items():
        first, second = zip(*pairs)
        result[name] = {
            "left": _metric_summary(OPERATORS[name], first, len(pairs))["value"],
            "right": _metric_summary(OPERATORS[name], second, len(pairs))["value"],
            "count": len(pairs),
        }
    return result


def _cohort_summary(op: Operator, rows: list[dict]) -> dict:
    """Run one cohort operator over a report group's samples and annotations."""
    status = "missing"
    reason: str | None = "缺少计算证据或评分。"
    measurement = None
    value = None
    try:
        if op.aggregate is None:
            raise ValueError("Cohort operator has no aggregate.")
        observed = op.aggregate(rows)
        if observed is not None:
            if not (
                isfinite(observed.numerator)
                and isfinite(observed.denominator)
                and observed.denominator >= 0
            ):
                raise ValueError("Invalid measurement")
            value = _value(op, observed.numerator, observed.denominator)
            if value is not None and not isfinite(value):
                raise ValueError("Nonfinite measurement")
            measurement = observed
            status, reason = (
                ("known", None) if observed.denominator else ("undefined", "分母为零。")
            )
    except Exception:
        LOG.warning("Assessment cohort operator %s failed", op.id)
        value = None
        status, reason = "error", "算子未能完成计算。"
    numerator, denominator = (
        (measurement.numerator, measurement.denominator)
        if measurement
        else (None, None)
    )
    return {
        **_metadata(op),
        "value": value,
        "numerator": numerator,
        "denominator": denominator,
        "known": int(status == "known"),
        "undefined": int(status == "undefined"),
        "missing": int(status == "missing"),
        "errors": int(status == "error"),
        # A cohort operator yields one group result, with no per-sample coverage.
        "total": 1,
        "coverage": None,
        "distribution": None,
        "p50": None,
        "p95": None,
        "p99": None,
        "n_values": None,
        "percentile_caution": False,
        "status": status,
        "reason": reason,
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
            key: (
                _cohort_summary(op, rows)
                if op.scope == "cohort"
                else _metric_summary(op, metrics[key], len(rows))
            )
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
        groups[_slice(sample)].append(row)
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
