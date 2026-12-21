"""Exercise the single-port entry point from an isolated first-run directory."""

import json
import os
import select
import socket
import subprocess
import sys
from contextlib import contextmanager
from http.client import HTTPConnection
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def start(project, port, folder):
    env = {
        "HOME": str(project),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
        "FDG_DATA_DIR": str(folder),
        "FDG_REPLAY_CHANNELS_FILE": "",
        "FDG_PORT": str(port),
    }
    process = subprocess.Popen(
        [sys.executable, "-B", "-m", "fdg"],
        cwd=project,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=8)


def port_number():
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def rejected(process, reason):
    output, errors = process.communicate(timeout=8)
    assert process.returncode != 0
    assert "http://127.0.0.1" not in output
    assert reason in errors and "Traceback" not in errors


@pytest.mark.parametrize("port", ["", "bad", "65536", "-1", "0"])
def test_start_refuses_invalid_port_before_creating_workspace(tmp_path, port):
    folder = tmp_path / "first run"
    with start(tmp_path, port, folder) as process:
        rejected(process, "FDG_PORT")
    assert not folder.exists()


@pytest.mark.parametrize("invalid", ["", "  ", "file"])
def test_start_rejects_unusable_directory_before_database_creation(tmp_path, invalid):
    (tmp_path / "file").write_text("unchanged")
    with start(tmp_path, port_number(), invalid) as process:
        rejected(process, "FDG_DATA_DIR")
    assert list(tmp_path.iterdir()) == [tmp_path / "file"]
    assert (tmp_path / "file").read_text() == "unchanged"


def test_start_busy_port_then_retry_and_restart_same_workspace(tmp_path):
    folder = tmp_path / "FDG 首次启动"
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        port = occupied.getsockname()[1]
        with start(tmp_path, port, folder) as process:
            rejected(process, "FDG_PORT")
        assert not folder.exists()

    for attempt in range(2):
        with start(tmp_path, port, folder) as process:
            assert select.select([process.stdout], [], [], 12)[0]
            banner = process.stdout.readline()
            assert f"http://127.0.0.1:{port}" in banner
            account = folder / "initial-accounts.txt"
            assert str(account) in banner
            assert account.is_file() and (folder / "fdg.sqlite3").is_file()
            connection = HTTPConnection("127.0.0.1", port, timeout=5)
            try:
                connection.request("GET", "/api/health")
                response = connection.getresponse()
                assert response.status == 200
                assert json.loads(response.read())["status"] == "ok"
            finally:
                connection.close()
        if attempt == 0:
            created = account.stat().st_mtime_ns
        else:
            assert account.stat().st_mtime_ns == created


def test_start_failed_database_initialization_never_prints_an_open_address(tmp_path):
    folder = tmp_path / "unavailable"
    folder.mkdir()
    (folder / "fdg.sqlite3").mkdir()
    with start(tmp_path, port_number(), folder) as process:
        output, _ = process.communicate(timeout=8)
        assert process.returncode != 0
        assert "http://127.0.0.1" not in output
    assert not (folder / "initial-accounts.txt").exists()


def test_cached_default_app_refuses_to_start_in_a_different_workspace(tmp_path):
    """An imported app must never prepare or sweep an obsolete data directory."""
    before = tmp_path / "initial"
    after = tmp_path / "current"
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "PYTHONPATH": str(ROOT),
        "FDG_DATA_DIR": str(before),
    }
    code = """
import os,sys
from fastapi.testclient import TestClient
from fdg.main import app
os.environ['FDG_DATA_DIR']=sys.argv[1]
try:
    with TestClient(app) as client:
        assert client.get('/api/health').status_code == 200
except RuntimeError as error:
    assert 'FDG_DATA_DIR' in str(error)
    print('refused')
"""
    probe = subprocess.run(
        [sys.executable, "-B", "-c", code, str(after)],
        env=env,
        cwd=tmp_path,
        timeout=15,
        capture_output=True,
        text=True,
        check=True,
    )
    assert not before.exists() and not after.exists()
    assert probe.stdout.strip() == "refused"


