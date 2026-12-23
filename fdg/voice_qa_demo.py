"""Synthetic, receipt-free service-quality examples for both voice workspace modes."""

from base64 import b64encode
from dataclasses import dataclass
from pathlib import Path
from sqlite3 import Connection

from fastapi import HTTPException

from .core import uid
from .voice_calls import ingest
from .voice_labels import Edit, read_labels, save_labels

ASSETS = Path(__file__).parent / "assets"


@dataclass(frozen=True)
class Example:
    title: str
    # Turns alternate customer/agent. Recorded boundaries come from actual PCM
    # frame counts at 16 kHz, including the intentionally mixed overlap.
    lines: tuple[tuple[int, int, str], ...]
    audio: str = ""
    transferred: bool | None = False
    review: tuple[str, str, str] | None = None


EXAMPLES = (
    Example(
        "订单进度查询",
        (
            (180, 2391, "能帮我查一下订单进度吗？"),
            (3011, 5671, "可以，请告诉我订单编号。"),
        ),
        audio="qa-normal.wav",
        review=(
            "进度查询",
            "正常对照",
            "坐席在客户说完后 620 毫秒开始回复，未出现抢话。",
        ),
    ),
    Example(
        "退款到账时间",
        (
            (160, 1980, "退款后多久能到账？"),
            (3480, 6220, "不同付款渠道的到账时间可能不同。"),
        ),
    ),
    Example(
        "转人工服务请求",
        ((120, 1730, "我需要转人工客服。"), (2630, 5180, "好的，我为您转接人工客服。")),
        transferred=True,
        review=("转人工", "人工转接", "转接事件有记录，后续办理结果未知。"),
    ),
    Example(
        "电子发票补开",
        ((180, 2160, "电子发票可以补开吗？"),),
        transferred=None,
    ),
    Example(
        "回电服务投诉",
        (
            (150, 3820, "我要投诉，之前说好的回电一直没等到。"),
            (6020, 9650, "抱歉让您久等了，请说一下具体情况。"),
        ),
        review=(
            "投诉",
            "响应超时",
            "首响为 2,200 毫秒，超过响应上限，未超过连续静默上限。",
        ),
    ),
    Example(
        "退款投诉转接",
        (
            (220, 3797, "退款一直没到账，我想投诉这个问题。"),
            (3317, 5507, "我帮您转接投诉专员。"),
        ),
        audio="qa-overlap.wav",
        transferred=True,
    ),
    Example(
        "退款进度跟进",
        (
            (180, 2738, "申请的退款怎么还没有到账？"),
            (6938, 10636, "抱歉让您久等了，我来核对退款进度。"),
        ),
        audio="qa-silence.wav",
        review=(
            "退费退款",
            "长静默",
            "客户说完后双方静默 4,200 毫秒，首响和连续静默均超限。",
        ),
    ),
    Example(
        "发货进度查询 · 多轮追问",
        (
            (180, 2280, "我想查一下订单进度。"),
            (3000, 5682, "您好，您想了解哪个环节？"),
            (6582, 8485, "什么时候才能发货？"),
            (10785, 13543, "我先为您核对一下发货时间。"),
        ),
        audio="qa-followup.wav",
    ),
)


def _review(db, u, call_id, review):
    intent, tag, note = review
    parts = read_labels(db, u, call_id)["segments"]
    parts[0]["intent"] = intent
    save_labels(
        call_id,
        Edit(
            previous=0,
            operation=uid("qa_review_"),
            segments=parts,
            tags=["模拟复核", tag],
            note="演示预置的模拟复核记录。" + note,
        ),
        u=u,
        db=db,
    )


