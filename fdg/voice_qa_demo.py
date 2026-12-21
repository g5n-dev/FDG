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
    return contract
