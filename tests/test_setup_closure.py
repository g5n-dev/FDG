"""Run the real Make and npm installation using only local fixture packages."""

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("scenario", ["default", "production", "omit", "old_stamp"])
def test_setup_includes_build_tools_even_with_production_defaults(tmp_path, scenario):
    work = tmp_path / "FDG 新贡献者"
    frontend = work / "frontend"
    (frontend / "scripts").mkdir(parents=True)
    checker = "frontend/scripts/check-install.mjs"
    shutil.copyfile(ROOT / checker, work / checker)
    shutil.copyfile(ROOT / "Makefile", work / "Makefile")
    env = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "npm_config_cache": str(tmp_path / "cache"),
        "npm_config_offline": "true",
        "npm_config_ignore_scripts": "true",
        "npm_config_update_notifier": "false",
    }

    def run(*command):
        subprocess.run(
            command,
            check=True,
            cwd=work,
            env=env,
            timeout=30,
            capture_output=True,
            text=True,
        )

    packages = {"runtime": "dependencies", "build-tool": "devDependencies"}
    manifest = {"name": "fdg-fixture", "version": "1.0.0"}
    for name, group in packages.items():
        folder = frontend / name
        folder.mkdir()
        (folder / "package.json").write_text(
            json.dumps({"name": name, "version": "1.0.0"}), encoding="utf-8"
        )
        manifest[group] = {name: "file:" + name}
    (frontend / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    run("npm", "--prefix", "frontend", "install", "--package-lock-only", "--no-audit")
    modules = frontend / "node_modules"
    stamp = modules / ".fdg-ready"
    if scenario == "production":
        env["NODE_ENV"] = "production"
    elif scenario == "omit":
        env["npm_config_omit"] = "dev"
    elif scenario == "old_stamp":
        run("npm", "--prefix", "frontend", "ci", "--omit=dev", "--no-audit")
        assert not (modules / "build-tool").exists()
        stamp.touch()
        # A checkout updates the installation recipe, but not the lock or manifest.
        for item in ("package.json", "package-lock.json"):
            os.utime(frontend / item, (1000, 1000))
        os.utime(stamp, (1001, 1001))
    run("make", "frontend/node_modules/.fdg-ready")
    assert stamp.is_file()
    for name in packages:
        assert (modules / name / "package.json").is_file(), name
    before = stamp.stat().st_mtime_ns
    run("make", "frontend/node_modules/.fdg-ready")
    assert stamp.stat().st_mtime_ns == before