def create_qa_demo(db: Connection, u: dict) -> dict:
    """Create a complete synthetic project in the caller's writer transaction."""
    from .voice import Agreement, Goal, _publish

    contract = _publish(
        db,
        u,
        Agreement(
            name="智能质检 · 通话服务质量",
            contract_no="DEMO-QA-2026",
            clause=(
                "模拟质检条款。首响时延 P95 不超过 1,500 毫秒，最长静默 P95 不超过 3,000 毫秒，"
                "抢话通话占比不超过 10%。逐轮另查未回复和响应超时。"
                "通话、语音与复核均为合成演示数据，不提供业务解决回执。"
            ),
            start_date="2026-01-01",
            end_date="2026-12-31",
            operation=uid("demo_qa_"),
            min_calls=5,
            min_coverage=80,
            north_star=Goal(key="response_p95_ms", threshold=1500),
            guards=[
                Goal(key="silence_p95_ms", threshold=3000),
                Goal(key="interruption_rate", threshold=10),
            ],
            response_limit_ms=1500,
            silence_limit_ms=3000,
            interruption_limit=0,
        ),
        demo_kind="qa",
    )
    for number, example in enumerate(EXAMPLES, 1):
        parts = [
            {
                "speaker": "customer" if i % 2 == 0 else "agent",
                "start_ms": start,
                "end_ms": end,
                "text": text,
            }
            for i, (start, end, text) in enumerate(example.lines)
        ]
        audio = None
        if example.audio:
            try:
                audio = b64encode((ASSETS / example.audio).read_bytes()).decode("ascii")
            except OSError:
                raise HTTPException(
                    503, "质检演示录音缺失或不可读，请检查安装包。"
                ) from None
        result = ingest(
            db,
            u,
            {
                "project_id": contract["project_id"],
                "contract_version": contract["version"],
                "external_id": f"DEMO-QA-{number:02}",
                "title": "模拟 · " + example.title,
                "started_at": f"2026-12-{number + 1:02}T10:30:00+08:00",
                "duration_ms": example.lines[-1][1]
                + (2200 if len(parts) == 1 else 240),
                "segments": parts,
                "transferred": example.transferred,
                "resolved": None,
                "receipt": "",
                "audio_wav": audio,
                "audio_authorized": audio is not None,
            },
        )
        if example.review:
            _review(db, u, result["id"], example.review)
    seed_tts_assessments(db, u, contract)
    _seed_assessments(db, u, contract)
    return contract


def _adder(db, u, contract):
    """Import helper shared by every demo seed; goes through the public route."""
    from .voice_assessments import ImportSample, import_sample

    project, version = contract["project_id"], contract["version"]

    def add(**fields):
        import_sample(
            project, version, ImportSample.model_validate(fields), u=u, db=db
        )

    return add


def seed_tts_assessments(db, u, contract):
    """Synthetic TTS samples in two model versions, so baseline/candidate
    comparison has something to show in every demo project.

    All evidence is fabricated for the walkthrough; no real recording is used.
    """
    add = _adder(db, u, contract)
    add(
        id="demo-tts-01",
        scenario="tts",
        title="模拟 · 到站通知播报",
        model="demo-tts",
        version="2026.01",
        locale="zh-CN",
        evidence={
            "reference_text": "包裹已到站，请凭取件码领取。",
            "transcript": "包裹已到站，请凭取件码领取。",
            "transcript_source": "模拟转写",
            "first_audio_ms": 240,
            "synthesis_ms": 900,
            "target_style": "通知播报，平稳清晰",
        },
        duration_ms=2600,
    )
    add(
        id="demo-tts-02",
        scenario="tts",
        title="模拟 · 改期确认播报",
        model="demo-tts",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "reference_text": "已为您改到周日下午。",
            "transcript": "已为您改到周日下午。",
            "transcript_source": "模拟转写",
            "first_audio_ms": 420,
            "synthesis_ms": 1500,
            "target_style": "服务确认，亲切自然",
        },
        duration_ms=2100,
    )


