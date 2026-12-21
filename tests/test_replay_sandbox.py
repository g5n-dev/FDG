"""Run real one-shot workers, including an independent OS-policy probe."""

import errno
import os
import socket
import subprocess
import sys
from copy import deepcopy
from pathlib import Path

import pytest

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg import replay_sandbox as sandbox
from fdg.replay_sandbox import SandboxError, optimize, run_batch

LIMITS = {"response_limit_ms": 1500, "silence_limit_ms": 3000, "interruption_limit": 0}
RULES = [
    {"intent": "投诉", "keywords": ["投诉", "抱怨"]},
    {"intent": "退款", "keywords": ["退款", "退费"]},
    {"intent": "费用", "keywords": ["发票"]},
]


def part(start, end, text, speaker="customer", **changes):
    return {
        "speaker": speaker,
        "start_ms": start,
        "end_ms": end,
        "text": text,
        **changes,
    }


def request(*calls, **options):
    return {
        "contract": dict(LIMITS),
        "checks": ["intent", "timing"],
        "rules": deepcopy(RULES),
        "candidate": None,
        "calls": list(calls),
        **options,
    }


def example(name="x", text="退款投诉", expected="退款"):
    return {
        "id": name,
        "duration_ms": 2100,
        "segments": [
            part(0, 300, text, turn=1, intent=expected),
            part(1801, 2000, "我来处理", "agent", turn=1),
        ],
    }


def test_real_worker_returns_only_customer_turns_and_uses_all_timing_intervals():
    raw = {
        "id": "raw",
        "duration_ms": 9800,
        "segments": [
            part(0, 250, "您好", "agent"),
            part(300, 900, "我想退款"),
            part(850, 1200, "请讲", "agent"),
            part(1400, 1800, "发票可以补开吗"),
            part(3301, 3800, "可以补开", "agent"),
            part(3900, 4300, "多久能办好"),
        ],
    }
    labelled = example()
    payload = request(raw, labelled, candidate=[RULES[1], RULES[0], RULES[2]])
    original = deepcopy(payload)
    first, second = run_batch(payload)
    assert original == payload
    assert [first["id"], second["id"]] == ["raw", "x"]
    assert first["risks"] == 4 and first["issues"] == [
        "late",
        "silence",
        "overlap",
        "unanswered",
    ]
    assert first["longest_ms"] == 5500 and first["overlaps"] == 1
    turns = first["turns"]
    assert [t["turn"] for t in turns] == [2, 3, 4]
    assert [t["response_ms"] for t in turns] == [0, 1501, None]
    assert [t["flags"] for t in turns] == [["坐席抢话"], ["响应超时"], ["未见坐席回复"]]
    assert turns[-1]["candidate"] == ""
    assert second["turns"] == [
        {
            "turn": 1,
            "start_ms": 0,
            "end_ms": 2000,
            "text": "退款投诉",
            "intent": "投诉",
            "expected": "退款",
            "candidate": "退款",
            "response_ms": 1501,
            "flags": ["响应超时"],
            "related_turns": [],
            "followups": [],
        }
    ]


def test_merged_requests_linked_turns_and_candidate_inheritance_match_live_scoring():
    data = {
        "id": "multi",
        "duration_ms": 7500,
        "segments": [
            part(0, 1000, "发票", turn=1, intent="费用"),
            part(1150, 1900, "请说", "agent", turn=1),
            part(2100, 2700, "我还要退款", turn=1),
            part(4500, 4700, "可以的", "agent", turn=1),
            part(4800, 5400, "前面那件事呢", turn=2, related_turns=[1]),
            part(5700, 6000, "我来看", "agent", turn=2),
            part(6300, 7200, "还是转人工吧", turn=2),
        ],
    }
    opt = [{"intent": "开票", "keywords": ["发票"]}]
    result = run_batch(request(data, candidate=opt))[0]
    assert result["issues"] == ["late", "unanswered"]
    head, tail = result["turns"]
    assert (head["intent"], head["expected"], head["followups"]) == (
        "费用",
        "费用",
        ["退款"],
    )
    assert head["response_ms"] == 1800 and head["flags"] == ["响应超时"]
    assert tail["related_turns"] == [1] and tail["flags"] == ["未见坐席回复"]
    assert tail["intent"] == "费用" and tail["candidate"] == head["candidate"] == "开票"


