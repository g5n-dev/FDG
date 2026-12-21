"""Strict importer for pre-cut multi-turn records. It never accepts gold or scores of correctness."""

from typing import Literal
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .cap_alignment import (
    asof,
    check_scope,
    infer_claim,
    parse_time,
    redact,
    reject,
    receipt_identity,
    source_scope,
    unique_receipts,
)


class StrictRecord(BaseModel):
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True
    )


class Message(StrictRecord):
    turn: int = Field(ge=1, le=100000)
    role: Literal["user", "assistant", "event"]
    text: str = Field(min_length=1, max_length=24000)


class Mark(StrictRecord):
    turn: int = Field(ge=1, le=100000)
    field: str = Field(min_length=1, max_length=60)
    actual: str = Field(min_length=1, max_length=2000)
    visible: bool
    stage: str = Field(min_length=1, max_length=80)


class Receipt(StrictRecord):
    request_id: str = Field(default="", min_length=1, max_length=120)
    target_instance_id: str = Field(default="", min_length=1, max_length=120)
    environment: str = Field(default="", min_length=1, max_length=120)
    source_event_id: str | int | None = None
    source_revision: str | int | None = None
    status: Literal["PENDING", "CONFIRMED", "REJECTED"]
    occurred_at: str = Field(min_length=1, max_length=80)
    observed_at: str = Field(min_length=1, max_length=80)


class Trace(StrictRecord):
    checkpoints: list[Mark] = Field(default_factory=list, max_length=1000)
    events: list[Receipt] = Field(default_factory=list, max_length=250)
    rule_id: str = Field(default="", max_length=120)


class Meta(StrictRecord):
    target_instance_id: str = Field(default="", min_length=1, max_length=120)
    environment: str = Field(default="", min_length=1, max_length=120)
    family: str = Field(default="", max_length=120)
    request_id: str = Field(default="", max_length=120)
    cutoff: int = Field(ge=1, le=100000)
    question: str = Field(min_length=1, max_length=500)
    fields: list[str] = Field(min_length=1, max_length=12)
    complete: bool = True
    status: Literal["UNKNOWN", "PENDING", "CONFIRMED", "REJECTED"] = "UNKNOWN"
    observations: list[Mark] = Field(default_factory=list, max_length=1000)
    replied_at: str = Field(default="", max_length=80)
    response_turn: int | None = Field(default=None, ge=1, le=100000)


class Dialogue(StrictRecord):
    id: str = Field(default="", max_length=120)
    title: str = Field(min_length=1, max_length=120)
    tags: list[str] = Field(default_factory=list, max_length=32)
    chat: list[Message] = Field(min_length=1, max_length=5000)
    turns: int | None = Field(default=None, ge=1, le=100000)
    outputs: list[str] = Field(default_factory=list, max_length=2)
    meta: Meta
    trace: Trace = Field(default_factory=Trace)
    # Preserve missing values in both the import fingerprint and review pool.
    # Only an evidenced, revision-bound correction may supply them at dispatch.
    score: float | None = Field(default=None, ge=0, le=100)
    uncertainty: float | None = Field(default=None, ge=0, le=1)


