"""A failed or incomplete verification must be distinguishable from a release pass."""

import json
from pathlib import Path
import re
import subprocess
import struct
import sys
import zlib

import pytest

from scripts import verify


def read_report(out):
    return json.loads((out / "summary.json").read_text(encoding="utf8"))


@pytest.fixture
def out(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", tmp_path / "reports")
    return verify.OUT


def test_launch_failure_is_terminal(out, monkeypatch):
    missing = out.parent / "synthetic-private-path"
    monkeypatch.setattr(verify, "commands", lambda: [("frontend-lint", [str(missing)])])
    assert verify.verify() == 1
    report = read_report(out)
    assert report["status"] == "failed" and report["finished"]
    assert report["steps"][-1]["name"] == "frontend-lint"
    assert report["steps"][-1]["code"] != 0
    assert "synthetic-private-path" not in json.dumps(report)


def test_interrupt_is_terminal(out, monkeypatch):
    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(verify.subprocess, "Popen", interrupt)
    with pytest.raises(KeyboardInterrupt):
        verify.verify()
    report = read_report(out)
    assert report["status"] == "failed" and report["finished"]
    assert report["steps"][-1]["code"] == 130


def screenshot(width):
    """Generate a single row of grayscale pixels without a browser dependency."""

    def chunk(tag, data):
        return (
            struct.pack(">I", len(data))
            + tag
            + data
            + struct.pack(">I", zlib.crc32(tag + data))
        )

    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", width, 1, 8, 0, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(bytes(width + 1)))
        + chunk(b"IEND", b"")
    )


def valid_evidence(out, skip=None):
    (out / "screenshots").mkdir(exist_ok=True)
    for view in ("dashboard", "setup", "result"):
        for width in (390, 1440):
            name = f"{view}-{width}.png"
            if name != skip:
                (out / "screenshots" / name).write_bytes(screenshot(width))
    for suite in verify.SUITES:
        (out / f"{suite}.xml").write_text(
            '<testsuites><testsuite tests="1" skipped="0" failures="0" errors="0">'
            f'<testcase classname="checks" name="{suite}"/></testsuite></testsuites>'
        )
    (out / "coverage.xml").write_text('<coverage lines-covered="9" lines-valid="10"/>')
    for name, scenario, requests in (
        ("dashboard", "dashboard", 40),
        ("mixed-http", "mixed", 150),
    ):
        (out / f"{name}.log").write_text(
            json.dumps(
                dict(
                    scenario=scenario,
                    requests=requests,
                    statuses={"200": requests},
                    passed=True,
                    errors=0,
                    p95_ms=200,
                    attempts=verify.PERF_ATTEMPTS,
                    p95_ms_all=[200] * verify.PERF_ATTEMPTS,
                )
            )
        )
    base = "/api/voice/projects/{project_id}/contracts/1"
    rows = [
        dict(endpoint=base + suffix, validated_responses=60, errors=0)
        for suffix in ("", "/calls?scope=risk", "/intents")
    ]
    (out / "voice-http.json").write_text(
        json.dumps(dict(requests_per_endpoint=60, results=rows))
    )


@pytest.mark.parametrize(
    "bad",
    [
        "coverage-missing",
        "coverage-empty",
        "coverage-low",
        "dashboard-empty",
        "mixed-failed",
        "voice-missing",
        "voice-duplicate",
        "voice-incomplete",
        "screenshots-stale",
        "screenshots-width",
        "screenshots-truncated",
    ],
)
def test_bad_evidence_then_successful_retry(out, monkeypatch, bad):
    images = out / "screenshots"
    images.mkdir(parents=True)
    (images / "unrelated.png").write_bytes(b"keep")
    (images / "result-390.png").write_bytes(screenshot(390))

    def commands():
        valid_evidence(out, "result-390.png" if bad == "screenshots-stale" else None)
        if bad == "screenshots-width":
            (images / "setup-1440.png").write_bytes(screenshot(390))
        if bad == "screenshots-truncated":
            (images / "result-390.png").write_bytes(screenshot(390)[:-5])
        if bad == "coverage-missing":
            (out / "coverage.xml").unlink()
        if bad == "coverage-empty":
            (out / "coverage.xml").write_text(
                '<coverage lines-covered="0" lines-valid="0"/>'
            )
        if bad == "coverage-low":
            (out / "coverage.xml").write_text(
                '<coverage lines-covered="8" lines-valid="10"/>'
            )
        if bad == "dashboard-empty":
            (out / "dashboard.log").write_text("")
        if bad == "mixed-failed":
            path = out / "mixed-http.log"
            path.write_text(
                json.dumps({**json.loads(path.read_text()), "passed": False})
            )
        if bad.startswith("voice"):
            path = out / "voice-http.json"
            voice = json.loads(path.read_text())
            if bad == "voice-missing":
                voice["results"].pop()
            if bad == "voice-duplicate":
                voice["results"][2] = voice["results"][0]
            if bad == "voice-incomplete":
                voice["results"][1]["validated_responses"] = 59
            path.write_text(json.dumps(voice))
        for suite in verify.SUITES:
            yield suite, [sys.executable, "-c", "pass"]

    monkeypatch.setattr(verify, "commands", commands)
    assert verify.verify() == 1
    result = read_report(out)
    assert result["status"] == "failed" and result["finished"]
    assert bad.split("-")[0] in result["reason"]
    bad = "none"
    assert verify.verify() == 0
    result = read_report(out)
    assert result["status"] == "passed" and "reason" not in result
    assert (images / "unrelated.png").read_bytes() == b"keep"
    assert result["coverage_percent"] == 90 and result["distinct_tests"] == 5