def _seed_assessments(db, u, contract):
    """Synthetic Agent samples for the quality-inspection demo.

    All evidence is fabricated for the walkthrough; no real receipt or
    customer data is involved. Samples reuse the demo's own synthetic lines.
    """
    add = _adder(db, u, contract)
    turns = [
        {"role": "user", "text": "我想查一下订单进度。"},
        {"role": "assistant", "text": "您好，您想了解哪个环节？"},
        {"role": "user", "text": "什么时候才能发货？"},
        {"role": "assistant", "text": "我先为您核对一下发货时间。"},
    ]
    add(
        id="demo-service-01",
        scenario="service",
        title="模拟 · 发货进度多轮追问",
        model="demo-agent",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "turns": turns,
            "expected_escalation": False,
            "escalated": False,
            "expected_intents": ["query-progress"],
            "detected_intents": ["query-progress"],
            "response_ms": 900,
            "handle_ms": 13600,
        },
    )
    add(
        id="demo-qa-01",
        scenario="qa",
        title="模拟 · 退款投诉转接质检",
        model="demo-qa",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "turns": [
                {"role": "user", "text": "退款一直没到账，我想投诉这个问题。"},
                {"role": "assistant", "text": "我帮您转接投诉专员。"},
            ],
            "expected_violations": ["identity-check", "notice"],
            "detected_violations": ["notice"],
            "critical_violations": ["identity-check"],
        },
    )
    add(
        id="demo-coaching-01",
        scenario="coaching",
        title="模拟 · 改期话术陪练",
        model="demo-coach",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "turns": [
                {"role": "user", "text": "预约的回访想改期。"},
                {"role": "assistant", "text": "可以，您想调整到哪天？"},
            ],
            "scenario_brief": "回访改期场景，练习澄清与确认下一步。",
            "feedback": "已澄清改期意图，建议补充确认具体时段。",
            "expected_objectives": ["clarify-intent", "confirm-next-step"],
            "covered_objectives": ["clarify-intent"],
        },
    )


def seed_service_assessments(db, u, contract, *, full):
    """Synthetic service-agent samples for the customer-service demo.

    Conversation-only tenants receive only observable dialogue evidence; the
    receipt-backed resolution sample is added for full-access workspaces.
    """
    add = _adder(db, u, contract)

    add(
        id="demo-cs-service-01",
        scenario="service",
        title="模拟 · 回访改期自助办理",
        model="demo-agent",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "turns": [
                {"role": "user", "text": "预约的回访想改期。"},
                {"role": "assistant", "text": "可以，您想调整到哪天？"},
                {"role": "user", "text": "改到周日下午。"},
                {"role": "assistant", "text": "已为您改到周日下午。"},
            ],
            "expected_escalation": False,
            "escalated": False,
            "expected_intents": ["reschedule"],
            "detected_intents": ["reschedule"],
            "expected_slots": ["日期=周日", "时段=下午"],
            "extracted_slots": ["日期=周日", "时段=下午"],
            "response_ms": 900,
            "handle_ms": 12920,
        },
    )
    add(
        id="demo-cs-service-02",
        scenario="service",
        title="模拟 · 投诉转人工",
        model="demo-agent",
        version="2026.02",
        locale="zh-CN",
        evidence={
            "turns": [
                {"role": "user", "text": "我要投诉，一直没收到回访。"},
                {"role": "assistant", "text": "我帮您转接人工客服，请稍等。"},
            ],
            "expected_escalation": True,
            "escalated": True,
            "expected_intents": ["complaint"],
            "detected_intents": ["complaint"],
            "response_ms": 600,
        },
    )
    if full:
        add(
            id="demo-cs-service-03",
            scenario="service",
            title="模拟 · 进度查询回执确认",
            model="demo-agent",
            version="2026.02",
            locale="zh-CN",
            evidence={
                "turns": [
                    {"role": "user", "text": "帮我查一下服务申请的进度。"},
                    {"role": "assistant", "text": "申请已通过，今天下午会有专人回访。"},
                ],
                "expected_escalation": False,
                "escalated": False,
                "receipt_id": "模拟回执-CS-01",
                "resolved": True,
                "response_ms": 680,
            },
        )
