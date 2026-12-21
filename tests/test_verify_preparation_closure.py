"""A contributor must never be told that stale or incomplete evidence passed."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET

import pytest

from scripts import verify
from scripts.verify import check_suite


ROOT = Path(__file__).resolve().parents[1]


def worker(path, body):
    path.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
    path.chmod(0o700)


@pytest.fixture
def checkout(tmp_path):
    """Only the real Make and verifier run. Installation and linting stay offline."""
    work = tmp_path / "FDG 独立副本"
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("scripts", "frontend/scripts", ".venv/bin"):
        (work / name).mkdir(parents=True)
    for name in (
        "Makefile",
        "scripts/verify.py",
        "scripts/check_python_install.py",
        "frontend/scripts/check-install.mjs",
    ):
        shutil.copyfile(ROOT / name, work / name)
    for name in (
        "requirements-dev.lock",
        "requirements-dev.txt",
        "requirements.txt",
    ):
        (work / name).touch()
    (work / "frontend/package-lock.json").write_text(
        '{"lockfileVersion":3,"packages":{"":{}}}'
    )
    # The npm stand-in cannot validate the manifest. Give downstream
    # browser and lint probes a valid project with no direct dependencies.
    (work / "frontend/package.json").write_text('{"private":true}')
    worker(tools / "uv", '[ "$BREAK_AT" != "python" ] || exit 41')
    worker(
        tools / "npm",
        '[ "$BREAK_AT" != "node" ] || exit 42\nmkdir -p frontend/node_modules',
    )
    worker(
        work / ".venv/bin/python",
        """
case "$1:$2" in
    -m:playwright) printf "%s\\n" "$*" > browser-command; [ "$BREAK_AT" != "browser" ] || exit 43 ;;
    -c:*chromium.launch*) echo launched > browser-launch; [ "$BREAK_AT" != "launch" ] || exit 46 ;;
    -m:ruff) echo synthetic-lint; exit 44 ;;
    -IB:scripts/check_python_install.py|scripts/verify.py:*) exec "$PYTHON" "$@" ;;
    scripts/check_replay_sandbox.py:*)
        # The preparation contract must not depend on the host's sandbox
        # policy. Synthesize a passing verdict; the real probe branches are
        # pinned separately in test_replay_sandbox_probe.py.
        out=""
        prev=""
        for arg in "$@"; do
            [ "$prev" = "--out" ] && out="$arg"
            prev="$arg"
        done
        if [ -n "$out" ]; then
            mkdir -p "$(dirname "$out")"
            printf '{"available": true, "failure": "", "hint": ""}\\n' > "$out"
        fi
        echo "受限回放环境可用"
        exit 0 ;;
    *) exit 45 ;;
