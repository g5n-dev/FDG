"""A checkout can restore older timestamps without restoring its dependencies."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def checkout(tmp_path):
    work = tmp_path / "FDG 本地离线"
    frontend = work / "frontend"
    (frontend / "scripts").mkdir(parents=True)
    checker = "frontend/scripts/check-install.mjs"
    shutil.copyfile(ROOT / checker, work / checker)
    shutil.copyfile(ROOT / "Makefile", work / "Makefile")
    (work / "scripts").mkdir()
    helper = "scripts/check_python_install.py"
    shutil.copyfile(ROOT / helper, work / helper)
    for name in ("requirements-dev.lock", "requirements.txt", "requirements-dev.txt"):
        (work / name).touch()
    tools = tmp_path / "tools"
    tools.mkdir()
    env = {
        "PATH": str(tools) + os.pathsep + os.environ["PATH"],
        "HOME": str(tmp_path),
        "PYTHON": sys.executable,
        "PIP_CONFIG_FILE": os.devnull,
        "PIP_NO_INDEX": "1",
        "PIP_DISABLE_PIP_VERSION_CHECK": "1",
        "UV_OFFLINE": "1",
        "UV_NO_CONFIG": "1",
        "npm_config_cache": str(tmp_path / "npm"),
        "npm_config_offline": "true",
        "npm_config_ignore_scripts": "true",
        "npm_config_update_notifier": "false",
    }

    def run(*cmd, success=True):
        result = subprocess.run(
            cmd,
            check=False,
            cwd=work,
            env=env,
            timeout=45,
            capture_output=True,
            text=True,
        )
        assert (result.returncode == 0) == success, result.stdout + result.stderr
        return result

    return work, tools, run


def restore(path, data):
    path.write_text(data, encoding="utf8")
    os.utime(path, (1000, 1000))


def test_setup_rechecks_python_lock_and_invalidates_old_ready_after_failure(checkout):
    work, _, run = checkout
    target = ".venv/.fdg-ready"
    stamp = work / target
    lock = work / "requirements-dev.lock"
    run("make", target)
    assert stamp.is_file()
    restore(lock, "fdg-unavailable-offline-fixture==0.0.0\n")
    result = run("make", target, success=False)
    assert "fdg-unavailable-offline-fixture" in result.stderr
    assert not stamp.exists()
    restore(lock, "")
    run("make", target)
    before = stamp.stat().st_mtime_ns
    run("make", target)
    assert stamp.stat().st_mtime_ns == before


def test_setup_reconciles_local_npm_packages_after_snapshot_restore(checkout):
    work, _, run = checkout
    frontend = work / "frontend"
    manifest = frontend / "package.json"
    lock = frontend / "package-lock.json"
    target = "frontend/node_modules/.fdg-ready"
    stamp = work / target
    for version in ("first", "second"):
        package = frontend / version
        package.mkdir()
        data = {"name": version, "version": "1.0.0"}
        (package / "package.json").write_text(json.dumps(data))
        data = {
            "name": "offline",
            "version": "1.0.0",
            "dependencies": {version: "file:" + version},
        }
        restore(manifest, json.dumps(data))
        run(
            "npm",
            "--prefix",
            "frontend",
            "install",
            "--package-lock-only",
            "--no-audit",
        )
        os.utime(lock, (1000, 1000))
        run("make", target)
        assert stamp.is_file()
        assert (stamp.parent / version / "package.json").is_file()
    assert not (stamp.parent / "first").exists()
    before = stamp.stat().st_mtime_ns
    run("make", target)
    assert stamp.stat().st_mtime_ns == before


def test_setup_does_not_certify_python_inputs_changed_during_install(checkout):
    work, tools, run = checkout
    target = ".venv/.fdg-ready"
    binary = work / ".venv/bin/python"
    binary.parent.mkdir(parents=True)
    binary.symlink_to(sys.executable)
    installer = tools / "uv"
    installer.write_text(
        "#!/bin/sh\nset -eu\n"
        "echo invoked >> attempts\n"
        "if ! test -f edited; then touch edited; echo '# changed' > requirements.txt; fi\n"
    )
    installer.chmod(0o700)
    run("make", target, success=False)
    assert not (work / target).exists()
    run("make", target)
    assert (work / target).is_file()
    assert (work / "attempts").read_text().splitlines() == ["invoked", "invoked"]


@pytest.mark.parametrize("failed_build", [False, True])
def test_voice_acceptance_never_rebuilds_or_reads_live_export(checkout, failed_build):
    """Use the actual Next export setting, with no model or browser download."""
    work, _, run = checkout
    frontend = work / "frontend"
    config = "next.config.mjs"
    shutil.copyfile(ROOT / "frontend" / config, frontend / config)
    live = frontend / "out" / "index.html"
    live.parent.mkdir()
    live.write_text("running")
    verified = frontend / "out-verify" / "index.html"
    verified.parent.mkdir()
    verified.write_text("previous")
    (frontend / "package.json").write_text(
        json.dumps({"scripts": {"build": "node export.mjs"}})
    )
    (frontend / "export.mjs").write_text(
        """import config from './next.config.mjs'
import { existsSync, writeFileSync } from 'node:fs'
const dir = config.distDir || 'out'
writeFileSync('build-dir', dir)
if (existsSync('fail-build')) process.exit(1)
writeFileSync(dir + '/index.html', 'verified')
"""
    )
    probe = work / ".venv/bin/python"
    probe.parent.mkdir(parents=True)
    probe.write_text(
        "#!/bin/sh\nset -eu\n"
        'test "$FDG_TEST_FRONTEND" = next\n'
        'test "$*" = "-m pytest -q --tb=short scripts/check_voice_asr.py"\n'
        'dir=out; if test "${FDG_VERIFY_BUILD:-}" = 1; then dir=out-verify; fi\n'
        'cat "frontend/$dir/index.html" >> accepted\n'
    )
    probe.chmod(0o700)
    # Keep the two prerequisites offline. Exercise the recipe exactly as shipped.
    command = ("make", "-o", "setup", "-o", ".venv/.fdg-browser", "verify-voice-asr")
    flag = frontend / "fail-build"
    if failed_build:
        flag.touch()
        run(*command, success=False)
        assert (frontend / "build-dir").read_text() == "out-verify"
        assert not (work / "accepted").exists()
        assert verified.read_text() == "previous"
        assert live.read_text() == "running"
        flag.unlink()
    run(*command)
    assert live.read_text() == "running"
    assert verified.read_text() == "verified"
    assert (work / "accepted").read_text() == "verified"
