"""Rehearse the local verifier and CI evidence selection without building or uploading."""

import json
import re
import runpy
import shutil
import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from scripts.verify import SUITES

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/fdg-verify.yml"


def attempt(tmp_path, monkeypatch, ci, capture):
    # Run the real CLI against an isolated project. Only the subprocess is a stub.
    script = tmp_path / "scripts/verify.py"
    script.parent.mkdir(exist_ok=True)
    shutil.copyfile(ROOT / "scripts/verify.py", script)
    outputs = tmp_path / "step-outputs"
    outputs.write_text("")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(outputs))
    if ci:
        monkeypatch.setenv("FDG_CI_EVIDENCE", "1")
    else:
        monkeypatch.delenv("FDG_CI_EVIDENCE", raising=False)
    monkeypatch.setattr(sys, "argv", [str(script)])

    def fail(*args, env, **kwargs):
        screenshots = Path(env["FDG_TEST_SCREENSHOTS"])
        assert screenshots.is_relative_to(tmp_path)
        if capture:
            screenshots.mkdir(parents=True, exist_ok=True)
            (screenshots / "result-390.png").write_text("current")
            (screenshots / "unrelated.png").write_text("unrelated")
            (screenshots.parent / "other.xml").write_text("unrelated")
            (screenshots.parent / "backend.xml").write_text("current")
        job = MagicMock()
        job.stdout = ["synthetic failure\n"]
        job.returncode = 7
        job.__enter__.return_value = job
        return job

    monkeypatch.setattr("subprocess.Popen", fail)
    with pytest.raises(SystemExit) as outcome:
        runpy.run_path(str(script), run_name="__main__")
    assert outcome.value.code == 1
    return outputs.read_text().strip()


def selected(workflow, folder):
    upload = workflow.split("uses: actions/upload-artifact@", 1)[1]
    block = re.search(r"^ +path: \|\n((?: {12}[^\n]+\n)+)", upload, re.MULTILINE)
    assert block
    prefix = "${{ steps.verify.outputs.evidence }}/"
    entries = [line.strip() for line in block[1].splitlines()]
    assert all(entry.startswith(prefix) for entry in entries)
    patterns = {entry.removeprefix(prefix) for entry in entries}
    assert patterns == {
        "summary.json",
        "replay-sandbox.json",
        "coverage.xml",
        "backend.log",
        "dashboard.log",
        "mixed-http.log",
        *(f"{suite}.xml" for suite in SUITES),
        *(
            f"screenshots/{view}-{width}.png"
            for view in ("dashboard", "setup", "result")
            for width in (390, 1440)
        ),
    }
    return {
        str(f.relative_to(folder)) for pattern in patterns for f in folder.glob(pattern)
    }


def test_ci_only_retains_current_allowlisted_verification_evidence(
    tmp_path, monkeypatch
):
    workflow = WORKFLOW.read_text()
    local = tmp_path / "artifacts/verify"
    (local / "screenshots").mkdir(parents=True)
    for name in ("screenshots/result-390.png", "old-run.xml", "unrelated.txt"):
        (local / name).write_text("previous")
    first = attempt(tmp_path, monkeypatch, True, True)
    assert first.startswith("evidence=")
    folder = Path(first.removeprefix("evidence="))
    assert folder.parent == tmp_path and folder != local
    assert selected(workflow, folder) == {
        "summary.json",
        "screenshots/result-390.png",
        "backend.xml",
    }
    assert (folder / "screenshots/result-390.png").read_text() == "current"
    second = attempt(tmp_path, monkeypatch, True, False)
    assert second.startswith("evidence=") and first != second
    next_folder = Path(second.removeprefix("evidence="))
    assert selected(workflow, next_folder) == {"summary.json"}
    assert json.loads((next_folder / "summary.json").read_text())["status"] == "failed"
    for name in ("screenshots/result-390.png", "old-run.xml", "unrelated.txt"):
        assert (local / name).read_text() == "previous"


def test_ci_setup_failure_has_no_evidence_fallback():
    workflow = WORKFLOW.read_text()
    assert "always() && steps.verify.outputs.evidence != ''" in workflow
    assert "id: verify" in workflow and 'FDG_CI_EVIDENCE: "1"' in workflow
    assert "artifacts/verify/" not in workflow


def test_local_verify_preserves_standard_report_directory(tmp_path, monkeypatch):
    assert not attempt(tmp_path, monkeypatch, False, False)
    report = json.loads((tmp_path / "artifacts/verify/summary.json").read_text())
    assert report["status"] == "failed" and report["steps"][0]["code"] == 7
