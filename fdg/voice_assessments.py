"""Tenant-scoped offline evaluation for synthesized speech and Agent evidence."""

import json
import wave
from datetime import date, timedelta
from hashlib import sha256
from io import BytesIO
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from . import assessment_ops
from .cap_alignment import redact
from .core import actor, audit, digest, dump, get_db, load, now
from .voice_calls import MAX_DURATION, MAX_ENCODED, _require_fde, validated_audio

PATH = "/api/voice/projects/{project_id}/contracts/{version}/assessments"
SAMPLE = "/samples/{sample_id}"
TAU_VOICE = "/benchmarks/tau-voice"
router = APIRouter(prefix=PATH, tags=["TTS 与 Agent 评测"])
U, DB = Depends(actor), Depends(get_db)
Scenario = Literal["tts", "service", "qa", "coaching"]
CreatedDay = Annotated[
    str | None,
    Query(
        pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$",
        description="入库日期（UTC，YYYY-MM-DD，含当日）",
    ),
]
MISSING = "找不到本合同版本的评测样本。"


def init(db):
    # Like every other voice table, ownership of a contract version is a logical
    # (tenant, project_id, contract_version) column, not a foreign key on
    # voice_contracts. Access is scoped through get_contract() at the route.
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_assessment_samples(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            id TEXT NOT NULL, scenario TEXT NOT NULL, payload TEXT NOT NULL,
            audio BLOB, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,id)
        );
        CREATE INDEX IF NOT EXISTS voice_assessment_sample_list
            ON voice_assessment_samples(tenant,project_id,contract_version,scenario,created_at DESC,id);
        CREATE INDEX IF NOT EXISTS voice_assessment_sample_selection
            ON voice_assessment_samples(
                tenant,project_id,contract_version,scenario,
                json_extract(payload,'$.model'),json_extract(payload,'$.version'),created_at DESC
            );
        CREATE TABLE IF NOT EXISTS voice_assessment_annotations(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            sample_id TEXT NOT NULL, reviewer TEXT NOT NULL, revision INTEGER NOT NULL,
            payload TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,sample_id,reviewer,revision),
            FOREIGN KEY(tenant,project_id,contract_version,sample_id)
                REFERENCES voice_assessment_samples(tenant,project_id,contract_version,id)
        );
        CREATE TABLE IF NOT EXISTS voice_assessment_benchmarks(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            id TEXT NOT NULL, name TEXT NOT NULL, fingerprint TEXT NOT NULL,
            report TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,id),
            FOREIGN KEY(tenant,project_id,contract_version)
                REFERENCES voice_contracts(tenant,project_id,version)
        );
    """)


class Strict(BaseModel):
    model_config = ConfigDict(
        strict=True, extra="forbid", str_strip_whitespace=True, allow_inf_nan=False
    )


class SampleDataset(Strict):
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    case_namespace: str | None = Field(
        None, pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}$"
    )

    @field_validator("name", "version")
    @classmethod
    def valid_text(cls, value: str) -> str:
        value.encode("utf-8")
        return value


class SampleCollection(Strict):
    dataset: SampleDataset
    case_id: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}$")

    @field_validator("case_id")
    @classmethod
    def explicit_key(cls, value: str) -> str:
        if value.startswith("legacy:"):
            raise ValueError("任务键不能使用系统保留的 legacy: 前缀。")
        return value


class ImportSample(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,119}$")
    scenario: Scenario
    title: str = Field(min_length=1, max_length=120)
    model: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)
    locale: str = Field(
        min_length=2, max_length=35, pattern=r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$"
    )
    evidence: dict = Field(default_factory=dict, max_length=40)
    duration_ms: int | None = Field(None, ge=1, le=MAX_DURATION)
    audio_b64: str | None = Field(None, min_length=1, max_length=MAX_ENCODED)
    audio_authorized: bool = False
    # Reuse an authorized call recording instead of uploading audio. The sample
    # inherits the call's visibility, so a later holdout revokes this audio too.
    source_call_id: str | None = Field(None, min_length=1, max_length=120)
    collection: SampleCollection | None = None

    @model_validator(mode="after")
    def one_audio_source(self):
        if self.source_call_id is not None and self.audio_b64 is not None:
            raise ValueError("通话录音与上传音频只能选择其一。")
        if self.source_call_id is not None and self.audio_authorized is not True:
            raise ValueError("复用通话录音前请确认已获得授权。")
        return self


class Tag(Strict):
    key: str = Field(min_length=1, max_length=64)
    start_ms: int | None = Field(None, ge=0, le=MAX_DURATION)
    end_ms: int | None = Field(None, gt=0, le=MAX_DURATION)
    turn: int | None = Field(None, ge=1)
    related_turn: int | None = Field(None, ge=1)
    note: str = Field(default="", max_length=1000)


class Annotation(Strict):
    previous: int = Field(ge=0, lt=2**31 - 1)
    ratings: dict[str, int] = Field(default_factory=dict, max_length=30)
    tags: list[Tag] = Field(default_factory=list, max_length=80)
    note: str = Field(default="", max_length=2000)

    @model_validator(mode="after")
    def nonempty(self):
        if not (self.ratings or self.tags or self.note):
            raise ValueError("请至少填写一项评分、标签或说明。")
        return self


class BatchImport(Strict):
    operation: str = Field(pattern=r"^[0-9A-Za-z_-]{8,120}$")
    samples: list[ImportSample] = Field(min_length=1, max_length=200)

    @model_validator(mode="after")
    def unique_ids(self):
        ids = [item.id for item in self.samples]
        if len(set(ids)) != len(ids):
            raise ValueError("同一批次内样本编号不能重复。")
        if (
            sum(
                item.audio_b64 is not None or item.source_call_id is not None
                for item in self.samples
            )
            > 1
        ):
            raise ValueError("批量导入每批最多附带一条音频，请拆分批次。")
        return self


def _scope(db, u, project_id, version):
    from .voice import get_contract

    _require_fde(u)
    get_contract(db, u["tenant"], project_id, version)
    return u["tenant"], project_id, version


def _restricted_keys(scenario):
    return {
        key
        for key, spec in assessment_ops.SCENARIOS[scenario]["evidence"].items()
        if spec.get("restricted")
    }


def _sample_dict(row, u):
    sample = load(row["payload"])
    if u["mode"] == "io":
        fields = assessment_ops.SCENARIOS[sample["scenario"]]["evidence"]
        sample["evidence"] = {
            key: value
            for key, value in sample["evidence"].items()
            if key in fields and not fields[key].get("restricted")
        }
    sample["created_at"] = row["created_at"]
    return sample


def _sample(db, u, key):
    row = db.execute(
        """SELECT payload,created_at FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()
    if not row:
        raise HTTPException(404, MISSING)
    return _sample_dict(row, u)


