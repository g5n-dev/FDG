"""Immutable human transcript revisions, separate from original call measurements."""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field

from .assistant_api import once
from .cap_alignment import redact
from .core import VISIBLE_RESOURCE, actor, audit, dump, get_db, load, now, rows
from .voice_calls import MISSING, Segment, _require_fde

router = APIRouter(prefix="/api/voice")
U, DB = Depends(actor), Depends(get_db)
PATH = "/calls/{call_id}/labels"
Tag = Annotated[str, Field(min_length=1, max_length=40)]
Tags = Annotated[list[Tag], Field(max_length=20)]
Turn = Annotated[int, Field(ge=1, le=1000)]


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS voice_labels(
        tenant TEXT NOT NULL, call_id TEXT NOT NULL,
        revision INTEGER NOT NULL CHECK(revision>0),
        segments TEXT NOT NULL, tags TEXT NOT NULL, note TEXT NOT NULL,
        actor TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(tenant,call_id,revision),
        FOREIGN KEY(tenant,call_id) REFERENCES voice_calls(tenant,id)
    );
    CREATE INDEX IF NOT EXISTS voice_label_history
        ON voice_labels(tenant,call_id,revision DESC,actor,created_at);
    """)


class MarkedSegment(Segment):
    turn: Turn
    intent: str = Field(default="", max_length=80)
    tags: Tags = Field(default_factory=list)
    related_turns: list[Turn] = Field(default_factory=list, max_length=32)


class Edit(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    previous: int = Field(ge=0, le=2**31 - 1)
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")
    segments: list[MarkedSegment] = Field(min_length=1, max_length=1000)
    tags: Tags = Field(default_factory=list)
    note: str = Field(default="", max_length=2000)


def _call(db, u, call_id):
    _require_fde(u)
    call = db.execute(
        f"""SELECT duration_ms,created_at FROM voice_calls
            WHERE tenant=:tenant AND id=:call AND {VISIBLE_RESOURCE}""",
        {"tenant": u["tenant"], "call": call_id},
    ).fetchone()
    if call is None:
        raise HTTPException(404, MISSING)
    return call


def _initial(segments):
    # Use the same turn numbering as the linked evidence sample. A greeting
    # before the first customer utterance is a turn of its own.
    turn = 0
    for segment in segments:
        if not turn or segment["speaker"] == "customer":
            turn += 1
        segment.update(turn=turn, intent="", tags=[], related_turns=[])
    return segments


def _read(db, tenant, call_id, call, revision):
    history = rows(
        db,
        """SELECT revision,actor,created_at FROM voice_labels
           WHERE tenant=? AND call_id=? ORDER BY revision DESC""",
        (tenant, call_id),
    )
    history.append(
        {"revision": 0, "actor": "原始转写", "created_at": call["created_at"]}
    )
    current = history[0]["revision"] if revision is None else revision
    if current == 0:
        raw = db.execute(
            "SELECT segments FROM voice_calls WHERE tenant=? AND id=?",
            (tenant, call_id),
        ).fetchone()
        segments, tags, note = _initial(load(raw["segments"])), [], ""
    else:
        row = db.execute(
            """SELECT segments,tags,note FROM voice_labels
               WHERE tenant=? AND call_id=? AND revision=?""",
            (tenant, call_id, current),
        ).fetchone()
        if not row:
            raise HTTPException(404, "找不到该通话的标注版本。")
        segments, tags, note = load(row["segments"]), load(row["tags"]), row["note"]
    return {
        "call_id": call_id,
        "revision": current,
        "segments": segments,
        "tags": tags,
        "note": note,
        "history": history,
    }


def read_labels(db, u, id, revision=None):
    call = _call(db, u, id)
    return _read(db, u["tenant"], id, call, revision)


def _tags(values):
    clean = [redact(tag) for tag in values]
    if len(set(clean)) != len(clean):
        raise HTTPException(422, "同一组标签不能重复。")
    return clean


def _clean_segments(segments, duration):
    if sum(len(s.text) for s in segments) > 80_000:
        raise HTTPException(422, "单次通话的转写总长度不能超过 80,000 字。")
    last_end = {}
    intents = {}
    turn, start = 0, 0
    result = []
    for i, s in enumerate(segments, 1):
        if not start <= s.start_ms < s.end_ms <= duration:
            raise HTTPException(422, f"第 {i} 段时间须按开始时间排序且在通话时长内。")
        if s.start_ms < last_end.get(s.speaker, 0):
            raise HTTPException(422, f"第 {i} 段与同一说话人的上一段重叠。")
        if s.turn not in (turn, turn + 1):
            raise HTTPException(
                422, f"第 {i} 段轮次须从 1 开始，保持本轮或进入下一轮。"
            )
        # Positivity and consecutive turns imply that every smaller turn exists.
        if any(t >= s.turn for t in s.related_turns) or len(
            set(s.related_turns)
        ) != len(s.related_turns):
            raise HTTPException(422, f"第 {i} 段只能关联已出现的更早轮次，且不能重复。")
        if s.intent and intents.setdefault(s.turn, s.intent) != s.intent:
            raise HTTPException(422, f"第 {s.turn} 轮存在不同意图，请统一后保存。")
        last_end[s.speaker] = s.end_ms
        turn, start = s.turn, s.start_ms
        result.append(
            {
                **s.model_dump(),
                "text": redact(s.text),
                "intent": redact(s.intent),
                "tags": _tags(s.tags),
            }
        )
    if "customer" not in last_end:
        raise HTTPException(422, "请保留至少一段客户发言。")
    return result


@router.get(PATH)
def get_labels(
    call_id: str, revision: int | None = Query(None, ge=0, le=2**31 - 1), u=U, db=DB
):
    return read_labels(db, u, call_id, revision)


@router.post(PATH)
def save_labels(call_id: str, body: Edit, u=U, db=DB):
    # Authorize before consulting the receipt. A call can enter a protected
    # family after a successful save, even if the client never saw the result.
    call = _call(db, u, call_id)
    tenant = u["tenant"]
    labels = None

    def save():
        nonlocal labels
        from .replay_metrics import enqueue
        from .voice_quality import index_labels

        previous = db.execute(
            """SELECT coalesce(max(revision),0) FROM voice_labels
               WHERE tenant=? AND call_id=?""",
            (tenant, call_id),
        ).fetchone()[0]
        if previous != body.previous:
            raise HTTPException(409, "标注已有新版本，请重新载入后核对修改。")
        revision = previous + 1
        segments = _clean_segments(body.segments, call["duration_ms"])
        tags = _tags(body.tags)
        db.execute(
            """INSERT INTO voice_labels
               (tenant,call_id,revision,segments,tags,note,actor,created_at)
               VALUES(?,?,?,?,?,?,?,?)""",
            (
                tenant,
                call_id,
                revision,
                dump(segments),
                dump(tags),
                redact(body.note),
                u["id"],
                now(),
            ),
        )
        labels = _read(db, tenant, call_id, call, revision)
        index_labels(db, u, call_id, labels)
        enqueue(db, tenant, call_id, revision)
        audit(
            db,
            u,
            "voice.labels.save",
            call_id,
            {
                "revision": revision,
                "segments": len(segments),
                "turns": segments[-1]["turn"],
            },
        )
        return {"revision": revision}

    receipt = once(
        db,
        {**u, "delegate_id": "voice-labels:" + u["id"]},
        body.operation,
        [call_id, body.model_dump()],
        save,
    )
    return labels or _read(db, tenant, call_id, call, receipt["revision"])
