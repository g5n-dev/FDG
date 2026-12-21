"""Rehearse the contributor launch with an isolated reloader and a local Node stand-in."""

import os
import shutil
import signal
import socket
import subprocess
import sys

import pytest

from tests.test_onboarding_closure import ROOT, check_launch, inherited  # noqa: F401


@pytest.mark.usefixtures("inherited")
def test_implementation_guide_uses_isolated_contributor_workspace(
    tmp_path, monkeypatch
):
    guide = (ROOT / "DEVELOPMENT.md").read_text()
    commands = [line for line in guide.splitlines() if line.endswith("make dev")]
    assert len(commands) == 1
    project = tmp_path / "new contributor"
    workspace = check_launch(commands[0], project, monkeypatch)
    assert str(workspace.relative_to(project) / "initial-accounts.txt") in guide


@pytest.fixture
def rehearsal(tmp_path):
    # Keep data and the watched source tree entirely inside the isolated copy.
    for name in ("fdg", "frontend", "scripts"):
        (tmp_path / name).mkdir()
    shutil.copyfile(ROOT / "scripts/dev.py", tmp_path / "scripts/dev.py")
    (tmp_path / "fdg/__init__.py").touch()
    (tmp_path / "fdg/main.py").write_text(
        """from fastapi import FastAPI
from pathlib import Path
import os
import time

time.sleep(0.25)
app = FastAPI()

@app.get('/api/health')
def health():
    status = os.getenv('FAKE_HEALTH', 'ok')
    if status == 'ok':
        Path('api-ready').touch()
    return {'status': status}
"""
    )
    node = tmp_path / "node"
    node.write_text(
        "#!/bin/sh\n"
        "if test -f ../api-ready; then echo ready; else echo premature; fi > ../page\n"
    )
    node.chmod(0o700)
    return tmp_path


def launch(work, api, page, health="ok"):
    # Bound the negative rehearsal without changing the production timeout.
    cmd = [
        sys.executable,
        "-B",
        "-c",
        "from scripts import dev; dev.API_START_TIMEOUT = 2; raise SystemExit(dev.main())",
    ]
    env = dict(
        HOME=str(work),
        PATH=str(work) + os.pathsep + os.environ["PATH"],
        FDG_DATA_DIR=str(work / "data"),
        FDG_REPLAY_CHANNELS_FILE="",
        FDG_PORT=str(api),
        PORT=str(page),
        FAKE_HEALTH=health,
        PYTHONDONTWRITEBYTECODE="1",
    )
    proc = subprocess.Popen(
        cmd,
        cwd=work,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    )
    try:
        output, _ = proc.communicate(timeout=12)
    except subprocess.TimeoutExpired:
        os.killpg(proc.pid, signal.SIGKILL)
        proc.communicate()
        raise
    return proc.returncode, output


def ports():
    with socket.socket() as api, socket.socket() as page:
        for sock in (api, page):
            sock.bind(("127.0.0.1", 0))
        return api.getsockname()[1], page.getsockname()[1]


@pytest.mark.parametrize(
    "conflict", ["same", "occupied", "api-busy", "zero", "invalid"]
)
def test_dev_rejects_conflicts_before_launch(rehearsal, conflict):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        api, page = ports()
        if conflict == "same":
            page = api
        if conflict == "occupied":
            page = busy.getsockname()[1]
        if conflict == "api-busy":
            api = busy.getsockname()[1]
        if conflict == "zero":
            api = 0
        if conflict == "invalid":
            api = "bad"
        code, output = launch(rehearsal, api, page)
        assert code and "端口" in output and "Traceback" not in output
        assert not (rehearsal / "page").exists()
        assert not (rehearsal / "api-ready").exists()


def test_dev_waits_for_healthy_api_before_opening_the_page(rehearsal):
    launch(rehearsal, *ports())
    assert (rehearsal / "page").read_text().strip() == "ready"


def test_dev_stops_unhealthy_reloader_then_allows_retry(rehearsal):
    api, page = ports()
    code, output = launch(rehearsal, api, page, health="unavailable")
    assert code and "API" in output and "unavailable" not in output
    assert not (rehearsal / "page").exists()
    launch(rehearsal, api, page)
    assert (rehearsal / "page").read_text().strip() == "ready"


def test_dev_refuses_file_as_workspace_without_changing_it(rehearsal):
    target = rehearsal / "data"
    target.write_text("preserve")
    code, output = launch(rehearsal, *ports())
    assert code and "数据目录" in output
    assert target.read_text() == "preserve"
    assert not (rehearsal / "api-ready").exists()
    assert not (rehearsal / "page").exists()