def test_deselected_checks_never_emit_scores_or_implicit_candidates():
    row = example()
    only_intent = run_batch(request(row, checks=["intent"]))[0]
    assert (
        only_intent["longest_ms"]
        == only_intent["risks"]
        == only_intent["overlaps"]
        == 0
    )
    assert only_intent["issues"] == []
    t = only_intent["turns"][0]
    assert t["flags"] == [] and t["response_ms"] is t["candidate"] is None
    assert t["expected"] == "退款" and t["intent"] == "投诉"
    only_time = run_batch(
        request(row, checks=["timing"], candidate=list(reversed(RULES)))
    )[0]
    assert only_time["issues"] == ["late"]
    t = only_time["turns"][0]
    assert t["intent"] == t["expected"] == "" and t["candidate"] is None
    assert t["response_ms"] == 1501 and t["followups"] == []
    assert run_batch(request(row, checks=["timing", "intent"])) == run_batch(
        request(row)
    )


def test_literal_data_never_becomes_a_command_or_crosses_the_pipe_as_metadata(
    monkeypatch,
):
    secret = "private-credential-value"
    monkeypatch.setenv("FDG_REPLAY_PRIVATE_TEST", secret)
    sample = example(text="__import__('os').getenv('FDG_REPLAY_PRIVATE_TEST') 退款")
    sample["segments"][0]["tags"] = [secret]
    sample["receipt"] = sample["audio_wav"] = secret
    batch = request(sample)
    batch["contract"]["token"] = secret
    batch["rules"][0]["private"] = secret
    seen = []
    exchange = sandbox._exchange
    launch = subprocess.Popen

    def track(proc, packet, monitor):
        assert secret.encode() not in packet
        assert proc.pid != os.getpid()
        return exchange(proc, packet, monitor)

    def spawn(command, **kwargs):
        seen.append(command)
        assert kwargs["cwd"] == "/" and kwargs["env"] == {} and kwargs["close_fds"]
        assert "-I" in command and "-B" in command and "-c" not in command
        assert not kwargs.get("shell") and command[-1] == str(sandbox.WORKER)
        return launch(command, **kwargs)

    monkeypatch.setattr(sandbox, "_exchange", track)
    monkeypatch.setattr(subprocess, "Popen", spawn)
    result = run_batch(batch)
    assert result[0]["turns"][0]["text"] == sample["segments"][0]["text"]
    assert secret not in str(result) and len(seen) == 1


def test_maximum_batch_uses_complete_bounded_pipes_in_order():
    parts = [part(i * 2, i * 2 + 1, "第" + str(i) + "轮") for i in range(1000)]
    calls = [{"id": str(i), "duration_ms": 2000, "segments": parts} for i in range(25)]
    result = run_batch(request(*calls))
    assert [c["id"] for c in result] == [str(i) for i in range(25)]
    for row in result:
        assert len(row["turns"]) == 1000 and row["risks"] == 1000
        assert [turn["text"] for turn in row["turns"]] == [s["text"] for s in parts]


def test_invalid_snapshots_fail_before_launch_and_never_log_their_data(monkeypatch):
    monkeypatch.setattr(
        subprocess, "Popen", lambda *a, **k: pytest.fail("should not spawn")
    )
    row = example()
    broken = deepcopy(row)
    broken["segments"][-1].pop("turn")
    unrelated = deepcopy(row)
    unrelated["segments"][0]["related_turns"] = [1]
    for payload in [
        request(),
        request(row, row),
        request(broken),
        request(unrelated),
        request(row, checks=["intent", "intent"]),
        request(row, checks=["shell"]),
        request(row, command="secret"),
        request(row, db=object()),
        request(*(example(str(i)) for i in range(26))),
        request(row, candidate=[{"intent": "x", "keywords": ["secret" * 20]}]),
        request({**row, "duration_ms": True}),
        request({**row, "duration_ms": 100}),
    ]:
        with pytest.raises(SandboxError) as error:
            run_batch(payload)
        assert str(error.value) == sandbox.INVALID and "secret" not in str(error.value)
    with pytest.raises(SandboxError):
        optimize(request(row, checks=["intent"], candidate=RULES))
    monkeypatch.setattr(sandbox, "MAX_INPUT", 4)
    with pytest.raises(SandboxError, match=sandbox.TOO_LARGE):
        run_batch(request(row))