# The latest revision for each reviewer is selected independently of time and request order.
_LATEST = """
    SELECT a.sample_id,a.reviewer,a.revision,a.payload,a.created_at
    FROM voice_assessment_annotations a
    WHERE a.tenant=? AND a.project_id=? AND a.contract_version=?
      AND a.revision=(
          SELECT max(newer.revision) FROM voice_assessment_annotations newer
          WHERE newer.tenant=a.tenant AND newer.project_id=a.project_id
            AND newer.contract_version=a.contract_version AND newer.sample_id=a.sample_id
            AND newer.reviewer=a.reviewer
      )
"""


def _annotation(row):
    return {
        **load(row["payload"]),
        "revision": row["revision"],
        "reviewer": row["reviewer"],
        "created_at": row["created_at"],
    }


def _detail(db, u, key, sample, revision=None):
    current = [
        _annotation(row) for row in db.execute(_LATEST + " AND a.sample_id=?", key)
    ]
    mine = next((row for row in current if row["reviewer"] == u["id"]), None)
    if revision is not None and (mine is None or mine["revision"] != revision):
        old = db.execute(
            """SELECT reviewer,revision,payload,created_at FROM voice_assessment_annotations
               WHERE tenant=? AND project_id=? AND contract_version=? AND sample_id=?
                 AND reviewer=? AND revision=?""",
            (*key, u["id"], revision),
        ).fetchone()
        if not old:
            raise HTTPException(404, "找不到该标注版本。")
        mine = _annotation(old)
    return {
        "sample": {**sample, "review_count": len(current)},
        "annotation": mine,
        "interruptions": assessment_ops.interruption_events(sample),
        "metrics": assessment_ops.evaluate(
            sample, current, include_restricted=u["mode"] != "io"
        ),
    }


