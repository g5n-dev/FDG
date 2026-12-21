"""Optional, local-only CPU transcription of an authorized recording selection."""

import atexit
import json
import os
import subprocess
import sys
import wave
from io import BytesIO
from pathlib import Path
from threading import Event, Lock, Timer
from typing import Annotated

if __name__ != "__main__":
    from fastapi import APIRouter, Depends, HTTPException, Request
    from pydantic import BaseModel, ConfigDict, Field

    from .cap_alignment import redact
    from .core import actor
    from .voice_calls import MAX_ENCODED, _require_fde, recording, validated_audio


# The top bit distinguishes draft jobs from selected clips on the private pipe.
DRAFT_FLAG = 1 << 31


def _draft(model, clip):
    from faster_whisper.audio import decode_audio
    from faster_whisper.vad import get_speech_timestamps

    audio = decode_audio(BytesIO(clip), sampling_rate=16000)
    spans = get_speech_timestamps(
        audio,
        min_silence_duration_ms=500,
        min_speech_duration_ms=120,
        speech_pad_ms=120,
        max_speech_duration_s=25,
    )
    result = []
    for span in spans:
        start, end = int(span["start"]), int(span["end"])
        pieces, _ = model.transcribe(
            audio[start:end],
            language="zh",
            beam_size=5,
            temperature=0,
            condition_on_previous_text=False,
            without_timestamps=True,
            initial_prompt="您好，请问有什么可以帮您？",
            hotwords="人工客服，工单，订单，售后，物流，投诉，预约，退款，进度",
        )
        text = "".join(piece.text for piece in pieces).strip()
        if text:
            result.append({"start_ms": start // 16, "end_ms": end // 16, "text": text})
    return result


def _worker(model_dir):
    # The isolated interpreter needs no web stack. Only vetted PCM selections
    # cross this local pipe, with no file, transcript or model ID supplied by a user.
    from faster_whisper import WhisperModel

    model = WhisperModel(
        model_dir,
        device="cpu",
        compute_type="int8",
        cpu_threads=4,
        num_workers=1,
        local_files_only=True,
    )

    def recognize(clip):
        segments, _ = model.transcribe(
            BytesIO(clip),
            language="zh",
            beam_size=5,
            temperature=0,
            condition_on_previous_text=False,
            vad_filter=True,
            vad_parameters={"min_silence_duration_ms": 500},
            initial_prompt="您好，请问有什么可以帮您？",
        )
        return "".join(segment.text for segment in segments).strip()

    reader = sys.stdin.buffer
    while header := reader.read(4):
        packet = int.from_bytes(header, "little")
        size = packet & ~DRAFT_FLAG
        if len(header) != 4 or not 44 < size <= 8 * 1024 * 1024:
            return
        # Don't retain a reference to the last customer's clip or suggestion while idle.
        if packet & DRAFT_FLAG:
            print(json.dumps(_draft(model, reader.read(size))), flush=True)
        else:
            print(json.dumps(recognize(reader.read(size))), flush=True)


if __name__ == "__main__":
    _worker(sys.argv[1])
    raise SystemExit


router = APIRouter(prefix="/api/voice", tags=["语音客服选段转写"])
TIMEOUT = 45
DRAFT_TIMEOUT = 180
UNAVAILABLE = "本机离线转写暂不可用，请检查本地模型与运行环境。您仍可手动标注。"


class Selection(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)


class DraftAudio(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")
    audio_authorized: bool
    audio_wav: str = Field(min_length=1, max_length=MAX_ENCODED)
    duration_ms: int = Field(ge=1, le=300_000)


def _complete(path):
    return all(
        (path / name).is_file()
        for name in ("config.json", "tokenizer.json", "model.bin")
    ) and any((path / name).is_file() for name in ("vocabulary.txt", "vocabulary.json"))


def _models():
    if directory := os.environ.get("FDG_ASR_MODEL_DIR"):
        model = Path(directory).expanduser().absolute()
        # Do not expose local directory names or user names in responses.
        name = next(
            (
                part.split("--")[-1]
                for part in model.parts
                if part
                in {
                    "models--Systran--faster-whisper-base",
                    "models--Systran--faster-whisper-tiny",
                    "models--Systran--faster-whisper-large-v3",
                }
            ),
            "faster-whisper-local",
        )
        yield model, name
        return
    cache = Path.home() / ".cache/huggingface/hub"
    for name in ("faster-whisper-base", "faster-whisper-tiny"):
        folder = cache / f"models--Systran--{name}" / "snapshots"
        for model in sorted(folder.glob("*"), reverse=True):
            yield model, name


def _command():
    root = Path(__file__).resolve().parents[1]
    interpreter = (
        Path(os.getenv("FDG_ASR_PYTHON", root / ".venv-asr/bin/python"))
        .expanduser()
        .absolute()
    )
    if interpreter.is_file():
        for directory, name in _models():
            if _complete(directory):
                return [
                    str(interpreter),
                    "-I",
                    "-u",
                    str(Path(__file__).resolve()),
                    str(directory),
                ], name
    raise HTTPException(503, UNAVAILABLE)


class LocalASR:
    """One warm model per server process, with a hard deadline on each pipe exchange."""

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.name = ""
        self.lock = Lock()

    def close(self):
        process, self.process = self.process, None
        if process is not None:
            with process:
                if process.poll() is None:
                    process.kill()

    def _start(self):
        if self.process is None or self.process.poll() is not None:
            self.close()
            command, self.name = _command()
            self.process = subprocess.Popen(
                command,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                env={
                    **{
                        k: os.environ[k]
                        for k in ("PATH", "HOME", "SYSTEMROOT", "TMPDIR")
                        if k in os.environ
                    },
                    "HF_HUB_OFFLINE": "1",
                    "TRANSFORMERS_OFFLINE": "1",
                    "HF_HUB_DISABLE_TELEMETRY": "1",
                    "OMP_NUM_THREADS": "4",
                    "TOKENIZERS_PARALLELISM": "false",
                },
            )
        return self.process

    def run(self, audio, *, draft=False):
        if not self.lock.acquire(blocking=False):
            raise HTTPException(
                429, "本机正在转写其他选段，请稍后重试。", headers={"Retry-After": "2"}
            )
        expired = Event()
        try:
            process = self._start()

            def timeout():
                expired.set()
                process.kill()

            timer = Timer(DRAFT_TIMEOUT if draft else TIMEOUT, timeout)
            timer.start()
            try:
                packet = len(audio) | (DRAFT_FLAG if draft else 0)
                process.stdin.write(packet.to_bytes(4, "little"))
                process.stdin.write(audio)
                process.stdin.flush()
                line = process.stdout.readline(1048577 if draft else 65537)
                if not line.endswith(b"\n") or expired.is_set():
                    raise ValueError
                text = json.loads(line)
                if not isinstance(text, list if draft else str):
                    raise TypeError
                return text, self.name
            finally:
                timer.cancel()
                timer.join()
        except (OSError, TypeError, ValueError, subprocess.SubprocessError):
            self.close()
            if expired.is_set():
                if draft:
                    raise HTTPException(
                        504, "录音转写超时，请缩短录音或手动填写转写。"
                    ) from None
                raise HTTPException(504, "离线转写超时，请缩短选段后重试。") from None
            raise HTTPException(503, UNAVAILABLE) from None
        finally:
            self.lock.release()


_engine = LocalASR()
atexit.register(_engine.close)


def _extract(db, row, selection):
    if (
        not 0 < selection.end_ms - selection.start_ms <= 30_000
        or selection.end_ms > row["duration_ms"]
    ):
        raise HTTPException(422, "请在通话时长内选择大于零、最长 30 秒的片段。")
    clip = BytesIO()
    # Read only the requested frames from the authorized row, within the same
    # read transaction. The recording may be much larger than the selected text.
    with (
        db.blobopen(
            "voice_recordings", "audio", row["recording_rowid"], readonly=True
        ) as blob,
        wave.open(blob, "rb") as source,
        wave.open(clip, "wb") as target,
    ):
        target.setparams(source.getparams())
        hz = source.getframerate()
        start = selection.start_ms * hz // 1000
        end = min(source.getnframes(), selection.end_ms * hz // 1000)
        if start >= end:
            raise HTTPException(422, "所选时段没有可用录音。")
        source.setpos(start)
        target.writeframes(source.readframes(end - start))
    return clip.getvalue()


def _authorize(request: Request):
    # Check role and CSRF before exposing even the selection validation errors.
    # A normal POST transaction would hold BEGIN IMMEDIATE during inference.
    with request.app.state.connect() as db:
        u = actor(request, db)
        _require_fde(u)
        return u


@router.post("/calls/{call_id}/transcribe")
def transcribe(
    request: Request,
    call_id: str,
    body: Selection,
    u: Annotated[dict, Depends(_authorize)],
):
    with request.app.state.connect() as db:
        row = recording(db, u, call_id, audio=False)
        clip = _extract(db, row, body)
    text, name = _engine.run(clip)
    with request.app.state.connect() as db:
        recording(db, actor(request, db), call_id, audio=False)
    if not text.strip():
        raise HTTPException(422, "选段中未识别到清晰语音，请调整范围或手动标注。")
    return {"text": redact(text.strip()), "model": name}


@router.post("/projects/{project_id}/contracts/{version}/transcribe-draft")
def transcribe_draft(
    request: Request,
    project_id: str,
    version: int,
    body: DraftAudio,
    u: Annotated[dict, Depends(_authorize)],
):
    """Transcribe an unsaved recording. VAD finds speech intervals, never speaker roles."""
    from .voice import get_contract

    with request.app.state.connect() as db:
        get_contract(db, u["tenant"], project_id, version)
    audio = validated_audio(body.audio_wav, body.audio_authorized, body.duration_ms)
    rows, model = _engine.run(audio, draft=True)
    with request.app.state.connect() as db:
        current = actor(request, db)
        _require_fde(current)
        get_contract(db, current["tenant"], project_id, version)

    segments: list[dict[str, int | str]] = []
    last_end = total = 0
    for row in rows:
        start = row["start_ms"]
        # WAV import permits a 50 ms rounding difference at the very end.
        end = min(row["end_ms"], body.duration_ms)
        text = redact(row["text"].strip())
        if not text or start >= end:
            continue
        total += len(text)
        if (
            start < last_end
            or total > 80_000
            or len(text) > 4000
            or len(segments) >= 1000
        ):
            raise HTTPException(422, "草稿超出可导入范围，请缩短录音或手动填写。")
        segments.append({"start_ms": start, "end_ms": end, "text": text})
        last_end = end
    if not segments:
        raise HTTPException(422, "未识别到清晰语音，请核对录音或手动填写转写。")
    return {"model": model, "segments": segments}
