"""One fixed, single-use replay interpreter per bounded batch. No application handles cross IPC."""

import ctypes
import json
import os
import selectors
import signal
import subprocess
import sys
from pathlib import Path
from time import monotonic
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

MAX_INPUT = 24 * 1024 * 1024
MAX_OUTPUT = 48 * 1024 * 1024
MEMORY = 512 * 1024 * 1024
TIMEOUT = 12.0
# Rule previews emit compact indexes only. Amortize interpreter startup over
# short calls while keeping long transcripts under the same per-worker limits.
TRIAL_CALLS = 256
TRIAL_PARTS = 25_000
TRIAL_CHARS = 4_000_000
WORKER = Path(__file__).resolve().with_name("replay_worker.py")
UNAVAILABLE = "本机无法建立受限回放环境，任务已停止。"
INVALID = "回放快照无效，请核对通话、时间阈值与意图规则。"
TOO_LARGE = "回放批次超过容量限制，请减少单批通话数量。"
EXPIRED = "回放计算超时，任务已停止。"
EXHAUSTED = "回放计算超过资源限制，任务已停止。"
FAILED = "回放计算未正常完成，未采用本批结果。"


class SandboxError(RuntimeError):
    """Only fixed public messages may leave the supervisor."""


class _Data(BaseModel):
    # Whitelist the exact fields copied into the worker. Discard tags, reviewer
    # notes, receipts, agreement metadata and any other upstream-only fields.
    model_config = ConfigDict(strict=True, extra="ignore")


class _Limits(_Data):
    response_limit_ms: int = Field(ge=1, le=7_200_000)
    silence_limit_ms: int = Field(ge=1, le=7_200_000)
    interruption_limit: int = Field(ge=0, le=1000)


class _Rule(_Data):
    intent: str = Field(min_length=1, max_length=80)
    keywords: list[Annotated[str, Field(min_length=1, max_length=50)]] = Field(
        min_length=1, max_length=25
    )


class _Part(_Data):
    speaker: Literal["customer", "agent"]
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)
    text: str = Field(min_length=1, max_length=4000)
    turn: int | None = Field(default=None, ge=1, le=1000)
    intent: str = Field(default="", max_length=80)
    related_turns: list[Annotated[int, Field(ge=1, le=1000)]] = Field(
        default_factory=list, max_length=32
    )


class _Call(_Data):
    id: str = Field(min_length=1, max_length=120)
    duration_ms: int = Field(gt=0, le=7_200_000)
    segments: list[_Part] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def aligned(self):
        labelled = self.segments[0].turn is not None
        start = turn = length = 0
        ends: dict[str, int] = {}
        for s in self.segments:
            if (
                not max(start, ends.get(s.speaker, 0))
                <= s.start_ms
                < s.end_ms
                <= self.duration_ms
            ):
                raise ValueError
            start, ends[s.speaker] = s.start_ms, s.end_ms
            if (s.turn is not None) != labelled:
                raise ValueError
            if s.turn is not None:
                if s.turn not in (turn, turn + 1) or any(
                    n >= s.turn for n in s.related_turns
                ):
                    raise ValueError
                turn = s.turn
            elif s.intent or s.related_turns:
                raise ValueError
            length += len(s.text)
        if "customer" not in ends or length > 80_000:
            raise ValueError
        return self


class _Batch(_Data):
    model_config = ConfigDict(strict=True, extra="forbid")
    contract: _Limits
    checks: list[Literal["intent", "timing"]] = Field(min_length=1, max_length=2)
    rules: list[_Rule] = Field(max_length=40)
    candidate: list[_Rule] | None = Field(default=None, min_length=1, max_length=40)
    calls: list[_Call] = Field(min_length=1, max_length=25)


class _Trial(_Data):
    model_config = ConfigDict(strict=True, extra="forbid")
    rules: list[_Rule] = Field(min_length=1, max_length=40)
    calls: list[_Call] = Field(max_length=TRIAL_CALLS)


class _TrialIndex(_Data):
    model_config = ConfigDict(strict=True, extra="forbid")
    id: str
    turns: list[int]
    predictions: list[str]
    followups: list[tuple[int, str]]
    alternatives: list[str]


_trial_indexes = TypeAdapter(list[_TrialIndex])


def _encode(payload, search):
    try:
        batch = _Batch.model_validate(payload)
        ids = [call.id for call in batch.calls]
        if len(set(ids)) != len(ids) or len(set(batch.checks)) != len(batch.checks):
            raise ValueError
        if search and (batch.checks != ["intent"] or batch.candidate is not None):
            raise ValueError
        if "intent" not in batch.checks:
            batch.rules = []
            batch.candidate = None
        raw = (b"S" if search else b"R") + batch.model_dump_json().encode("utf-8")
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise SandboxError(INVALID) from None
    if len(raw) > MAX_INPUT:
        raise SandboxError(TOO_LARGE)
    return ids, raw


def _mac_memory_reader():
    # Darwin rejects finite RLIMIT_AS for this interpreter. Supervise its actual
    # resident footprint using the first two uint64 fields of proc_taskinfo.
    info = ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidinfo
    info.argtypes = [
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_uint64,
        ctypes.c_void_p,
        ctypes.c_int,
    ]
    info.restype = ctypes.c_int
    buf = (ctypes.c_uint64 * 32)()

    def check(proc):
        size = info(
            proc.pid, 4, 0, ctypes.byref(buf), ctypes.sizeof(buf)
        )  # PROC_PIDTASKINFO
        if size < 16:
            # The task disappears just before waitpid observes its exit.
            try:
                proc.wait(timeout=0.05)
            except subprocess.TimeoutExpired:
                raise SandboxError(UNAVAILABLE) from None
        elif buf[1] > MEMORY:
            raise SandboxError(EXHAUSTED)

    return check


