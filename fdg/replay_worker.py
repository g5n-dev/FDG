"""Single-use, trusted replay worker. Install the OS policy before opening the input pipe."""

import ctypes as C
import errno
import json
import os
import resource
import sys
from collections import Counter
from pathlib import Path

# -I ignores PYTHONPATH and the launch directory. Only the fixed application
# package and the installed interpreter's libraries are trusted here.
if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg.replay_sandbox import MAX_INPUT, MAX_OUTPUT, MEMORY
from fdg.voice_quality import (
    _alternatives,
    _indexed_requests,
    _original,
    _signals,
    timing,
)


def _seatbelt():
    sandbox = C.CDLL("/usr/lib/libsandbox.dylib").sandbox_init
    sandbox.argtypes = [C.c_char_p, C.c_uint64, C.POINTER(C.c_char_p)]
    sandbox.restype = C.c_int
    error = C.c_char_p()
    profile = b"(version 1) (deny default (with no-log))"
    if sandbox(profile, 0, C.byref(error)):
        raise PermissionError


def _seccomp():
    # Default EPERM, including open/openat, socket, clone, fork, exec, ptrace,
    # io_uring and process_vm_*. Resolve syscall numbers for this host's ABI.
    lib = C.CDLL("libseccomp.so.2")
    lib.seccomp_init.argtypes = [C.c_uint32]
    lib.seccomp_init.restype = C.c_void_p
    lib.seccomp_release.argtypes = [C.c_void_p]
    lib.seccomp_release.restype = None
    lib.seccomp_syscall_resolve_name.argtypes = [C.c_char_p]
    lib.seccomp_rule_add.argtypes = [C.c_void_p, C.c_uint32, C.c_int, C.c_uint]
    lib.seccomp_load.argtypes = [C.c_void_p]
    deny, allow = 0x00050000 | errno.EPERM, 0x7FFF0000
    ctx = lib.seccomp_init(deny)
    if not ctx:
        raise PermissionError
    try:
        for name in (
            b"read write close exit exit_group brk mmap munmap mremap madvise "
            b"futex clock_gettime rt_sigprocmask rt_sigreturn rt_sigaction "
            b"getpid gettid sigaltstack restart_syscall"
        ).split():
            number = lib.seccomp_syscall_resolve_name(name)
            if number < 0 or lib.seccomp_rule_add(ctx, allow, number, 0):
                raise PermissionError
        if lib.seccomp_load(ctx):
            raise PermissionError
    finally:
        lib.seccomp_release(ctx)


def _cap(kind, amount):
    _, hard = resource.getrlimit(kind)
    limit = amount if hard == resource.RLIM_INFINITY else min(amount, hard)
    resource.setrlimit(kind, (limit, limit))


def _restrict():
    _cap(resource.RLIMIT_CPU, 8)
    _cap(resource.RLIMIT_CORE, 0)
    _cap(resource.RLIMIT_FSIZE, 0)
    _cap(resource.RLIMIT_NOFILE, 16)
    _cap(resource.RLIMIT_NPROC, 0)
    if sys.platform == "darwin":
        _seatbelt()
    elif sys.platform == "linux":
        _cap(resource.RLIMIT_AS, MEMORY)
        _seccomp()
    else:
        raise PermissionError


def _guard(event, args):
    # An additional guard against accidental use of APIs by the fixed evaluator.
    # The OS policy above is the security boundary.
    if event in (
        "open",
        "compile",
        "exec",
        "code.__new__",
        "sqlite3.connect",
    ) or event.startswith(
        (
            "socket.",
            "subprocess.",
            "ctypes.",
            "os.exec",
            "os.fork",
            "os.spawn",
            "os.posix_spawn",
            "os.system",
        )
    ):
        raise PermissionError


def _parts(call):
    parts = call["segments"]
    if parts[0]["turn"] is None:
        raw = [
            {k: p[k] for k in ("start_ms", "end_ms", "speaker", "text")} for p in parts
        ]
        return _original({"segments": raw})["segments"]
    return parts


def _trial_index(call, rules):
    followups: list = []
    selected = list(_signals(_parts(call), rules, followups))
    return {
        "id": call["id"],
        "turns": [turn for turn, _, _ in selected],
        "predictions": [
            rules[hits[0][0]]["intent"] if hits else "" for _, hits, _ in selected
        ],
        "followups": followups,
        "alternatives": _alternatives(selected, rules, followups),
    }


def _evaluate(call, batch):
    parts = _parts(call)
    intent, timed = "intent" in batch["checks"], "timing" in batch["checks"]
    report = timing(
        parts, call["duration_ms"], batch["contract"], batch["rules"] if intent else ()
    )
    extra: dict[int, list[str]] = {}
    if intent:
        for number, name in _indexed_requests(report)[0]:
            extra.setdefault(number, []).append(name)
    candidate = batch.get("candidate")
    guesses = {}
    if intent and candidate is not None:
        guesses = {
            number: candidate[hits[0][0]]["intent"] if hits else ""
            for number, hits, _ in _signals(parts, candidate)
        }
    turns = []
    for row in report["turns"]:
        if not row["text"]:
            continue  # A separate agent greeting retains its original turn number.
        number = row["turn"]
        turns.append(
            {
                "turn": number,
                "start_ms": row["start_ms"],
                "end_ms": row["end_ms"],
                "text": row["text"],
                "intent": row["intent"] if intent else "",
                "expected": row["expected"] if intent else "",
                "candidate": guesses[number]
                if intent and candidate is not None
                else None,
                "followups": extra.get(number, []),
                "response_ms": row["response_ms"] if timed else None,
                "flags": row["flags"] if timed else [],
                "related_turns": row["related_turns"],
            }
        )
    return {
        "id": call["id"],
        "risks": report["risks"] if timed else 0,
        "issues": report["issues"] if timed else [],
        "longest_ms": report["longest_ms"] if timed else 0,
        "overlaps": len(report["overlaps"]) if timed else 0,
        "turns": turns,
    }


