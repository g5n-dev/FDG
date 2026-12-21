"""Replay-sandbox probe verdicts stay pinned to the real unavailability signal.

The probe is the single early gate of make verify for replay-backed suites.
Its verdicts answer one question only: can the host start an isolated worker
through the production call path? Unit tests pin each branch so a future
refactor cannot silently turn an unavailable host into a green gate (or the
reverse: fail a healthy host because a batch computation itself failed).

The real trial_batch call needs an OS policy installation and is exercised
elsewhere (scripts/check_replay_sandbox.py on a bare host). Here it is stubbed.
"""

from fdg.replay_sandbox import UNAVAILABLE, SandboxError

from scripts.check_replay_sandbox import PROBE_CALL, probe_replay


def _index():
    return [
        {
            "id": PROBE_CALL["id"],
            "turns": [1],
            "predictions": ["改期"],
            "followups": [],
            "alternatives": ["改期"],
        }
    ]


def test_probe_accepts_a_well_formed_index(monkeypatch):
    monkeypatch.setattr("scripts.check_replay_sandbox.trial_batch", lambda *_: _index())
    available, detail = probe_replay()
    assert available and detail["available"] and not detail["failure"]


def test_probe_reports_an_unavailable_host(monkeypatch):
    monkeypatch.setattr(
        "scripts.check_replay_sandbox.trial_batch",
        lambda *_: (_ for _ in ()).throw(SandboxError(UNAVAILABLE)),
    )
    available, detail = probe_replay()
    assert not available and detail["failure"] == UNAVAILABLE
    assert "裸终端" in detail["hint"]


def test_probe_distinguishes_computation_failure_from_unavailable(monkeypatch):
    # A computation error means the worker started, installed its policy and
    # returned: the environment is fine. Only UNAVAILABLE names a broken host.
    monkeypatch.setattr(
        "scripts.check_replay_sandbox.trial_batch",
        lambda *_: (_ for _ in ()).throw(SandboxError("回放计算未正常完成，未采用本批结果。")),
    )
    available, detail = probe_replay()
    assert available and detail["available"]


def test_probe_rejects_a_malformed_index(monkeypatch):
    monkeypatch.setattr(
        "scripts.check_replay_sandbox.trial_batch",
        lambda *_: [dict(_index()[0], id="someone-else")],
    )
    available, detail = probe_replay()
    assert not available and "不符" in detail["failure"]


def test_probe_never_lets_unexpected_errors_pass(monkeypatch):
    monkeypatch.setattr(
        "scripts.check_replay_sandbox.trial_batch",
        lambda *_: (_ for _ in ()).throw(RuntimeError("boom")),
    )
    available, detail = probe_replay()
    assert not available and detail["failure"].startswith("RuntimeError")