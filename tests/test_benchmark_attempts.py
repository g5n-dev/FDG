"""A shared runner's tail latency must not decide a release on its own."""

import json
import sys

import pytest

from scripts import benchmark, verify


def test_delivery_snapshot_size_is_independent_of_other_contracts(monkeypatch, capsys):
    from scripts import benchmark_delivery

    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark_delivery.py",
            "--contracts",
            "1",
            "26",
            "--runs",
            "2",
            "--concurrency",
            "2",
        ],
    )
    benchmark_delivery.main()
    result = json.loads(capsys.readouterr().out)
    one, many = result["paired"]
    assert one["directory"]["bytes"] < many["directory"]["bytes"]
    assert one["workspace"]["bytes"] == many["workspace"]["bytes"]
    assert many["workspace"]["samples"] == 2
    assert len(many["workspace"]["observations_ms"]) == 2
    assert many["first_page"]["bytes"] < many["all_contracts"]["bytes"]
    assert result["evaluation_preview"]["samples"] == 4


def test_each_worker_can_use_an_independent_authenticated_session(monkeypatch, capsys):
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "benchmark.py",
            "--distinct-users",
            "--scenario",
            "mixed",
            "--samples",
            "40",
            "--requests",
            "10",
            "--concurrency",
            "3",
        ],
    )
    benchmark.main()
    result = json.loads(capsys.readouterr().out)
    assert result["users"] == result["concurrency"] == 3
    assert result["statuses"] == {"200": 10}
    assert result["visible_jc"] == 40
    assert result["read_p95_ms"] > 0 and result["write_p95_ms"] > 0


def row(p95, *, errors=0, rps=50.0, requests=150):
    return {
        "p95_ms": p95,
        "p99_ms": p95 + 5,
        "errors": errors,
        "rps": rps,
        "statuses": {"200": requests},
        "requests": requests,
    }


def evidence(tmp_path, **overrides):
    base = dict(
        scenario="mixed",
        requests=150,
        statuses={"200": 150},
        passed=True,
        errors=0,
        p95_ms=200,
        attempts=verify.PERF_ATTEMPTS,
        p95_ms_all=[200] * verify.PERF_ATTEMPTS,
    )
    path = tmp_path / "mixed-http.log"
    path.write_text(json.dumps({**base, **overrides}), encoding="utf8")
    return path


def test_fastest_attempt_decides_latency_and_the_spread_stays_visible():
    result = benchmark.summarize([row(412.57), row(324.32), row(380.0)], 400, 0)
    assert result["p95_ms"] == 324.32
    assert result["p95_ms_all"] == [412.57, 324.32, 380.0]
    assert result["attempts"] == 3
    assert result["passed"] is True


def test_a_real_regression_still_fails_because_every_attempt_is_slow():
    result = benchmark.summarize([row(412.57), row(430.1), row(455.0)], 400, 0)
    assert result["p95_ms"] == 412.57
    assert result["passed"] is False


def test_one_failed_attempt_fails_the_gate_even_when_another_is_fast():
    result = benchmark.summarize([row(300.0), row(310.0, errors=2)], 400, 0)
    assert result["errors"] == 2
    assert result["passed"] is False


def test_throughput_floor_is_judged_on_the_same_attempt():
    assert benchmark.summarize([row(200.0, rps=10.0)], 400, 20.0)["passed"] is False
    assert benchmark.summarize([row(200.0, rps=30.0)], 400, 20.0)["passed"] is True


@pytest.mark.parametrize("attempts", ["0", "10", "-1"])
def test_attempts_outside_the_supported_range_never_start_a_measurement(
    monkeypatch, attempts
):
    monkeypatch.setattr(sys, "argv", ["benchmark.py", "--attempts", attempts])
    monkeypatch.setattr(
        benchmark, "run_once", lambda args: pytest.fail("must not measure")
    )
    with pytest.raises(SystemExit) as outcome:
        benchmark.main()
    assert outcome.value.code == 2


def test_evidence_must_show_every_attempt_and_its_fastest_one(tmp_path):
    assert verify.check_benchmark(evidence(tmp_path), "mixed", 150)["p95_ms"] == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"p95_ms": 300},
        {"attempts": 1, "p95_ms_all": [200]},
        {"attempts": verify.PERF_ATTEMPTS + 1},
        {"p95_ms_all": [200] * (verify.PERF_ATTEMPTS - 1)},
    ],
)
def test_evidence_that_hides_the_attempts_is_rejected(tmp_path, overrides):
    with pytest.raises(ValueError):
        verify.check_benchmark(evidence(tmp_path, **overrides), "mixed", 150)