MAX_TRIALS = 24
SEARCH_BUDGET = 40_000_000


def _change(rules, action):
    source, dest, word = action
    candidate = list(rules)
    if not word:
        candidate.insert(dest, candidate.pop(source))
    else:
        candidate[source] = {
            **rules[source],
            "keywords": [k for k in rules[source]["keywords"] if k != word],
        }
        candidate[dest] = {**rules[dest], "keywords": [*rules[dest]["keywords"], word]}
    return candidate


def _optimize(batch):
    """Only change priority or ownership of existing terms. Never mine text for new terms."""
    rules = batch["rules"]
    order = {rule["intent"]: index for index, rule in enumerate(rules)}
    examples = []
    effort = 0
    for call in batch["calls"]:
        parts = _parts(call)
        expected = {p["turn"]: p["intent"] for p in parts if p["intent"]}
        if expected:
            examples.append((parts, expected))
            effort += sum(len(p["text"]) + 16 for p in parts)
    if not examples:
        return {"candidate": None, "reason": "本批没有已标注意图的客户轮次。"}
    # Charge for every complete replay, including the baseline. The OS CPU
    # ceiling and the supervisor deadline independently bound pathological cases.
    effort *= sum(len(rule["keywords"]) for rule in rules)
    trials = min(MAX_TRIALS, SEARCH_BUDGET // max(effort, 1) - 1)
    if trials < 1:
        return {"candidate": None, "reason": "本批超出搜索预算，请缩小标注样本范围。"}
    proposals: Counter[tuple[int, int, str]] = Counter()

    def score(active, collect=False):
        correct = set()
        for n, (segments, labels) in enumerate(examples):
            for turn, hits, _ in _signals(segments, active):
                target = labels.get(turn)
                if not target or not hits:
                    continue
                top, words = hits[0]
                if active[top]["intent"] == target:
                    correct.add((n, turn))
                    continue
                wanted = order.get(target)
                if (
                    not collect
                    or wanted is None
                    or not any(i == wanted for i, _ in hits[1:])
                ):
                    continue
                proposals[wanted, top, ""] += 1
                if hits[1][0] == wanted:
                    proposals[top, wanted, ""] += 1
                    if (
                        len(words) == 1
                        and len(active[top]["keywords"]) > 1
                        and len(active[wanted]["keywords"]) < 25
                    ):
                        proposals[top, wanted, words[0]] += 1
        return correct

    before = score(rules, collect=True)
    if not proposals:
        return {"candidate": None, "reason": "已标注轮次没有可调整的关键词命中冲突。"}
    best, fixed = None, 0
    # Deterministic order for ties. Moving a rule by one slot in either
    # direction can generate the same candidate, which we only evaluate once.
    seen = set()
    for action, _ in proposals.most_common():
        candidate = _change(rules, action)
        key = tuple((r["intent"], tuple(r["keywords"])) for r in candidate)
        if key in seen:
            continue
        seen.add(key)
        after = score(candidate)
        gain = len(after) - len(before)
        if before <= after and gain > fixed:
            best, fixed = candidate, gain
        if len(seen) >= trials:
            break
    if best is None:
        return {
            "candidate": None,
            "reason": "预算内没有找到能修复错判且不引入新增错判的调整。",
        }
    return {
        "candidate": best,
        "reason": f"本批已标注轮次修复 {fixed} 处错判，未新增错判，仍需全量回放。",
    }


def _run():
    try:
        _restrict()
        sys.addaudithook(_guard)
        out = sys.stdout.buffer
        out.write(b"+")
        out.flush()
    except (OSError, RuntimeError, ValueError, AttributeError, C.ArgumentError):
        return 1
    try:
        packet = sys.stdin.buffer.read(MAX_INPUT + 1)
        if len(packet) > MAX_INPUT:
            return 3
        batch = json.loads(packet[1:])
        if packet[:1] == b"S":
            results = _optimize(batch)
        elif packet[:1] == b"T":
            results = [_trial_index(call, batch["rules"]) for call in batch["calls"]]
        elif packet[:1] == b"R":
            results = [_evaluate(call, batch) for call in batch["calls"]]
        else:
            return 2
        data = json.dumps(
            results, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
        if len(data) > MAX_OUTPUT:
            return 3
        out.write(data)
        out.flush()
        return 0
    except (KeyError, TypeError, ValueError, IndexError):
        return 2
    except MemoryError:
        return 4
    except (OSError, RuntimeError, OverflowError):
        return 5


if __name__ == "__main__":
    # Avoid running unrelated library cleanup hooks inside the one-shot worker.
    os._exit(_run())