@router.get("/catalog")
def catalog(project_id: str, version: int, u=U, db=DB):
    _scope(db, u, project_id, version)
    scenarios = assessment_ops.SCENARIOS
    if u["mode"] == "io":
        scenarios = {
            name: {
                **spec,
                "evidence": {
                    key: item
                    for key, item in spec["evidence"].items()
                    if not item.get("restricted")
                },
            }
            for name, spec in scenarios.items()
        }
    return {
        "scenarios": scenarios,
        "benchmarks": {"tau-voice": "τ-Voice 端到端"} if u["mode"] == "full" else {},
        "operators": assessment_ops.operator_catalog(
            include_restricted=u["mode"] != "io"
        ),
    }


@router.get("/samples")
def samples(
    project_id: str,
    version: int,
    scenario: Scenario,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    q: str = Query("", max_length=120),
    model: str = Query("", max_length=100),
    mine: bool = False,
    pending: bool = False,
    created_from: CreatedDay = None,
    created_to: CreatedDay = None,
    u=U,
    db=DB,
):
    args = (*_scope(db, u, project_id, version), scenario)
    if mine and pending:
        raise HTTPException(422, "本人已标注和本人待标注不能同时筛选。")
    try:
        start = date.fromisoformat(created_from) if created_from is not None else None
        end = date.fromisoformat(created_to) if created_to is not None else None
    except ValueError:
        raise HTTPException(422, "请填写有效的 UTC 入库日期。") from None
    if start and end and start > end:
        raise HTTPException(422, "入库开始日不能晚于结束日。")
    where = (
        "WHERE s.tenant=? AND s.project_id=? AND s.contract_version=? AND s.scenario=?"
    )
    # now() stores UTC ISO timestamps. Compare indexed values directly and
    # exclude the next date to retain every fractional second of the last day.
    if start:
        where += " AND s.created_at>=?"
        args += (start.isoformat(),)
    if end and end < date.max:
        where += " AND s.created_at<?"
        args += ((end + timedelta(days=1)).isoformat(),)
    if q:
        where += " AND (s.id LIKE ? ESCAPE '\\' OR json_extract(s.payload,'$.title') LIKE ? ESCAPE '\\')"
        pattern = (
            "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        )
        args += (pattern, pattern)
    if model:
        where += " AND json_extract(s.payload,'$.model')=?"
        args += (model,)
    if mine or pending:
        predicate = "NOT EXISTS" if pending else "EXISTS"
        where += f""" AND {predicate} (SELECT 1 FROM voice_assessment_annotations m
            WHERE m.tenant=s.tenant AND m.project_id=s.project_id
              AND m.contract_version=s.contract_version AND m.sample_id=s.id
              AND m.reviewer=?)"""
        args += (u["id"],)
    total = db.execute(
        "SELECT count(*) FROM voice_assessment_samples s " + where, args
    ).fetchone()[0]
    page = db.execute(
        """SELECT s.payload,s.created_at,
            (SELECT count(DISTINCT a.reviewer) FROM voice_assessment_annotations a
             WHERE a.tenant=s.tenant AND a.project_id=s.project_id
               AND a.contract_version=s.contract_version AND a.sample_id=s.id) AS review_count,
            (SELECT max(m.revision) FROM voice_assessment_annotations m
             WHERE m.tenant=s.tenant AND m.project_id=s.project_id
               AND m.contract_version=s.contract_version AND m.sample_id=s.id
               AND m.reviewer=?) AS my_revision
           FROM voice_assessment_samples s """
        + where
        + " ORDER BY s.created_at DESC,s.id LIMIT ? OFFSET ?",
        (u["id"], *args, limit, offset),
    )
    return {
        "total": total,
        "items": [
            {
                **_sample_dict(row, u),
                "review_count": row["review_count"],
                "my_revision": row["my_revision"],
            }
            for row in page
        ],
    }


def _import_audio(db, u, body):
    if body.source_call_id is not None:
        # Same authorization as playback/transcription of a call: the FDE must
        # be present, the recording must be authorized, and the call's sample
        # family must not be under holdout. Re-checked on every audio read.
        from .voice_calls import recording

        row = recording(db, u, body.source_call_id, audio=True)
        audio = bytes(row["audio"])
        with wave.open(BytesIO(audio), "rb") as wav:
            measured_ms = max(1, round(wav.getnframes() * 1000 / wav.getframerate()))
        return audio, measured_ms
    if body.audio_b64 is None:
        return None, body.duration_ms
    audio = validated_audio(body.audio_b64, body.audio_authorized, body.duration_ms)
    with wave.open(BytesIO(audio), "rb") as wav:
        measured_ms = max(1, round(wav.getnframes() * 1000 / wav.getframerate()))
    return audio, measured_ms


def _redact_evidence(value):
    """Mask phone numbers and emails anywhere in the evidence tree.

    Matches the call-import privacy baseline: identifiers stay usable for
    evaluation while personal contact details never persist or echo back.
    """
    if isinstance(value, str):
        return redact(value)
    if isinstance(value, list):
        return [_redact_evidence(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_evidence(item) for key, item in value.items()}
    return value


def _prepare_sample(db, u, scope, body):
    """Validate one import and return its canonical payload, or raise."""
    if u["mode"] == "io" and _restricted_keys(body.scenario).intersection(
        body.evidence
    ):
        raise HTTPException(403, "仅会话接入不能录入内部轨迹或业务结果。")
    try:
        assessment_ops.validate_evidence(body.scenario, body.evidence)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    # Canonical evidence key order makes re-import independent of JSON object order.
    evidence = json.dumps(
        _redact_evidence(body.evidence),
        ensure_ascii=False,
        sort_keys=True,
        allow_nan=False,
    )
    try:
        evidence_size = len(evidence.encode("utf-8"))
    except UnicodeError:
        raise HTTPException(422, "证据含无效字符。") from None
    if evidence_size > assessment_ops.MAX_EVIDENCE_BYTES:
        raise HTTPException(422, "证据不能超过 192 KiB。")
    audio, duration_ms = _import_audio(db, u, body)
    if duration_ms is not None and any(
        turn.get("end_ms", 0) > duration_ms for turn in body.evidence.get("turns", [])
    ):
        raise HTTPException(422, "对话轮次的结束时间须位于样本时长内。")
    sample = body.model_dump(
        exclude={
            "audio_b64",
            "audio_authorized",
            "evidence",
            "duration_ms",
            "source_call_id",
            "collection",
        }
    )
    if body.collection is not None:
        sample["collection"] = body.collection.model_dump(exclude_none=True)
    sample.update(
        title=redact(body.title),
        evidence=json.loads(evidence),
        duration_ms=duration_ms,
        audio_available=audio is not None,
        rubric_version=assessment_ops.SCENARIOS[body.scenario]["version"],
    )
    if body.source_call_id is not None:
        sample["source_call_id"] = body.source_call_id
    fingerprint = digest(dump([sample, sha256(audio).hexdigest() if audio else None]))
    return sample, audio, fingerprint


def _store_sample(db, u, scope, project_id, version, body, sample, audio, fingerprint):
    key = (*scope, body.id)
    prior = db.execute(
        """SELECT fingerprint FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "该样本编号已使用。请使用新编号导入另一份证据。")
        return _detail(db, u, key, _sample(db, u, key))["sample"], False
    created_at = now()
    db.execute(
        """INSERT INTO voice_assessment_samples
           (tenant,project_id,contract_version,id,scenario,payload,audio,fingerprint,created_at)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (*key, body.scenario, dump(sample), audio, fingerprint, created_at),
    )
    audit(
        db,
        u,
        "voice.assessment.import",
        body.id,
        {
            "project_id": project_id,
            "contract_version": version,
            "scenario": body.scenario,
            "rubric_version": sample["rubric_version"],
            "audio_authorized": bool(audio),
        },
    )
    return {**sample, "created_at": created_at, "review_count": 0}, True


@router.post("/samples")
def import_sample(project_id: str, version: int, body: ImportSample, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
    sample, audio, fingerprint = _prepare_sample(db, u, scope, body)
    stored, created = _store_sample(
        db, u, scope, project_id, version, body, sample, audio, fingerprint
    )
    if created:
        from .delivery_work import resume_voice

        resume_voice(db, *scope)
    return stored


@router.post("/samples/batch")
def import_batch(project_id: str, version: int, body: BatchImport, u=U, db=DB):
    """Import a regression batch atomically, with per-item error reporting.

    Validation runs for every item first; any invalid item rejects the whole
    batch with its index and reason, so a partial batch never lands. Identical
    re-submission of the same operation returns the original receipt.
    """
    from .assistant_api import once

    scope = _scope(db, u, project_id, version)
    prepared = []
    errors = []
    for index, item in enumerate(body.samples):
        try:
            prepared.append(_prepare_sample(db, u, scope, item))
        except HTTPException as error:
            errors.append({"index": index, "id": item.id, "detail": error.detail})
    if errors:
        raise HTTPException(
            422, {"message": "批次未导入，请修正以下样本。", "errors": errors}
        )

    def run():
        items, created = [], 0
        for item, (sample, audio, fingerprint) in zip(body.samples, prepared):
            stored, is_new = _store_sample(
                db, u, scope, project_id, version, item, sample, audio, fingerprint
            )
            created += is_new
            items.append({"id": item.id, "created": is_new, "sample": stored})
        audit(
            db,
            u,
            "voice.assessment.batch",
            body.operation,
            {
                "project_id": project_id,
                "contract_version": version,
                "total": len(items),
                "created": created,
            },
        )
        if created:
            from .delivery_work import resume_voice

            resume_voice(db, *scope)
        return {
            "operation": body.operation,
            "total": len(items),
            "created": created,
            "items": items,
        }

    request_payload = body.model_dump()
    for item in request_payload["samples"]:
        # Omit the new optional field in pre-existing batch operation bindings.
        if item["collection"] is None:
            del item["collection"]
    return once(
        db,
        {**u, "delegate_id": "voice-assessments:" + u["id"]},
        body.operation,
        [project_id, version, request_payload],
        run,
    )


@router.get(SAMPLE)
def sample_detail(
    project_id: str,
    version: int,
    sample_id: str,
    revision: int | None = Query(None, ge=1, lt=2**31),
    u=U,
    db=DB,
):
    key = (*_scope(db, u, project_id, version), sample_id)
    return _detail(db, u, key, _sample(db, u, key), revision)


@router.get(SAMPLE + "/audio")
def audio(project_id: str, version: int, sample_id: str, u=U, db=DB):
    key = (*_scope(db, u, project_id, version), sample_id)
    row = db.execute(
        """SELECT payload,audio FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()
    if not row or row["audio"] is None:
        raise HTTPException(404, "没有可播放的授权音频。")
    # A sample built from a call inherits that call's visibility. If the call
    # later enters a protected holdout family, its audio leaves with it.
    source = load(row["payload"], {}).get("source_call_id")
    if source:
        from .voice_calls import recording

        recording(db, u, source, audio=True)
    return Response(
        row["audio"], media_type="audio/wav", headers={"Cache-Control": "no-store"}
    )


def _check_annotation(body, sample):
    spec = assessment_ops.SCENARIOS[sample["scenario"]]
    if any(
        key not in spec["ratings"] or not 1 <= value <= 5
        for key, value in body.ratings.items()
    ):
        raise HTTPException(422, "评分项须来自当前量表，每项为 1–5 的整数。")
    turns = sample["evidence"].get("turns", [])
    intent_turns = set()
    for tag in body.tags:
        if tag.key not in spec["tags"]:
            raise HTTPException(422, "标签须来自当前量表。")
        start, end = tag.start_ms, tag.end_ms
        if start is not None or end is not None:
            duration = sample["duration_ms"]
            if (
                duration is None
                or start is None
                or end is None
                or not start < end <= duration
            ):
                raise HTTPException(422, "请在已知音频时长内填写有效的起止时间。")
        if any(
            turn is not None and turn > len(turns)
            for turn in (tag.turn, tag.related_turn)
        ):
            raise HTTPException(422, "证据轮次不在导入的对话内。")
        if tag.related_turn is not None and (
            tag.turn is None or tag.related_turn == tag.turn
        ):
            raise HTTPException(422, "关联轮次须与主轮次同时填写，且两个轮次须不同。")
        if tag.key.startswith(assessment_ops.INTENT_TAG_PREFIX):
            if (
                tag.turn is None
                or turns[tag.turn - 1]["role"] not in assessment_ops.SPEAKER_ROLES
            ):
                raise HTTPException(422, "标注打断意图时须绑定发起打断的发言轮次。")
            if tag.turn in intent_turns:
                raise HTTPException(422, f"第 {tag.turn} 轮只能标注一个主要打断意图。")
            intent_turns.add(tag.turn)


@router.post(SAMPLE + "/annotations")
def save_annotation(
    project_id: str, version: int, sample_id: str, body: Annotation, u=U, db=DB
):
    key = (*_scope(db, u, project_id, version), sample_id)
    sample = _sample(db, u, key)
    _check_annotation(body, sample)
    payload = body.model_dump(exclude={"previous"}, exclude_none=True)
    payload["note"] = redact(payload.get("note", ""))
    for tag in payload.get("tags", []):
        if tag.get("note"):
            tag["note"] = redact(tag["note"])
    prior = db.execute(
        """SELECT revision,payload FROM voice_assessment_annotations
           WHERE tenant=? AND project_id=? AND contract_version=? AND sample_id=? AND reviewer=?
           ORDER BY revision DESC LIMIT 1""",
        (*key, u["id"]),
    ).fetchone()
    previous = prior["revision"] if prior else 0
    if previous != body.previous:
        # Idempotent replay: the submitted content already exists as a later
        # revision (any distance), so return it instead of reporting a conflict.
        if previous > body.previous:
            match = db.execute(
                """SELECT revision FROM voice_assessment_annotations
                   WHERE tenant=? AND project_id=? AND contract_version=? AND sample_id=?
                     AND reviewer=? AND revision>? AND payload=?""",
                (*key, u["id"], body.previous, dump(payload)),
            ).fetchone()
            if match:
                return _detail(db, u, key, sample)
        raise HTTPException(
            409,
            {
                "message": "你的标注已有新版本。请核对最新内容后基于它重新提交。",
                "latest_revision": previous,
                "latest": load(prior["payload"]) if prior else None,
            },
        )
    db.execute(
        """INSERT INTO voice_assessment_annotations
           (tenant,project_id,contract_version,sample_id,reviewer,revision,payload,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (*key, u["id"], previous + 1, dump(payload), now()),
    )
    audit(
        db,
        u,
        "voice.assessment.annotate",
        sample_id,
        {
            "project_id": project_id,
            "contract_version": version,
            "revision": previous + 1,
            "rubric_version": sample["rubric_version"],
            "ratings": len(body.ratings),
            "tags": len(body.tags),
        },
    )
    return _detail(db, u, key, sample)


def _report_rows(db, u, scope, scenario, include_restricted):
    current: dict[str, list[dict]] = {}
    for row in db.execute(
        _LATEST
        + """ AND a.sample_id IN (
          SELECT id FROM voice_assessment_samples
          WHERE tenant=? AND project_id=? AND contract_version=? AND scenario=?)""",
        (*scope, *scope, scenario),
    ):
        current.setdefault(row["sample_id"], []).append(_annotation(row))
    rows = []
    for row in db.execute(
        """SELECT payload,created_at FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND scenario=?
           ORDER BY id""",
        (*scope, scenario),
    ):
        sample = _sample_dict(row, u)
        annotations = current.get(sample["id"], [])
        metrics = assessment_ops.evaluate(
            sample, annotations, include_restricted=include_restricted
        )
        # Cohort operators read evidence (task clusters, repeated attempts)
        # during summarization; the response itself only carries summaries.
        rows.append({"sample": sample, "annotations": annotations, "metrics": metrics})
    return rows


def _report_manifest(rows):
    """Sample inventory for reproducibility: ids, model slices and rubric pins.

    A report must state which samples and which rubric versions it covers, so
    a later reader can tell a quality change from a cohort or rubric change.
    """
    return {
        "generated_at": now(),
        "samples": [
            {
                "id": row["sample"]["id"],
                "model": row["sample"]["model"],
                "version": row["sample"]["version"],
                "locale": row["sample"]["locale"],
                "rubric_version": row["sample"]["rubric_version"],
                "reviewers": len(row["annotations"]),
            }
            for row in rows
        ],
        "rubric_versions": sorted({row["sample"]["rubric_version"] for row in rows}),
    }


@router.get("/report")
def report(
    project_id: str,
    version: int,
    scenario: Scenario,
    include_manifest: bool = False,
    u=U,
    db=DB,
):
    scope = _scope(db, u, project_id, version)
    include_restricted = u["mode"] != "io"
    rows = _report_rows(db, u, scope, scenario, include_restricted)
    summary = assessment_ops.summarize(
        rows, scenario, include_restricted=include_restricted
    )
    # The stable aggregate is also consumed independently of the workspace.
    # Sample ids and the export timestamp belong only to the detailed report.
    manifest = _report_manifest(rows) if include_manifest else {}
    for row in rows:
        del row["sample"]["evidence"]
    return {
        "project_id": project_id,
        "contract_version": version,
        "scenario": scenario,
        "rubric_version": assessment_ops.SCENARIOS[scenario]["version"],
        **manifest,
        **summary,
    }


@router.get("/compare")
def compare(
    project_id: str,
    version: int,
    scenario: Scenario,
    left_model: str = Query(min_length=1, max_length=100),
    left_version: str = Query(min_length=1, max_length=100),
    right_model: str = Query(min_length=1, max_length=100),
    right_version: str = Query(min_length=1, max_length=100),
    locale: str = Query("", max_length=35),
    u=U,
    db=DB,
):
    """Baseline vs candidate on the same scenario, with shared-input overlap.

    Sample ids are unique per contract version, so the same test input imported
    for two models carries different ids. Pairing therefore uses an explicit
    input_key when present and falls back to the sample id. The report lists
    common inputs first and keeps each side's exclusive inputs separate,
    following the project's comparison principle: never let a coverage change
    masquerade as a quality change.
    """
    scope = _scope(db, u, project_id, version)
    include_restricted = u["mode"] != "io"
    rows = _report_rows(db, u, scope, scenario, include_restricted)

    def key(row):
        return row["sample"]["evidence"].get("input_key") or row["sample"]["id"]

    def selected(model, model_version):
        return [
            row
            for row in rows
            if row["sample"]["model"] == model
            and row["sample"]["version"] == model_version
            and (not locale or row["sample"]["locale"] == locale)
        ]

    def side(model, model_version, subset):
        return {
            "model": model,
            "version": model_version,
            **assessment_ops.summarize(
                subset,
                scenario,
                include_restricted=include_restricted,
            ),
        }

    left = selected(left_model, left_version)
    right = selected(right_model, right_version)
    left_keys = {key(row) for row in left}
    right_keys = {key(row) for row in right}
    common = sorted(left_keys & right_keys)
    return {
        "project_id": project_id,
        "contract_version": version,
        "scenario": scenario,
        "locale": locale or None,
        "rubric_version": assessment_ops.SCENARIOS[scenario]["version"],
        "generated_at": now(),
        "left": side(left_model, left_version, left),
        "right": side(right_model, right_version, right),
        "paired": assessment_ops.paired_metrics(left, right),
        "overlap": {
            "common": len(common),
            "common_keys": common,
            "only_left": sorted(left_keys - right_keys),
            "only_right": sorted(right_keys - left_keys),
        },
    }


class BenchmarkImport(Strict):
    id: str = Field(pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_-]{0,119}$")
    name: str = Field(min_length=1, max_length=100)
    results: list[dict] = Field(default_factory=list, max_length=64)
    trajectories: list[dict] = Field(default_factory=list, max_length=1000)


def _benchmark_scope(db, u, project_id, version):
    scope = _scope(db, u, project_id, version)
    if u["mode"] != "full":
        raise HTTPException(403, "任务回执和全双工轨迹评测需要完整接入权限。")
    return scope


@router.get(TAU_VOICE)
def list_benchmarks(project_id: str, version: int, u=U, db=DB):
    scope = _benchmark_scope(db, u, project_id, version)
    rows = db.execute(
        """SELECT id,name,created_at FROM voice_assessment_benchmarks
           WHERE tenant=? AND project_id=? AND contract_version=?
           ORDER BY created_at DESC,id""",
        scope,
    )
    return {"items": [dict(row) for row in rows]}


def _benchmark_row(db, key):
    return db.execute(
        """SELECT id,name,created_at,report,fingerprint FROM voice_assessment_benchmarks
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()


def _benchmark_detail(row):
    return {
        "id": row["id"],
        "name": row["name"],
        "created_at": row["created_at"],
        "report": load(row["report"]),
    }


@router.get(TAU_VOICE + "/{run_id}")
def read_benchmark(project_id: str, version: int, run_id: str, u=U, db=DB):
    scope = _benchmark_scope(db, u, project_id, version)
    row = _benchmark_row(db, (*scope, run_id))
    if not row:
        raise HTTPException(404, "找不到本合同版本的评测批次。")
    return _benchmark_detail(row)


def _trajectory_interval(body):
    ids = [item.get("id") for item in body.trajectories]
    if any(not isinstance(key, str) or not key.strip() for key in ids) or len(
        ids
    ) != len(set(ids)):
        raise ValueError("每份通话轨迹须有唯一的模拟编号。")
    if not body.results:
        return 0.2
    config = body.results[0]["info"].get("audio_native_config") or {}
    return config.get("tick_duration_seconds", 0.2)


def _score_benchmark(body):
    from .tau_interaction import score_interactions
    from .tau_voice import score_results

    if not body.results and not body.trajectories:
        raise ValueError("请提供任务结果或通话轨迹。")
    task = (
        score_results(body.results, trajectories=body.trajectories)
        if body.results
        else None
    )
    report = {"benchmark": "tau-voice", "version": 1, "task": task, "interaction": None}
    if body.trajectories:
        tick_seconds = _trajectory_interval(body)
        report["interaction"] = score_interactions(
            body.trajectories, tick_seconds=tick_seconds
        )
        report["tick_duration_seconds"] = tick_seconds
        report["submitted_trajectories"] = len(body.trajectories)
    return report


@router.post(TAU_VOICE)
def run_benchmark(project_id: str, version: int, body: BenchmarkImport, u=U, db=DB):
    scope = _benchmark_scope(db, u, project_id, version)
    key = (*scope, body.id)
    try:
        fingerprint = digest(
            json.dumps(body.model_dump(), sort_keys=True, allow_nan=False)
        )
    except (ValueError, RecursionError):
        raise HTTPException(422, "评测数据含无效数值或嵌套过深。") from None
    prior = _benchmark_row(db, key)
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "该批次已有结果，请使用新编号。")
        return _benchmark_detail(prior)
    try:
        result = _score_benchmark(body)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    # Persist only the computed aggregates. Trajectories may contain transcripts and tool data.
    created_at = now()
    db.execute(
        """INSERT INTO voice_assessment_benchmarks
           (tenant,project_id,contract_version,id,name,fingerprint,report,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (*key, body.name, fingerprint, dump(result), created_at),
    )
    audit(
        db,
        u,
        "voice.assessment.benchmark",
        body.id,
        {
            "project_id": project_id,
            "contract_version": version,
            "benchmark": "tau-voice",
            "cells": len(body.results),
            "trajectories": len(body.trajectories),
        },
    )
    return {
        "id": body.id,
        "name": body.name,
        "created_at": created_at,
        "report": result,
    }
