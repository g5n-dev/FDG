"""Tenant-scoped offline evaluation for synthesized speech and Agent evidence."""

import json
import wave
from hashlib import sha256
from io import BytesIO
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import assessment_ops
from .core import actor, audit, digest, dump, get_db, load, now
from .voice_calls import MAX_DURATION, MAX_ENCODED, _require_fde, validated_audio

PATH = "/api/voice/projects/{project_id}/contracts/{version}/assessments"
SAMPLE = "/samples/{sample_id}"
TAU_VOICE = "/benchmarks/tau-voice"
router = APIRouter(prefix=PATH, tags=["TTS 与 Agent 评测"])
U, DB = Depends(actor), Depends(get_db)
Scenario = Literal["tts", "service", "qa", "coaching"]
MISSING = "找不到本合同版本的评测样本。"


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_assessment_samples(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            id TEXT NOT NULL, scenario TEXT NOT NULL, payload TEXT NOT NULL,
            audio BLOB, fingerprint TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,id),
            FOREIGN KEY(tenant,project_id,contract_version)
                REFERENCES voice_contracts(tenant,project_id,version)
        );
        CREATE INDEX IF NOT EXISTS voice_assessment_sample_list
            ON voice_assessment_samples(tenant,project_id,contract_version,scenario,created_at DESC,id);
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
    u=U,
    db=DB,
):
    args = (*_scope(db, u, project_id, version), scenario)
    where = (
        "WHERE s.tenant=? AND s.project_id=? AND s.contract_version=? AND s.scenario=?"
    )
    total = db.execute(
        "SELECT count(*) FROM voice_assessment_samples s " + where, args
    ).fetchone()[0]
    page = db.execute(
        """SELECT s.payload,s.created_at,
            (SELECT count(DISTINCT a.reviewer) FROM voice_assessment_annotations a
             WHERE a.tenant=s.tenant AND a.project_id=s.project_id
               AND a.contract_version=s.contract_version AND a.sample_id=s.id) AS review_count
           FROM voice_assessment_samples s """
        + where
        + " ORDER BY s.created_at DESC,s.id LIMIT ? OFFSET ?",
        (*args, limit, offset),
    )
    return {
        "total": total,
        "items": [
            {**_sample_dict(row, u), "review_count": row["review_count"]}
            for row in page
        ],
    }


def _import_audio(body):
    if body.audio_b64 is None:
        return None, body.duration_ms
    audio = validated_audio(body.audio_b64, body.audio_authorized, body.duration_ms)
    with wave.open(BytesIO(audio), "rb") as wav:
        measured_ms = max(1, round(wav.getnframes() * 1000 / wav.getframerate()))
    return audio, measured_ms


@router.post("/samples")
def import_sample(project_id: str, version: int, body: ImportSample, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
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
        body.evidence, ensure_ascii=False, sort_keys=True, allow_nan=False
    )
    try:
        evidence_size = len(evidence.encode("utf-8"))
    except UnicodeError:
        raise HTTPException(422, "证据含无效字符。") from None
    if evidence_size > 192 * 1024:
        raise HTTPException(422, "证据不能超过 192 KiB。")
    audio, duration_ms = _import_audio(body)
    if duration_ms is not None and any(
        turn.get("end_ms", 0) > duration_ms for turn in body.evidence.get("turns", [])
    ):
        raise HTTPException(422, "对话轮次的结束时间须位于样本时长内。")
    sample = body.model_dump(
        exclude={"audio_b64", "audio_authorized", "evidence", "duration_ms"}
    )
    sample.update(
        evidence=json.loads(evidence),
        duration_ms=duration_ms,
        audio_available=audio is not None,
        rubric_version=assessment_ops.SCENARIOS[body.scenario]["version"],
    )
    fingerprint = digest(dump([sample, sha256(audio).hexdigest() if audio else None]))
    key = (*scope, body.id)
    prior = db.execute(
        """SELECT fingerprint FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()
    if prior:
        if prior["fingerprint"] != fingerprint:
            raise HTTPException(409, "该样本编号已使用。请使用新编号导入另一份证据。")
        return _detail(db, u, key, _sample(db, u, key))["sample"]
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
    return {**sample, "created_at": created_at, "review_count": 0}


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
        """SELECT audio FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()
    if not row or row["audio"] is None:
        raise HTTPException(404, "没有可播放的授权音频。")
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
    prior = db.execute(
        """SELECT revision,payload FROM voice_assessment_annotations
           WHERE tenant=? AND project_id=? AND contract_version=? AND sample_id=? AND reviewer=?
           ORDER BY revision DESC LIMIT 1""",
        (*key, u["id"]),
    ).fetchone()
    previous = prior["revision"] if prior else 0
    if previous != body.previous:
        if previous == body.previous + 1 and load(prior["payload"]) == payload:
            return _detail(db, u, key, sample)
        raise HTTPException(409, "你的标注已有新版本。请刷新后核对再提交。")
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


@router.get("/report")
def report(project_id: str, version: int, scenario: Scenario, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
    include_restricted = u["mode"] != "io"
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
        del sample["evidence"]
        rows.append({"sample": sample, "annotations": annotations, "metrics": metrics})
    return {
        "project_id": project_id,
        "contract_version": version,
        "scenario": scenario,
        "rubric_version": assessment_ops.SCENARIOS[scenario]["version"],
        **assessment_ops.summarize(
            rows, scenario, include_restricted=include_restricted
        ),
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
    from .tau_voice import score_results
    from .tau_interaction import score_interactions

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