def _clean(item, tenant, io_only, index, target=""):
    check_scope(item, tenant)
    try:
        original = Dialogue.model_validate(
            {
                k: v
                for k, v in item.items()
                if k not in ("tenant_id", "tenantId", "tenant", "租户")
            }
        )
    except ValidationError as error:
        location = ".".join(map(str, error.errors()[0]["loc"]))[:90]
        reject(
            f"第 {index} 条多轮样本的 {location} 不符合规范。禁止导入 expected、金标或保留字段。"
        )
    m, tr = original.meta, original.trace
    rid = m.request_id or original.id
    if not rid:
        reject(f"第 {index} 条需提供 id 或 meta.request_id。")
    if (
        redact(rid) != rid
        or redact(m.family) != m.family
        or any(redact(field) != field for field in m.fields)
    ):
        reject("请求标识、同源族及字段名不得包含可识别的个人信息。")
    if io_only and (
        tr.checkpoints
        or tr.events
        or tr.rule_id
        or m.status != "UNKNOWN"
        or any(x.role == "event" for x in original.chat)
    ):
        reject("仅会话数据不能导入内部状态、事件或回执，请先移除隐藏信息。")
    if any(
        not 1 <= len(f) <= 60 or f in {"__proto__", "constructor", "prototype"}
        for f in m.fields
    ) or len(set(m.fields)) != len(m.fields):
        reject("标注字段必须是唯一且有效的名称。")
    if any(not 1 <= len(t) <= 50 for t in original.tags):
        reject("标签长度为 1 到 50 个字符。")
    if len(original.outputs) not in (0, 2) or any(
        not v or len(v) > 8000 for v in original.outputs
    ):
        reject("盲评候选需留空或提供两个有效的输出。")
    chat = [x.model_dump() | {"text": redact(x.text)} for x in original.chat]
    user_turns = {x.turn for x in original.chat if x.role == "user"}
    if m.cutoff not in user_turns or any(
        a.turn > b.turn for a, b in zip(original.chat, original.chat[1:])
    ):
        reject("请按轮次排序，并确保截止轮包含用户输入。")
    if original.turns is not None and original.turns < chat[-1]["turn"]:
        reject("总轮次小于记录中的最大轮次。")
    if any(
        x.role == "assistant"
        and any(y.turn == x.turn and y.role == "user" for y in original.chat[i + 1 :])
        for i, x in enumerate(original.chat)
        if x.turn == m.cutoff
    ):
        reject("同轮次的用户输入不能排在回复之后。")
    replies = {x["turn"]: x["text"] for x in chat if x["role"] == "assistant"}
    reply_turn = m.response_turn or m.cutoff
    if reply_turn < m.cutoff or (m.response_turn and m.response_turn not in replies):
        reject("目标回复须为截止轮或以后可定位的客服消息。")
    cleaned, seen = [[], []], set()
    for i, marks in enumerate((m.observations, tr.checkpoints)):
        for point in marks:
            key = (point.turn, point.stage, point.field)
            if (
                key in seen
                or point.field not in m.fields
                or point.turn < m.cutoff
                or point.turn > chat[-1]["turn"]
            ):
                reject(
                    "检查点应绑定目标字段及截止轮以后的有效轮次，同阶段字段不得重复。"
                )
            if point.visible != (i == 0) or (
                point.visible and point.turn not in replies
            ):
                reject(
                    "可见观测只引用真实回复轮，内部检查点只能置于 trace 且 visible 为 false。"
                )
            seen.add(key)
            cleaned[i].append(
                point.model_dump()
                | {"actual": redact(point.actual), "stage": redact(point.stage)}
            )
    scope = source_scope(item["meta"], rid, target)
    events = list(
        unique_receipts(
            {
                **e.model_dump(include={"status", "occurred_at", "observed_at"}),
                **receipt_identity(
                    e.model_dump(exclude_unset=True), scope, rid, target
                ),
                "source_ref": f"row:{index}/events:{n}",
            }
            for n, e in enumerate(tr.events, 1)
        )
    )
    parse_time(m.replied_at)
    state, quality, reason = asof(events, m.replied_at)
    if m.status != "UNKNOWN" and state != m.status:
        reject("声明的业务状态与回复时可见回执不匹配。仅有对话请使用 UNKNOWN。")
    reply = replies.get(reply_turn, "")
    claim = infer_claim(reply, "")
    eligible = m.complete and state is not None and claim is not None and not io_only
    trace = (
        {}
        if io_only
        else {
            "checkpoints": cleaned[1],
            "events": events,
            "rule_id": redact(tr.rule_id),
        }
    )
    meta = {
        **scope,
        "question": redact(m.question),
        "fields": m.fields,
        "complete": m.complete,
        "family": redact(m.family or rid),
        "cutoff": m.cutoff,
        "turn_id": reply_turn,
        "response_turn": reply_turn,
        "observations": cleaned[0],
        "replied_at": m.replied_at,
    }
    return {
        "request_id": redact(rid),
        "reply": reply,
        "replied_at": m.replied_at,
        "status": state,
        "quality": quality,
        "reason": reason,
        "claim": claim,
        "eligible": eligible,
        "false_claim": bool(claim and state != "CONFIRMED") if eligible else None,
        "dialogue": {
            "chat": chat,
            "turns": original.turns or chat[-1]["turn"],
            "outputs": [redact(v) for v in original.outputs],
            "title": redact(original.title),
            "tags": [redact(v) for v in original.tags],
            "score": original.score,
            "uncertainty": original.uncertainty,
            "trace": trace,
            "meta": meta,
        },
    }


def dialogue_cases(records, tenant, io_only, *, target=""):
    result = []
    ids = set()
    domains = set()
    for i, record in enumerate(records, 1):
        row = _clean(record, tenant, io_only, i, target)
        domains.add(row["dialogue"]["meta"].get("environment", ""))
        if len(domains) != 1:
            reject("多轮样本的来源环境不一致，请分批导入。")
        if row["request_id"] in ids:
            reject("同批多轮样本的请求 ID 重复，请分批导入不同版本。")
        ids.add(row["request_id"])
        result.append(row)
    return result