esac
""",
    )

    def invoke(stage, ci=False):
        env = dict(
            HOME=str(tmp_path),
            PATH=str(tools) + os.pathsep + os.environ["PATH"],
            PYTHON=sys.executable,
            BREAK_AT=stage,
            PYTHONDONTWRITEBYTECODE="1",
            UV_OFFLINE="1",
            npm_config_offline="true",
            PIP_NO_INDEX="1",
        )
        if ci:
            outputs = tmp_path / "runner-output"
            outputs.write_text("")
            env.update(
                RUNNER_TEMP=str(tmp_path),
                GITHUB_OUTPUT=str(outputs),
                FDG_CI_EVIDENCE="1",
            )
        result = subprocess.run(
            ["make", "verify", *(["VERIFY_SETUP=ci"] if ci else [])],
            cwd=work,
            env=env,
            text=True,
            capture_output=True,
            timeout=20,
        )
        assert result.returncode != 0, result.stdout
        if ci:
            manifest = outputs.read_text().strip()
            assert manifest.startswith("evidence="), result.stderr
            destination = Path(manifest.removeprefix("evidence="))
            assert destination.parent == tmp_path
        else:
            destination = work / "artifacts/verify"
        return destination, json.loads((destination / "summary.json").read_text())

    return work, invoke


@pytest.mark.parametrize("stage", ["python", "node", "browser"])
@pytest.mark.parametrize("ci", [False, True])
def test_preparation_failure_supersedes_old_success_and_allows_retry(
    checkout, stage, ci
):
    work, invoke = checkout
    local = work / "artifacts/verify"
    local.mkdir(parents=True)
    (local / "summary.json").write_text('{"status": "passed", "previous": true}')
    (local / "backend.xml").write_text("previous")
    (local / "keep.txt").write_text("unrelated")
    start, report = invoke(stage, ci)
    assert report["status"] == "failed" and "previous" not in report
    assert report["started"] <= report["finished"] and not report["tests"]
    assert report["steps"][-1]["name"] == (
        "browser-setup" if stage == "browser" else "setup"
    )
    assert report["steps"][-1]["code"] != 0 and not (start / "backend.xml").exists()
    assert str(work) not in json.dumps(report)

    # After restoring preparation, only the current failure should appear.
    again, retry = invoke("lint", ci)
    assert retry["status"] == "failed" and retry["finished"]
    assert [(s["name"], s["code"]) for s in retry["steps"]] == [
        ("setup", 0),
        ("browser-setup", 0),
        ("replay-sandbox", 0),
        ("python-lint", 44),
    ]
    browser = (work / "browser-command").read_text().strip().split()
    assert ("--with-deps" in browser) == ci
    assert browser[-2:] == ["chromium", "--only-shell"]
    assert "synthetic-lint" in (again / "python-lint.log").read_text()
    assert (local / "keep.txt").read_text() == "unrelated"
    if ci:
        assert start != again and (local / "backend.xml").read_text() == "previous"
        assert json.loads((local / "summary.json").read_text())["previous"]


@pytest.mark.parametrize("failure", ["browser", "launch"])
def test_local_browser_preparation_rechecks_cache_and_launch_on_every_run(
    checkout, failure
):
    work, invoke = checkout
    _, initial = invoke("lint")
    assert initial["steps"][-1]["name"] == "python-lint"
    # Old worktrees can carry a marker even after the separate browser cache
    # has been removed or its shell executable has gone missing.
    (work / ".venv/.fdg-browser").touch()
    (work / "browser-command").unlink()
    (work / "browser-launch").unlink(missing_ok=True)
    _, failed = invoke(failure)
    assert failed["status"] == "failed"
    assert [(step["name"], step["code"] == 0) for step in failed["steps"]] == [
        ("setup", True),
        ("browser-setup", False),
    ]
    assert (work / "browser-command").is_file()
    assert (work / "browser-launch").is_file() == (failure == "launch")
    (work / "browser-launch").unlink(missing_ok=True)
    _, recovered = invoke("lint")
    assert (work / "browser-launch").is_file()
    assert [(step["name"], step["code"]) for step in recovered["steps"]] == [
        ("setup", 0),
        ("browser-setup", 0),
        ("replay-sandbox", 0),
        ("python-lint", 44),
    ]


@pytest.mark.parametrize(
    "problem",
    [
        "cancelled-counts",
        "negative-failures",
        "nested-failure",
        "empty-suite",
        "blank-name",
    ],
)
def test_each_junit_group_must_reconcile_before_aggregation(tmp_path, problem):
    root = ET.Element("testsuites")
    groups = [
        ET.SubElement(
            root, "testsuite", tests="1", skipped="0", failures="0", errors="0"
        )
        for _ in range(2)
    ]
    for suite, name in zip(groups, ("narrow", "wide"), strict=True):
        ET.SubElement(suite, "testcase", classname="render", name=name)
    path = tmp_path / "report.xml"
    ET.ElementTree(root).write(path)
    assert check_suite(path)[0]["tests"] == 2
    first, second = groups
    if problem == "cancelled-counts":
        first.set("tests", "2")
        second.set("tests", "0")
    if problem == "negative-failures":
        first.set("failures", "1")
        second.set("failures", "-1")
    if problem == "nested-failure":
        nested = ET.SubElement(
            first, "testsuite", tests="1", skipped="0", failures="1", errors="0"
        )
        failed = ET.SubElement(nested, "testcase", classname="render", name="recovery")
        ET.SubElement(failed, "failure")
    if problem == "empty-suite":
        first.clear()
        first.attrib.update(tests="0", skipped="0", failures="0", errors="0")
    if problem == "blank-name":
        first.find("testcase").set("name", " ")
    ET.ElementTree(root).write(path)
    with pytest.raises(ValueError):
        check_suite(path)


def test_ci_preparation_happens_inside_the_reported_step():
    workflow = (ROOT / ".github/workflows/fdg-verify.yml").read_text()
    before, job = workflow.split("- id: verify", 1)
    assert "run: make setup" not in before
    assert "playwright install" not in before
    assert "run: make verify VERIFY_SETUP=ci" in job
    assert 'FDG_CI_EVIDENCE: "1"' in job


def test_experiment_recovery_runs_once_per_renderer(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    scenario = "tests/browser/test_experiment_recovery_handoff.py"
    path = tmp_path / scenario
    path.parent.mkdir(parents=True)
    path.touch()
    for mode in (None, "local", "ci"):
        checks = dict(verify.steps(mode))
        for suite in ("compatibility", "next-browser"):
            assert checks[suite].count(scenario) == 1, (mode, suite)


def test_local_and_ci_preparation_keep_all_the_same_downstream_checks(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", tmp_path / "isolated reports")
    shared = tmp_path / "tests/browser/test_fixture.py"
    shared.parent.mkdir(parents=True)
    shared.touch()
    local, ci = (list(verify.steps(mode)) for mode in ("local", "ci"))
    assert local[0] == ci[0] == ("setup", ["make", "setup"])
    assert local[1][0] == ci[1][0] == "browser-setup"
    assert "--with-deps" in ci[1][1] and "--with-deps" not in local[1][1]
    assert local[2:] == ci[2:] == list(verify.steps(None))
    checks = dict(local[2:])
    assert "tests/browser/test_fixture.py" in checks["next-browser"]
    assert "--cov-fail-under=90" in checks["backend"]
    assert {
        arg
        for command in checks.values()
        for arg in command
        if arg.startswith("--junitxml=")
    } == {f"--junitxml={verify.OUT}/{suite}.xml" for suite in verify.SUITES}
    assert {"voice-http", "mixed-http", "dashboard", "next-build"} <= checks.keys()


def test_watch_starts_even_when_the_first_install_would_fail(checkout):
    work, _ = checkout
    preview = subprocess.run(
        ["make", "-n", "watch"],
        cwd=work,
        env={"HOME": str(work), "PATH": os.environ["PATH"]},
        capture_output=True,
        text=True,
        check=True,
    )
    lines = preview.stdout.strip().splitlines()
    assert len(lines) == 1 and lines[0].endswith("scripts/verify.py --watch")


def test_invalid_manifest_never_reaches_browser_even_if_installer_succeeds(checkout):
    work, invoke = checkout
    manifest = work / "frontend/package.json"
    valid = manifest.read_text()
    manifest.write_text("")
    _, failed = invoke("lint")
    assert failed["status"] == "failed"
    assert [step["name"] for step in failed["steps"]] == ["setup"]
    assert failed["steps"][0]["code"] != 0
    assert not (work / "frontend/node_modules/.fdg-ready").exists()
    assert not (work / "browser-launch").exists()
    manifest.write_text(valid)
    _, recovered = invoke("lint")
    assert [(step["name"], step["code"]) for step in recovered["steps"]] == [
        ("setup", 0),
        ("browser-setup", 0),
        ("replay-sandbox", 0),
        ("python-lint", 44),
    ]


@pytest.mark.parametrize("change", ["replace", "remove", "add"])
def test_verify_rejects_changed_inputs_before_certifying_then_recovers(
    tmp_path, monkeypatch, change
):
    """All five suites can pass against a checkout that has since changed."""
    from tests.test_verify_recovery_closure import read_report, valid_evidence

    out = tmp_path / "artifacts/verify"
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", out)
    page = tmp_path / "frontend/components/Editor.tsx"
    page.parent.mkdir(parents=True)
    page.write_text("const version = 1")
    lock = tmp_path / "requirements-dev.lock"
    lock.write_text("fixture")
    extra = tmp_path / "tests/test_added.py"
    extra.parent.mkdir()
    build = tmp_path / "frontend/out-verify/index.html"
    build.parent.mkdir()

    def steps(_):
        valid_evidence(out)
        for suite in verify.SUITES:
            yield suite, [sys.executable, "-c", "pass"]
        # Replacing generated output is normal. An edit after browser checks
        # must invalidate this run even if file length and mtime are restored.
        build.write_text("new export")
        if change == "replace":
            stat = page.stat()
            replacement = page.with_suffix(".new")
            replacement.write_text("const version = 2")
            os.utime(replacement, ns=(stat.st_atime_ns, stat.st_mtime_ns))
            replacement.replace(page)
        elif change == "remove":
            lock.unlink()
        elif change == "add":
            extra.write_text("def test_new(): pass")

    monkeypatch.setattr(verify, "steps", steps)
    assert verify.verify() == 1
    report = read_report(out)
    assert report["status"] == "failed" and report["finished"]
    assert "验收输入" in report["reason"] and "重新运行" in report["reason"]
    assert str(tmp_path) not in json.dumps(report)
    assert report["executions"] == 5 and all(not s["code"] for s in report["steps"])
    change = "stable"
    assert verify.verify() == 0
    retry = read_report(out)
    assert retry["status"] == "passed" and "reason" not in retry


@pytest.mark.parametrize("fail_on", [1, 2])
def test_verify_rejects_unreadable_input_snapshot(tmp_path, monkeypatch, fail_on):
    from tests.test_verify_recovery_closure import read_report, valid_evidence

    out = tmp_path / "artifacts/verify"
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", out)
    reads = 0

    def snapshot():
        nonlocal reads
        reads += 1
        if reads == fail_on:
            raise PermissionError(str(tmp_path / "private"))
        return {}

    def steps(_):
        valid_evidence(out)
        for suite in verify.SUITES:
            yield suite, [sys.executable, "-c", "pass"]

    monkeypatch.setattr(verify, "sources", snapshot)
    monkeypatch.setattr(verify, "steps", steps)
    assert verify.verify() == 1
    report = read_report(out)
    assert reads == fail_on and report["status"] == "failed" and report["finished"]
    assert len(report["steps"]) == (0 if fail_on == 1 else 5)
    assert "验收输入" in report["reason"] and "PermissionError" in report["reason"]
    assert str(tmp_path) not in json.dumps(report)
