"""Offline τ-Voice interaction metrics for one experiment, using tick positions.

Reference: sierra-research/tau2-bench@9daa383b5fe51615248e320759c86a9e100ba5fa
docs/interaction-metrics.md and src/tau2/metrics/voice_interaction_metrics.py.
"""

from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass
from math import isfinite
from sys import float_info


@dataclass(frozen=True, slots=True)
class _Frame:
    user: bool
    agent: bool
    backchannel: bool
    inserts: tuple[tuple[str, str], ...]


def _object(value: object, label: str) -> dict:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValueError(f"{label} 应为对象")
    return value


def _frame(tick: dict) -> _Frame:
    if not isinstance(tick, dict) or not (
        "user_chunk" in tick or "agent_chunk" in tick
    ):
        raise ValueError("缺少 user_chunk / agent_chunk")
    user = _object(tick.get("user_chunk"), "user_chunk")
    agent = _object(tick.get("agent_chunk"), "agent_chunk")
    for key, chunk in (("user_chunk", user), ("agent_chunk", agent)):
        if tick.get(key) is not None and not isinstance(
            chunk.get("contains_speech"), bool
        ):
            raise ValueError(f"{key}.contains_speech 应为布尔值")
    action = _object(user.get("turn_taking_action"), "turn_taking_action")
    if action and not isinstance(action.get("action"), str):
        raise ValueError("turn_taking_action.action 应为字符串")
    inserts = []
    for key in ("source_effects", "speech_effects"):
        effects = _object(user.get(key), key)
        if effects.get("speech_insert") is None:
            continue
        insert = _object(effects["speech_insert"], "speech_insert")
        kind = insert.get("type")
        text = insert.get("text", "")
        if kind not in ("vocal_tic", "non_directed_phrase") or not isinstance(
            text, str
        ):
            raise ValueError(f"{key}.speech_insert 的 type 或 text 无效")
        inserts.append(("vocal_tic" if kind == "vocal_tic" else "non_directed", text))
    return _Frame(
        user.get("contains_speech", False),
        agent.get("contains_speech", False),
        action.get("action") == "backchannel",
        tuple(inserts),
    )


def _frames(ticks: list, index: int) -> list[_Frame]:
    frames = []
    for i, tick in enumerate(ticks):
        try:
            frames.append(_frame(tick))
            tick_id = tick.get("tick_id", i)
            if type(tick_id) is not int or tick_id != i:
                raise ValueError("tick_id 须从 0 开始连续递增")
        except ValueError as exc:
            raise ValueError(f"simulations[{index}].ticks[{i}] {exc}") from exc
    # The simulator can emit an isolated user STOP marker on the final tick.
    if len(frames) >= 2 and frames[-1].user and not frames[-2].user:
        frames.pop()
    return frames


def _gap_inserts(frames: list[_Frame]) -> Iterator[tuple[int, int, str]]:
    """Join contiguous inserts by kind and text across both effect sources."""
    active: dict[tuple[str, str], list[int]] = {}
    for i, frame in enumerate(frames):
        if not active and (frame.user or not frame.inserts):
            continue
        present = Counter(frame.inserts if not frame.user else ())
        for key in active.keys() | present.keys():
            starts = active.setdefault(key, [])
            # Both channels may carry the same insert. The newest one continues
            # when one of the two disappears, as in the reference evaluator.
            while len(starts) > present[key]:
                yield starts.pop(0), i, key[0]
            while len(starts) < present[key]:
                starts.append(i)
            if not starts:
                del active[key]
    for (kind, _), starts in active.items():
        for start in starts:
            yield start, len(frames), kind