@pytest.mark.parametrize("empty", [False, True], ids=["missing", "empty"])
@pytest.mark.parametrize(
    "marker",
    [
        "initial-accounts.txt",
        "fdg.sqlite3-wal",
        "fdg.sqlite3-shm",
        "fdg.sqlite3-journal",
    ],
)
def test_partial_workspace_preserves_recovery_files_before_opening_sqlite(
    tmp_path, empty, marker
):
    from fdg.main import create_app

    path = tmp_path / "fdg.sqlite3"
    if empty:
        path.touch()
    (tmp_path / marker).write_bytes(b"synthetic backup fragment")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    app = create_app(path)
    with pytest.raises(RuntimeError, match="工作区不完整"):
        app.state.prepare()
    assert not app.state.ready
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before


def test_start_incomplete_workspace_then_restore_the_same_business(tmp_path):
    import sqlite3

    folder = tmp_path / "restore me"
    port = port_number()
    path = folder / "fdg.sqlite3"
    accounts = folder / "initial-accounts.txt"
    with start(tmp_path, port, folder) as process:
        assert select.select([process.stdout], [], [], 12)[0]
        assert f"http://127.0.0.1:{port}" in process.stdout.readline()
    created = accounts.stat().st_mtime_ns
    db = sqlite3.connect(path)
    try:
        with db:
            db.execute(
                "UPDATE samples SET title='恢复前的预约' WHERE tenant='jc' AND id='MC-01'"
            )
    finally:
        db.close()
    snapshot = path.rename(tmp_path / "snapshot.sqlite3")
    with start(tmp_path, port, folder) as process:
        assert select.select([process.stdout], [], [], 12)[0]
        assert not process.stdout.readline(), "不完整工作区不应宣告启动成功"
        assert process.wait(timeout=5) != 0
        assert "工作区不完整" in process.stderr.read()
    assert not path.exists() and accounts.stat().st_mtime_ns == created
    snapshot.rename(path)
    with start(tmp_path, port, folder) as process:
        assert select.select([process.stdout], [], [], 12)[0]
        assert f"http://127.0.0.1:{port}" in process.stdout.readline()
    assert accounts.stat().st_mtime_ns == created
    db = sqlite3.connect(path)
    try:
        assert db.execute(
            "SELECT title FROM samples WHERE tenant='jc' AND id='MC-01'"
        ).fetchone() == ("恢复前的预约",)
        assert db.execute("PRAGMA integrity_check").fetchone() == ("ok",)
    finally:
        db.close()


@pytest.mark.parametrize("schema", ["unrelated", "without-tenants", "empty-tenants"])
def test_initialized_sqlite_without_workspace_cannot_replace_existing_accounts(
    tmp_path, schema
):
    import sqlite3

    from fdg.main import create_app

    path = tmp_path / "fdg.sqlite3"
    db = sqlite3.connect(path)
    try:
        db.execute("CREATE TABLE preserved (marker TEXT)")
        if schema == "without-tenants":
            db.execute("CREATE TABLE tenants (id TEXT PRIMARY KEY)")
        if schema == "empty-tenants":
            db.execute(
                "CREATE TABLE tenants (id TEXT PRIMARY KEY,name TEXT,mode TEXT,"
                "industry TEXT,created_at TEXT)"
            )
    finally:
        db.close()
    (tmp_path / "initial-accounts.txt").write_text("synthetic file")
    before = {p.name: p.read_bytes() for p in tmp_path.iterdir()}
    app = create_app(path)
    with pytest.raises(RuntimeError, match="工作区不完整"):
        app.state.prepare()
    assert not app.state.ready
    assert {p.name: p.read_bytes() for p in tmp_path.iterdir()} == before
