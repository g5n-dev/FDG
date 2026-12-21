"""Project-scoped call transcripts, speech timing and explicitly authorized recordings."""

import struct
from base64 import b64decode
from binascii import Error as Base64Error
from datetime import UTC, datetime
from hashlib import sha256
from sqlite3 import Connection
from typing import Literal
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from . import voice_evidence
from .cap_alignment import redact
from .core import (
    VISIBLE_RESOURCE,
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    now,
    require,
    uid,
)

router = APIRouter(prefix="/api/voice", tags=["语音客服通话"])
U, DB = Depends(actor), Depends(get_db)
MAX_AUDIO = 8 * 1024 * 1024
MAX_ENCODED = 4 * ((MAX_AUDIO + 2) // 3)
MAX_DURATION = 7_200_000
MISSING = "通话不存在或无权访问。"
BAD_WAV = "请上传完整的 16 位 PCM WAV 录音，单声道或双声道，采样率为 8–48 kHz。"


def init(db: Connection):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_calls(
            sequence INTEGER PRIMARY KEY AUTOINCREMENT,
            tenant TEXT NOT NULL, id TEXT NOT NULL, project_id TEXT NOT NULL,
            contract_version INTEGER NOT NULL, external_id TEXT NOT NULL, title TEXT NOT NULL,
            started_at TEXT NOT NULL, duration_ms INTEGER NOT NULL,
            resolved INTEGER CHECK(resolved IN (0,1)),
            transferred INTEGER CHECK(transferred IN (0,1)), receipt TEXT NOT NULL,
            response_ms INTEGER, silence_ms INTEGER NOT NULL, interruptions INTEGER NOT NULL,
            sample_id TEXT NOT NULL, audio_available INTEGER NOT NULL CHECK(audio_available IN (0,1)),
            segments TEXT NOT NULL, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
            UNIQUE(tenant,id), UNIQUE(tenant,project_id,external_id), UNIQUE(tenant,sample_id),
            FOREIGN KEY(tenant,sample_id) REFERENCES samples(tenant,id)
        );
        CREATE INDEX IF NOT EXISTS voice_call_version ON voice_calls(tenant,project_id,contract_version);
        CREATE INDEX IF NOT EXISTS voice_call_recent ON voice_calls(tenant,project_id,contract_version,started_at DESC,id);
        CREATE TABLE IF NOT EXISTS voice_recordings(
            tenant TEXT NOT NULL, call_id TEXT NOT NULL, authorized INTEGER NOT NULL CHECK(authorized IN (0,1)),
            authorized_by TEXT NOT NULL, authorized_at TEXT NOT NULL, audio BLOB NOT NULL,
            PRIMARY KEY(tenant,call_id),
            FOREIGN KEY(tenant,call_id) REFERENCES voice_calls(tenant,id)
        );
    """)
    voice_evidence.init(db)


class Segment(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    speaker: Literal["customer", "agent"]
    start_ms: int = Field(ge=0, lt=MAX_DURATION)
    end_ms: int = Field(gt=0, le=MAX_DURATION)
    text: str = Field(min_length=1, max_length=4000)


class Call(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)
    project_id: str = Field(min_length=1, max_length=120)
    contract_version: int = Field(ge=1, le=2**63 - 1)
    external_id: str = Field(min_length=1, max_length=120)
    title: str = Field(min_length=1, max_length=120)
    started_at: str = Field(
        max_length=64,
        pattern=r"^\d{4}-\d{2}-\d{2}[Tt ]\d{2}:\d{2}(:\d{2}(\.\d{1,6})?)?(Z|[+-]\d{2}:[0-5]\d)$",
    )
    duration_ms: int = Field(ge=1, le=MAX_DURATION)
    segments: list[Segment] = Field(min_length=1, max_length=1000)
    resolved: bool | None = None
    transferred: bool | None = None
    receipt: str = Field(default="", max_length=500)
    audio_wav: str | None = Field(None, min_length=1, max_length=MAX_ENCODED)
    audio_authorized: bool = False


def _require_fde(u):
    require(u, "fde")
    if u.get("is_agent"):
        raise HTTPException(403, "仅可由本人在授权工作区操作通话。")


def validated_audio(audio_wav: str, authorized: bool, duration_ms: int | None) -> bytes:
    """Validate RIFF sizes and PCM alignment, and retain only canonical PCM, never metadata."""
    if not authorized:
        raise HTTPException(403, "上传录音前请确认已获得授权。")
    if duration_ms is not None and duration_ms > 300_000:
        raise HTTPException(422, "录音时长不能超过 5 分钟。")
    try:
        raw = b64decode(audio_wav, validate=True)
    except (Base64Error, ValueError):
        raise HTTPException(422, "录音须为纯 Base64 编码的 WAV 文件。") from None
    if len(raw) > MAX_AUDIO:
        raise HTTPException(413, "录音不能超过 8 MiB。")
    if len(raw) < 44 or struct.unpack_from("<4sI4s", raw) != (
        b"RIFF",
        len(raw) - 8,
        b"WAVE",
    ):
        raise HTTPException(422, BAD_WAV)
    pos = 12
    fmt = None
    data = None
    chunks = 0
    while pos < len(raw):
        chunks += 1
        if pos + 8 > len(raw) or chunks > 256:
            raise HTTPException(422, BAD_WAV)
        tag, size = struct.unpack_from("<4sI", raw, pos)
        pos += 8
        end = pos + size
        if end + (size % 2) > len(raw):
            raise HTTPException(422, BAD_WAV)
        if tag == b"fmt ":
            if fmt is not None or size < 16:
                raise HTTPException(422, BAD_WAV)
            fmt = struct.unpack_from("<HHIIHH", raw, pos)
            codec, channels, hz, byte_rate, frame_size, bits = fmt
            # WAVE_FORMAT_EXTENSIBLE is valid only when the subtype is PCM.
            if (
                codec == 0xFFFE
                and size >= 40
                and raw[pos + 16 : pos + 20] == b"\x16\x00\x10\x00"
                and raw[pos + 24 : pos + 40]
                == bytes.fromhex("0100000000001000800000aa00389b71")
            ):
                codec = 1
            if (
                codec != 1
                or channels not in (1, 2)
                or bits != 16
                or not 8000 <= hz <= 48000
                or frame_size != channels * 2
                or byte_rate != frame_size * hz
            ):
                raise HTTPException(422, BAD_WAV)
        elif tag == b"data":
            if data is not None or fmt is None or size == 0:
                raise HTTPException(422, BAD_WAV)
            data = memoryview(raw)[pos:end]
        pos = end + (size % 2)
    if fmt is None or data is None:
        raise HTTPException(422, BAD_WAV)
    _, channels, hz, byte_rate, frame_size, bits = fmt
    if len(data) % frame_size or len(data) > 300 * byte_rate:
        raise HTTPException(422, BAD_WAV)
    if (
        duration_ms is not None
        and abs(len(data) * 1000 - byte_rate * duration_ms) > 50 * byte_rate
    ):
        raise HTTPException(422, "录音与通话时长不符，允许的时差为 50 毫秒。")
    header = struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        36 + len(data),
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        hz,
        byte_rate,
        frame_size,
        bits,
        b"data",
        len(data),
    )
    return header + data


def _timeline(body: Call):
    """Measure from intervals, including leading/trailing silence and simultaneous starts."""
    segments = sorted(
        body.segments, key=lambda row: (row.start_ms, row.speaker != "customer")
    )
    if sum(len(s.text) for s in segments) > 80_000:
        raise HTTPException(422, "单次通话的转写总长度不能超过 80,000 字。")
    last: dict[str, Segment] = {}
    first_customer = None
    response = None
    silence = interruptions = covered_until = 0
    for s in segments:
        if not s.start_ms < s.end_ms <= body.duration_ms:
            raise HTTPException(422, "发言的起止时间须按顺序落在通话范围内。")
        if s.speaker in last and s.start_ms < last[s.speaker].end_ms:
            raise HTTPException(422, "同一说话人的发言区间不能重叠。")
        silence = max(silence, s.start_ms - covered_until)
        covered_until = max(covered_until, s.end_ms)
        if s.speaker == "customer":
            if first_customer is None:
                first_customer = s
        elif first_customer is not None:
            if response is None:
                response = max(0, s.start_ms - first_customer.end_ms)
            customer = last["customer"]
            if customer.start_ms < s.start_ms < customer.end_ms:
                interruptions += 1
        last[s.speaker] = s
    if first_customer is None:
        raise HTTPException(422, "转写中至少需要一条客户发言。")
    return (
        segments,
        response,
        max(silence, body.duration_ms - covered_until),
        interruptions,
    )


def _sample(db, tenant, body, call_id, segments, family, created_at):
    sid = uid("voice_")
    chat = []
    turn = cutoff = 0
    for s in segments:
        customer = s["speaker"] == "customer"
        if customer or turn == 0:
            turn += 1
        if customer:
            cutoff = turn
        chat.append(
            {
                "turn": turn,
                "role": "user" if customer else "assistant",
                "text": s["text"],
            }
        )
    # Call outcomes are not booking statuses. Never copy resolution, receipt, audio or
    # external IDs into expert-facing evidence or make the sample eligible for booking.
    meta = {
        "family": family,
        "request_id": call_id,
        "holdout": False,
        "status": "UNKNOWN",
        "eligible": False,
        "complete": True,
        "cutoff": cutoff,
        "source_mode": "io",
        "voice_call_id": call_id,
        "voice_project_id": body.project_id,
        "voice_contract_version": body.contract_version,
        "question": "根据截至当前发言的对话，客户希望解决什么问题？",
        "fields": ["客户诉求"],
        "selection": "targeted",
        "score_source": "voice_import_default",
    }
    # Match the existing dialogue import's routing defaults, without assigning a quality score.
    db.execute(
        """INSERT INTO samples(tenant,id,title,turns,score,uncertainty,tags,chat,outputs,trace,meta,revision,created_at)
                  VALUES(?,?,?,?,80,0.6,?,?,'[]','{}',?,1,?)""",
        (
            tenant,
            sid,
            redact(body.title),
            turn,
            dump(["语音客服"]),
            dump(chat),
            dump(meta),
            created_at,
        ),
    )
    return sid


def detail(db, u, call_id):
    _require_fde(u)
    row = db.execute(
        f"""SELECT id,project_id,contract_version,external_id,title,started_at,duration_ms,
        resolved,transferred,receipt,response_ms,silence_ms,interruptions,sample_id,audio_available,segments
        FROM voice_calls WHERE tenant=:tenant AND id=:id AND {VISIBLE_RESOURCE}""",
        {"tenant": u["tenant"], "id": call_id},
    ).fetchone()
    if not row:
        raise HTTPException(404, MISSING)
    result = dict(row)
    result["segments"] = load(result["segments"], [])
    for key in ("resolved", "transferred", "audio_available"):
        if result[key] is not None:
            result[key] = bool(result[key])
    if u["mode"] == "io" or not voice_evidence.valid_reference(result["receipt"]):
        result.update(resolved=None, receipt="")
    return result


def ingest(db: Connection, u: dict, body: dict | Call) -> dict:
    """Validate both API and programmatic imports inside the caller's transaction."""
    from .replay_metrics import enqueue
    from .voice import get_contract
    from .voice_cycles import record_change
    from .voice_orders import index_original
    from .voice_quality import index_labels

    _require_fde(u)
    if not isinstance(body, Call):
        try:
            body = Call.model_validate(body)
        except ValidationError as error:
            field = ".".join(map(str, error.errors(include_input=False)[0]["loc"]))[
                :100
            ]
            raise HTTPException(422, "请检查通话字段格式。 " + field) from None
    tenant = u["tenant"]
    if u["mode"] == "io" and (body.resolved is not None or body.receipt):
        raise HTTPException(403, "仅会话接入不能录入业务解决结果或回执。")
    if body.resolved is not None or body.receipt:
        voice_evidence.reference(body.receipt)
    if redact(body.external_id) != body.external_id:
        raise HTTPException(422, "通话编号请使用不含个人信息的业务标识。")
    contract = get_contract(db, tenant, body.project_id, body.contract_version)
    try:
        instant = datetime.fromisoformat(body.started_at).astimezone(UTC)
        day = instant.astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
    except (ValueError, OverflowError):
        raise HTTPException(422, "请填写带时区的有效通话开始时间。") from None
    if not str(contract["start_date"]) <= day <= str(contract["end_date"]):
        raise HTTPException(422, "通话开始时间不在合同有效期内（按上海日期计算）。")
    segments, response, silence, interruptions = _timeline(body)
    audio = (
        validated_audio(body.audio_wav, body.audio_authorized, body.duration_ms)
        if body.audio_wav is not None
        else None
    )
    canonical = body.model_dump(exclude={"audio_wav", "audio_authorized", "segments"})
    canonical.update(
        started_at=instant.isoformat(),
        segments=[s.model_dump() for s in segments],
        audio_digest=sha256(audio).hexdigest() if audio else None,
    )
    fingerprint = digest(dump(canonical))
    prior = db.execute(
        """SELECT id,fingerprint FROM voice_calls WHERE tenant=? AND project_id=? AND external_id=?""",
        (tenant, body.project_id, body.external_id),
    ).fetchone()
    if prior:
        result = detail(db, u, prior["id"])
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "该项目的外部通话编号已绑定其他内容。")
        return result
    family = "voice:" + digest(dump([tenant, body.external_id]))
    if db.execute(
        """SELECT 1 FROM samples WHERE tenant=? AND json_extract(meta,'$.holdout')=1
                  AND coalesce(json_extract(meta,'$.family'),id) IN (?,?)""",
        (tenant, family, body.external_id),
    ).fetchone():
        raise HTTPException(404, MISSING)
    call_id = uid("call_")
    created_at = now()
    clean = [s.model_dump() | {"text": redact(s.text)} for s in segments]
    sid = _sample(db, tenant, body, call_id, clean, family, created_at)
    db.execute(
        """INSERT INTO voice_calls(tenant,id,project_id,contract_version,external_id,title,started_at,
        duration_ms,resolved,transferred,receipt,response_ms,silence_ms,interruptions,sample_id,audio_available,
        segments,fingerprint,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            tenant,
            call_id,
            body.project_id,
            body.contract_version,
            body.external_id,
            redact(body.title),
            instant.isoformat(),
            body.duration_ms,
            body.resolved,
            body.transferred,
            body.receipt,
            response,
            silence,
            interruptions,
            sid,
            int(audio is not None),
            dump(clean),
            fingerprint,
            created_at,
        ),
    )
    index_original(db, tenant, body.project_id, call_id, dump(clean), body.receipt)
    if audio is not None:
        stored = db.execute(
            "SELECT * FROM voice_calls WHERE tenant=? AND id=?", (tenant, call_id)
        ).fetchone()
        voice_evidence.index_recording(db, stored, canonical["audio_digest"])
        db.execute(
            "INSERT INTO voice_recordings VALUES(?,?,1,?,?,?)",
            (tenant, call_id, u["id"], created_at, audio),
        )
    audit(
        db,
        u,
        "voice.call.import",
        call_id,
        {"sample_id": sid, "audio": audio is not None, "segments": len(clean)},
    )
    index_labels(db, u, call_id, None)
    record_change(db, tenant, body.project_id, body.contract_version)
    enqueue(db, tenant, call_id)
    return detail(db, u, call_id)


@router.post("/calls")
def create_call(body: Call, u=U, db=DB):
    return ingest(db, u, body)


@router.get("/calls/{call_id}")
def read_call(call_id: str, u=U, db=DB):
    return detail(db, u, call_id)


def recording(db, u, call_id, *, audio: bool):
    """Use the same authorization for playback, recognition and post-inference checks."""
    _require_fde(u)
    columns = "c.duration_ms,a.rowid AS recording_rowid"
    if audio:
        columns += ",a.audio"
    row = db.execute(
        f"""SELECT {columns} FROM voice_calls c JOIN voice_recordings a
        ON a.tenant=c.tenant AND a.call_id=c.id
        WHERE c.tenant=:tenant AND c.id=:id AND c.audio_available=1 AND a.authorized=1
        AND {VISIBLE_RESOURCE}""",
        {"tenant": u["tenant"], "id": call_id},
    ).fetchone()
    if not row:
        raise HTTPException(404, "录音不存在或无权访问。")
    return row


@router.get("/calls/{call_id}/audio")
def audio_call(call_id: str, u=U, db=DB):
    row = recording(db, u, call_id, audio=True)
    return Response(
        content=row["audio"],
        media_type="audio/wav",
        headers={"Cache-Control": "no-store"},
    )