def _exchange(proc, packet, monitor):
    """Do not send even a single input byte before the OS sandbox is active."""
    deadline = monotonic() + TIMEOUT
    data = bytearray()
    ready = False
    pending = memoryview(packet)
    with selectors.DefaultSelector() as events:
        os.set_blocking(proc.stdout.fileno(), False)
        os.set_blocking(proc.stdin.fileno(), False)
        events.register(proc.stdout, selectors.EVENT_READ)
        eof = False
        while not eof:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise SandboxError(EXPIRED)
            if monitor:
                monitor(proc)
            for key, _ in events.select(min(remaining, 0.05)):
                if key.events == selectors.EVENT_WRITE:
                    try:
                        pending = pending[os.write(key.fd, pending[:65536]) :]
                    except BlockingIOError:
                        continue
                    if not pending:
                        events.unregister(proc.stdin)
                        proc.stdin.close()
                    continue
                chunk = os.read(key.fd, 65536)
                if not chunk:
                    eof = True
                    break
                if not ready:
                    if chunk != b"+":
                        raise SandboxError(UNAVAILABLE)
                    ready = True
                    events.register(proc.stdin, selectors.EVENT_WRITE)
                else:
                    if len(data) + len(chunk) > MAX_OUTPUT:
                        raise SandboxError(TOO_LARGE)
                    data.extend(chunk)
    status = proc.wait(timeout=max(0, deadline - monotonic()))
    if not ready:
        raise SandboxError(UNAVAILABLE)
    if status:
        raise SandboxError(
            {
                2: INVALID,
                3: TOO_LARGE,
                4: EXHAUSTED,
                -signal.SIGXCPU: EXPIRED,
                -signal.SIGKILL: EXHAUSTED,
            }.get(status, FAILED)
        )
    return data


def _execute(packet):
    if sys.platform not in {"darwin", "linux"}:
        raise SandboxError(UNAVAILABLE)
    try:
        monitor = _mac_memory_reader() if sys.platform == "darwin" else None
        with subprocess.Popen(
            [sys.executable, "-I", "-B", "-X", "utf8", str(WORKER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            cwd="/",
            env={},
            close_fds=True,
            start_new_session=True,
            bufsize=0,
        ) as proc:
            try:
                return _exchange(proc, packet, monitor)
            finally:
                if proc.poll() is None:
                    proc.kill()
    except subprocess.TimeoutExpired:
        raise SandboxError(EXPIRED) from None
    except (OSError, AttributeError, subprocess.SubprocessError):
        raise SandboxError(UNAVAILABLE) from None


def _invoke(payload, search):
    ids, packet = _encode(payload, search)
    data = _execute(packet)
    try:
        results = json.loads(data)
        if search:
            if not isinstance(results, dict) or not isinstance(results["reason"], str):
                raise ValueError
            if results["candidate"] is not None and not isinstance(
                results["candidate"], list
            ):
                raise ValueError
            return results
        if not isinstance(results, list) or [r["id"] for r in results] != ids:
            raise ValueError
        if any(not isinstance(r["turns"], list) or not r["turns"] for r in results):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise SandboxError(FAILED) from None
    return results


def trial_batch(rules: list[dict], calls: list[dict]) -> list[dict]:
    """Rebuild rule indexes only, with no transcript text in the reply."""
    try:
        batch = _Trial.model_validate({"rules": rules, "calls": calls})
        if len({c.id for c in batch.calls}) != len(calls):
            raise ValueError
        if sum(len(c.segments) for c in batch.calls) > TRIAL_PARTS:
            raise SandboxError(TOO_LARGE)
        packet = b"T" + batch.model_dump_json().encode("utf-8")
    except (ValueError, TypeError, OverflowError, RecursionError):
        raise SandboxError(INVALID) from None
    if len(packet) > MAX_INPUT:
        raise SandboxError(TOO_LARGE)
    data = _execute(packet)
    try:
        indexes = _trial_indexes.validate_json(data)
        names = {r.intent for r in batch.rules}
        for call, result in zip(batch.calls, indexes, strict=True):
            # Verify every customer turn, including separate agent-only greetings.
            if call.segments[0].turn is None:
                first = 1 + int(call.segments[0].speaker == "agent")
                count = sum(s.speaker == "customer" for s in call.segments)
                turns = list(range(first, first + count))
            else:
                turns = list(
                    dict.fromkeys(
                        s.turn
                        for s in call.segments
                        if s.speaker == "customer" and s.turn is not None
                    )
                )
            valid = set(turns)
            if (
                call.id != result.id
                or turns != result.turns
                or len(turns) != len(result.predictions)
                or set(result.predictions) - names - {""}
                or any(t not in valid or n not in names for t, n in result.followups)
                or len(set(result.followups)) != len(result.followups)
                or result.alternatives != sorted(set(result.alternatives) & names)
            ):
                raise ValueError
    except (ValueError, TypeError, RecursionError):
        raise SandboxError(FAILED) from None
    return [result.model_dump(mode="json") for result in indexes]


def run_batch(payload: dict) -> list[dict]:
    """Replay a complete snapshot or raise SandboxError without partial output."""
    return _invoke(payload, search=False)


def optimize(payload: dict) -> dict:
    """Propose one verified change in the isolated worker. Never publish a rule."""
    return _invoke(payload, search=True)
