"""Contributor shell commands must keep the synthetic workspace and preview channels together."""

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from fdg.replay_notify import channels

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def inherited(tmp_path, monkeypatch):
    config = tmp_path / "fake-channels.json"
    config.write_text(
        json.dumps(
            {
                "jc": [
                    {
                        "id": "synthetic",
                        "name": "演练群",
                        "kind": "feishu",
                        "token": "offline-example",
                    }
                ]
            }
        )
    )
    config.chmod(0o600)
    monkeypatch.setenv("FDG_REPLAY_CHANNELS_FILE", str(config))
    monkeypatch.setenv("FDG_DATA_DIR", str(tmp_path / "previous"))
    assert [c["id"] for c in channels("jc") if c["mode"] == "live"] == ["synthetic"]


def check_launch(line, base, monkeypatch, expected=None):
    args = shlex.split(line, comments=True)
    assert args[-2:] in (["make", "start"], ["make", "dev"])
    with monkeypatch.context() as env:
        for item in args[:-2]:
            k, v = item.split("=", 1)
            env.setenv(k, v.replace("$PWD", str(base)))
        data = Path(os.environ["FDG_DATA_DIR"])
        if expected:
            assert data == expected
        else:
            assert data.is_relative_to(base / "var") and data != base / "var"
        available = channels("jc")
        assert available and all(c["mode"] == "preview" for c in available)
        return data


@pytest.mark.parametrize(
    "doc",
    (
        "README.md",
        "README.en.md",
        "CONTRIBUTING.md",
        "docs/first-run.md",
        "manual/scenario-first-run.md",
        "manual/10-replay.md",
        "manual/06-engineering.md",
    ),
)
def test_documented_first_runs_isolate_data_and_delivery(
    doc, inherited, tmp_path, monkeypatch
):
    blocks = re.findall(r"```sh\n(.*?)```", (ROOT / doc).read_text(), re.DOTALL)
    commands = [
        line
        for block in blocks
        for line in block.splitlines()
        if re.search(r"\bmake (start|dev)\b", line)
    ]
    assert commands
    locations = [
        check_launch(cmd, tmp_path / "new contributor", monkeypatch) for cmd in commands
    ]
    assert len(set(locations)) == len(commands)


def test_saved_replay_demo_restart_remains_preview_only(
    inherited, tmp_path, monkeypatch
):
    target = tmp_path / "演练 'example'"
    proc = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/replay_demo.py"),
            "--workspace",
            str(target),
        ],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    report = json.loads((target / "walkthrough.json").read_text())
    assert (report["local_events"], report["preview_deliveries"]) == (1, 2)
    (line,) = [
        s.removeprefix("启动命令  ")
        for s in proc.stdout.splitlines()
        if s.startswith("启动命令  ")
    ]
    check_launch(line, tmp_path, monkeypatch, target)
    assert not (tmp_path / "previous").exists()


def test_existing_replay_workspace_never_starts_after_seed_failure(tmp_path):
    target = tmp_path / "replay-example"
    target.mkdir()
    marker = target / "marker"
    marker.write_text("keep")
    result = subprocess.run(
        [
            sys.executable,
            str(ROOT / "scripts/replay_demo.py"),
            "--workspace",
            str(target),
        ],
        check=False,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 2 and "演示目录已存在" in result.stderr
    assert "启动命令" not in result.stdout
    assert list(target.iterdir()) == [marker] and marker.read_text() == "keep"
    lines = (ROOT / "manual/10-replay.md").read_text().splitlines()
    (idx,) = [
        i
        for i, line in enumerate(lines)
        if line.startswith(".venv/bin/python scripts/replay_demo.py --workspace ")
    ]
    seed = shlex.split(lines[idx])
    assert seed[-1] == "&&", (
        "A failed demo setup must stop before starting the old workspace."
    )
    assert shlex.split(lines[idx + 1])[0] == f"FDG_DATA_DIR=$PWD/{seed[-2]}"


def test_data_guide_uses_the_same_workspace_when_enabling_a_local_model(
    inherited, tmp_path, monkeypatch
):
    guide = (ROOT / "manual/01-data.md").read_text()
    first, optional = re.findall(r"```sh\n(.*?)```", guide, re.DOTALL)
    assert "pip install -r requirements.txt" not in first
    workspace = check_launch(first.strip(), tmp_path, monkeypatch)
    assert str(workspace.relative_to(tmp_path) / "initial-accounts.txt") in guide
    assert "FDG_MODEL_ENDPOINTS_JC=" in optional
    assert check_launch(optional.strip(), tmp_path, monkeypatch) == workspace