def _accumulate(frames: list[_Frame], seconds: float, counts: Counter[str]) -> None:
    n = len(frames)
    # A single reverse pass finds the next agent onset or offset at every tick.
    change = [n] * (n + 1)
    for i in reversed(range(n - 1)):
        change[i] = i + 1 if frames[i].agent != frames[i + 1].agent else change[i + 1]
    counts["agent_interrupts_count"] += sum(
        f.user and f.agent and (i == 0 or not frames[i - 1].agent)
        for i, f in enumerate(frames)
    )

    short, long = int(1 / seconds), int(2 / seconds)

    def silent_insert(start: int, end: int, kind: str) -> None:
        # A reply exactly on the upper boundary is still a false response.
        counts[kind + "_total"] += 1
        counts[kind + "_errors"] += change[start] < n and change[start] <= end + long

    turns = []
    i = 0
    while i < n:
        if not frames[i].user:
            i += 1
            continue
        start = i
        kinds: set[str] = set()
        while i < n and frames[i].user:
            kinds.update(kind for kind, _ in frames[i].inserts)
            i += 1
        first = frames[start]
        if not first.backchannel and (i == n or not frames[i].agent):
            turns.append((start, i))
        kind = "vocal_tic" if "vocal_tic" in kinds else "non_directed" if kinds else ""
        if not first.agent:
            if kind:
                silent_insert(start, i, kind)
            continue
        if first.backchannel:
            kind = "backchannel"
        stop = change[start]
        if kind:
            counts[kind + "_total"] += 1
            counts[kind + "_errors"] += stop < n and stop - start < short
        else:
            counts["yield_total"] += 1
            if stop < n and stop - start < long:
                counts["yields"] += 1
                counts["yield_ticks"] += stop - start

    for j, (_, end) in enumerate(turns):
        reply = change[end]
        next_user = turns[j + 1][0] if j + 1 < len(turns) else n
        if reply == next_user == n:
            continue  # Neither side spoke again, so the outcome is unknown.
        counts["response_total"] += 1
        if reply <= next_user:
            counts["responses"] += 1
            counts["response_ticks"] += reply - end

    for start, end, kind in _gap_inserts(frames):
        if not frames[start].agent:
            silent_insert(start, end, kind)
        elif (change[start] - start) * seconds <= 1:
            # The reference counts only erroneous yields for gap inserts that
            # begin during agent speech, including a stop at the trace boundary.
            counts[kind + "_total"] += 1
            counts[kind + "_errors"] += 1


def score_interactions(simulations: list[dict], tick_seconds: float = 0.2) -> dict:
    """Pool events across recorded simulations. Undefined rates/means are None."""
    if not isinstance(simulations, list):
        raise ValueError("simulations 应为数组")
    if (
        type(tick_seconds) not in (int, float)
        or not 0 < tick_seconds <= float_info.max
        or not isfinite(2 / tick_seconds)
    ):
        raise ValueError("tick_seconds 应为有限正数")
    counts: Counter[str] = Counter()
    for i, simulation in enumerate(simulations):
        if not isinstance(simulation, dict):
            raise ValueError(f"simulations[{i}] 应为对象")
        ticks = simulation.get("ticks")
        if ticks is None:
            continue
        if not isinstance(ticks, list):
            raise ValueError(f"simulations[{i}].ticks 应为数组")
        if ticks:
            if not isfinite(len(ticks) * float(tick_seconds)):
                raise ValueError("tick_seconds 超出可计算范围")
            _accumulate(_frames(ticks, i), tick_seconds, counts)
            counts["n_simulations"] += 1
    if not counts["n_simulations"]:
        raise ValueError("τ-Voice 交互评测需要至少一条包含 ticks 的全双工语音轨迹")

    def ratio(key: str, denominator: str) -> float | None:
        return counts[key] / counts[denominator] if counts[denominator] else None

    def latency(name: str) -> float | None:
        mean = ratio(name + "_ticks", name + "s")
        return mean * tick_seconds if mean is not None else None

    selective = ("backchannel", "vocal_tic", "non_directed")
    totals = [name + "_total" for name in ("response", "yield", *selective)]
    result = {
        "response_latency_mean": latency("response"),
        "yield_latency_mean": latency("yield"),
        "response_rate": ratio("responses", "response_total"),
        "yield_rate": ratio("yields", "yield_total"),
        "agent_interruption_rate": ratio("agent_interrupts_count", "response_total"),
        "counts": {
            k: counts[k] for k in ("n_simulations", *totals, "agent_interrupts_count")
        },
    }
    for kind in selective:
        error = ratio(kind + "_errors", kind + "_total")
        result["selectivity_" + kind] = 1 - error if error is not None else None
    return result
