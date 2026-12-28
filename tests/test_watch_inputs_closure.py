"""The contributor watcher must refresh results after changes to validation inputs."""

import os
from types import SimpleNamespace

import pytest

from scripts import verify


def test_watch_rechecks_documentation_and_ci_inputs_without_watching_generated_output(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    inputs = (
        "DEVELOPMENT.md",
        "README.md",
        "README.en.md",
        "CONTRIBUTING.md",
        "docs/first-run.md",
        "manual/10-replay.md",
        ".github/workflows/fdg-verify.yml",
        ".gitignore",
    )
    unrelated = (
        "var/README.md",
        "artifacts/verify/summary.json",
        "manual/intent-audit/iteration-log.md",
        "frontend/out-verify/index.html",
    )
    assert not verify.sources()
    for relative in inputs + unrelated:
        target = tmp_path / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("initial")

    before = verify.sources()
    assert {str(path.relative_to(tmp_path)) for path in before} == set(inputs)
    for relative in inputs:
        target = tmp_path / relative
        target.unlink()
        assert verify.sources() != before
        target.write_text("restored")
        before = verify.sources()
        assert target in before

    for relative in unrelated:
        (tmp_path / relative).write_text("generated")
    assert verify.sources() == before


@pytest.mark.parametrize(
    "relative",
    [
        "manual/intent-audit/probe_feishu_depth.py",
        "examples/booking-optimization.flow.yaml",
        "examples/delivery.json",
        "examples/outcomes.json",
    ],
)
def test_watch_rechecks_simulator_and_workflow_on_loss_and_recovery(
    tmp_path, monkeypatch, relative
):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    fixture = tmp_path / relative
    fixture.parent.mkdir(parents=True, exist_ok=True)
    fixture.write_text("original")
    log = tmp_path / "manual/intent-audit/iteration-log.md"
    log.parent.mkdir(parents=True, exist_ok=True)
    runs = []

    def check(args, *, cwd, check):
        assert args == ["make", "verify"] and cwd == tmp_path and not check
        runs.append(fixture.read_text() if fixture.exists() else None)
        return SimpleNamespace(returncode=int(not fixture.exists()))

    changes = iter(
        (
            fixture.unlink,
            lambda: fixture.write_text("repaired"),
            lambda: log.write_text("generated"),
        )
    )

    class Done(Exception):
        pass

    def wait(seconds):
        if seconds == 1:
            change = next(changes, None)
            if change is None:
                raise Done
            change()

    monkeypatch.setattr(verify, "time", SimpleNamespace(sleep=wait))
    monkeypatch.setattr(verify, "subprocess", SimpleNamespace(run=check))
    with pytest.raises(Done):
        verify.watch()
    assert runs == ["original", None, "repaired"]


def test_watch_detects_atomic_source_replacement_with_same_timestamp(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    target = tmp_path / "fdg/main.py"
    target.parent.mkdir()
    target.write_text("v1")
    original = target.stat()
    before = verify.sources()
    replacement = tmp_path / "new.py"
    replacement.write_text("v2")
    os.utime(replacement, ns=(original.st_atime_ns, original.st_mtime_ns))
    replacement.replace(target)
    assert target.stat().st_mtime_ns == original.st_mtime_ns
    assert verify.sources() != before