def test_missing_policy_timeout_and_oversized_response_fail_closed_and_reap_child(
    monkeypatch, tmp_path
):
    payload = request(example(text="private text"))
    with monkeypatch.context() as m:
        m.setattr(sys, "platform", "unavailable")
        with pytest.raises(SandboxError, match=sandbox.UNAVAILABLE):
            run_batch(payload)
    with monkeypatch.context() as m:
        m.setattr(sandbox, "WORKER", tmp_path / "missing-worker.py")
        with pytest.raises(SandboxError, match=sandbox.UNAVAILABLE):
            run_batch(payload)
    with monkeypatch.context() as m:
        children = []
        launch = subprocess.Popen

        def spawn(*args, **kwargs):
            children.append(launch(*args, **kwargs))
            return children[-1]

        m.setattr(subprocess, "Popen", spawn)
        m.setattr(sandbox, "TIMEOUT", 0.001)
        with pytest.raises(SandboxError, match=sandbox.EXPIRED):
            run_batch(payload)
        assert children and all(p.poll() is not None for p in children)
    with monkeypatch.context() as m:
        m.setattr(sandbox, "MAX_OUTPUT", 8)
        with pytest.raises(SandboxError, match=sandbox.TOO_LARGE):
            run_batch(payload)
    assert run_batch(payload)[0]["id"] == "x"


def _probe():
    """Probe kernel-level restrictions without installing Python's audit guard."""
    from fdg import replay_worker

    replay_worker._restrict()

    def bind_port():
        with socket.socket() as channel:
            channel.bind(("127.0.0.1", 0))

    for action in (
        lambda: os.open(__file__, os.O_RDONLY),
        lambda: os.open("/dev/null", os.O_WRONLY),
        bind_port,
        lambda: os.posix_spawn("/usr/bin/true", ["true"], {}),
    ):
        try:
            action()
        except OSError as exc:
            if exc.errno not in (errno.EPERM, errno.EACCES, errno.EAGAIN):
                os._exit(2)
        else:
            os._exit(3)
    os.write(1, b"denied")
    os._exit(0)


def test_native_sandbox_denies_files_network_and_child_processes():
    proc = subprocess.run(
        [sys.executable, "-I", "-B", "-X", "utf8", str(Path(__file__).resolve())],
        close_fds=True,
        cwd="/",
        env={},
        capture_output=True,
        timeout=8,
        check=False,
    )
    assert proc.returncode == 0 and proc.stdout == b"denied", proc.stderr.decode()[:300]


def test_optimization_proposes_a_real_correction_without_mutating_active_rules():
    batch = request(example(), example("safe", "发票", "费用"), checks=["intent"])
    copy = deepcopy(batch)
    result = optimize(batch)
    assert batch == copy and result["candidate"] == [RULES[1], RULES[0], RULES[2]]
    assert "修复 1" in result["reason"]
    changed, kept = run_batch({**batch, "candidate": result["candidate"]})
    assert (
        changed["turns"][0]["candidate"] == "退款"
        and kept["turns"][0]["candidate"] == "费用"
    )


def test_keyword_transfer_when_reordering_would_break_another_label():
    batch = request(
        example(), example("protected", "退费抱怨", "投诉"), checks=["intent"]
    )
    candidate = optimize(batch)["candidate"]
    assert [r["intent"] for r in candidate] == ["投诉", "退款", "费用"]
    assert candidate[0]["keywords"] == ["抱怨"] and candidate[1]["keywords"] == [
        "退款",
        "退费",
        "投诉",
    ]
    assert all(
        row["turns"][0]["candidate"] == row["turns"][0]["expected"]
        for row in run_batch({**batch, "candidate": candidate})
    )


def test_optimization_never_claims_success_for_conflicting_unlabelled_or_excessive_search():
    for calls in (
        [example(), example("protected", "退费投诉", "投诉")],
        [example(expected="")],
        [example(expected="投诉")],
        [example(text="没收到")],
    ):
        answer = optimize(request(*calls, checks=["intent"]))
        assert answer["candidate"] is None and answer["reason"]
    large = example()
    large["segments"] = [
        part(i * 2, i * 2 + 1, "响" * 4000, turn=i + 1, intent="x") for i in range(12)
    ]
    rules = [
        {"intent": str(i), "keywords": [f"w-{i}-{k}" for k in range(25)]}
        for i in range(40)
    ]
    answer = optimize(request(large, checks=["intent"], rules=rules))
    assert answer["candidate"] is None and "预算" in answer["reason"]


if __name__ == "__main__":
    _probe()