@pytest.fixture(scope="module")
def planning_tap():
    root = Path(__file__).resolve().parents[1]
    return [
        subprocess.run(
            [
                "node",
                "--experimental-strip-types",
                "--test",
                "--test-reporter=tap",
                path,
            ],
            cwd=root,
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        for path in (
            "frontend/scripts/test-planner.mjs",
            "frontend/scripts/test-model-draft.mjs",
        )
    ]


def run_planning(out, monkeypatch, tap):
    def commands():
        yield "planning-rules", [sys.executable, "-c", f"print({tap!r})"]
        valid_evidence(out)
        for suite in verify.SUITES:
            yield suite, [sys.executable, "-c", "pass"]

    monkeypatch.setattr(verify, "commands", commands)
    status = verify.verify()
    return status, read_report(out)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "repeated",
        "skipped",
        "todo",
        "cancelled",
        "empty",
        "substitute",
        "duplicate",
        "truncated",
        "plan",
        "pass",
        "unreported",
    ],
)
def test_planning_rules_require_both_named_suites(
    out, monkeypatch, planning_tap, fault
):
    planner, model = planning_tap
    first, second = re.findall(r"^ok \d+ - (.+)$", model, re.M)[:2]
    broken = {
        "missing": "",
        "repeated": planner,
        "skipped": model.replace("# skipped 0", "# skipped 1"),
        "todo": model.replace("# todo 0", "# todo 1"),
        "cancelled": model.replace("# cancelled 0", "# cancelled 1"),
        "empty": (
            "TAP version 13\nok 1 - scripts/test-model-draft.mjs\n1..1\n"
            "# tests 1\n# suites 0\n# pass 1\n# fail 0\n# cancelled 0\n# skipped 0\n# todo 0\n"
        ),
        "substitute": model.replace(first, "unrelated"),
        "duplicate": model.replace(second, first),
        "truncated": model.split("# todo", 1)[0],
        "plan": re.sub(r"(?m)^1\.\.\d+$", "1..1", model),
        "pass": re.sub(r"(?m)^# pass \d+$", "# pass 1", model),
        "unreported": model.replace("ok 1 - ", "not ok 1 - "),
    }[fault]
    assert broken != model
    status, result = run_planning(out, monkeypatch, planner + broken)
    assert status == 1 and result["status"] == "failed"
    assert result["steps"][-1]["name"] == "planning-rules"
    assert result["steps"][-1]["code"] and "planning-rules" in result["reason"]


def test_planning_rules_report_retains_additional_cases(out, monkeypatch, planning_tap):
    planner, model = planning_tap
    count = int(re.search(r"(?m)^# tests (\d+)$", model)[1])
    extra = count + 1
    model = model.replace(
        f"1..{count}\n", f"# Subtest: 新增\nok {extra} - 新增\n1..{extra}\n"
    )
    for key in ("tests", "pass"):
        model = model.replace(f"# {key} {count}\n", f"# {key} {extra}\n")
    status, result = run_planning(out, monkeypatch, planner + model)
    assert status == 0 and result["status"] == "passed"
    assert result["planning_rules"]["model-draft"] == extra
    assert result["planning_rules"]["planner"] == len(
        re.findall(r"^ok ", planner, re.M)
    )
    assert result["executions"] == result["distinct_tests"] == 5
