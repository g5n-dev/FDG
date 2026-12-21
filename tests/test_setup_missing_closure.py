"""Real offline npm installations can lose direct packages or command links."""

import json
import os

import pytest

from tests import test_setup_revision_closure

checkout = test_setup_revision_closure.checkout


def prepare(checkout, *, empty=False, shorthand=False):
    work, _, run = checkout
    front = work / "frontend"
    manifest = {"name": "offline-check", "version": "1.0.0"}
    if not empty:
        for name, group in [
            ("runtime", "dependencies"),
            ("@local/compiler", "devDependencies"),
        ]:
            folder = front / name
            folder.mkdir(parents=True)
            package = {"name": name, "version": "1.0.0"}
            if group == "devDependencies":
                script = folder / "build.js"
                script.write_text('#!/usr/bin/env node\nconsole.log("built");\n')
                script.chmod(0o755)
                package["bin"] = (
                    "build.js" if shorthand else {"build-offline": "build.js"}
                )
            (folder / "package.json").write_text(json.dumps(package))
            manifest[group] = {name: "file:" + name}
    (front / "package.json").write_text(json.dumps(manifest))
    run("npm", "--prefix", "frontend", "install", "--package-lock-only", "--no-audit")
    run("make", "setup", "NODE_ENV=production")
    stamp = front / "node_modules" / ".fdg-ready"
    assert stamp.is_file()
    return stamp, run


def hot(stamp, run):
    before = stamp.stat().st_mtime_ns
    marker = stamp.parent / "kept-on-hit"
    marker.touch()
    run("make", "setup", "NODE_ENV=production")
    assert marker.exists() and stamp.stat().st_mtime_ns == before


@pytest.mark.parametrize(
    "missing", ["runtime", "@local/compiler", ".bin/build-offline", ".bin/compiler"]
)
def test_setup_restores_missing_direct_package_or_declared_command(checkout, missing):
    short = missing == ".bin/compiler"
    stamp, run = prepare(checkout, shorthand=short)
    hot(stamp, run)
    tool = stamp.parent / ".bin" / ("compiler" if short else "build-offline")
    assert run(str(tool)).stdout.strip() == "built"
    lost = stamp.parent / missing
    assert lost.is_symlink()
    lost.unlink()
    assert stamp.is_file() and not lost.exists()
    run("make", "setup", "NODE_ENV=production")
    assert lost.exists(), f"setup succeeded without {missing}"
    assert (stamp.parent / "runtime/package.json").is_file()
    assert (stamp.parent / "@local/compiler/package.json").is_file()
    assert run(str(tool)).stdout.strip() == "built"
    hot(stamp, run)


def test_setup_rejects_partial_install_then_recovers_without_manifest_edits(checkout):
    stamp, run = prepare(checkout)
    tool = stamp.parent / ".bin/build-offline"
    tool.unlink()
    result = run("make", "setup", "npm_config_bin_links=false", success=False)
    assert not stamp.exists() and not tool.exists()
    assert "build-offline" in result.stderr
    run("make", "setup")
    assert stamp.is_file() and os.access(tool, os.X_OK)
    assert run(str(tool)).stdout.strip() == "built"
    hot(stamp, run)


def test_setup_empty_frontend_dependencies_reuse_stamp(checkout):
    stamp, run = prepare(checkout, empty=True)
    hot(stamp, run)


def install_transitive(checkout):
    """Local archives exercise npm's real hoisting and command links offline."""
    work, _, run = checkout
    front = work / "frontend"
    dependency = {}
    for name in ("leaf", "runtime"):
        folder = front / name
        folder.mkdir()
        package = {"name": name, "version": "1.0.0", "main": "main.js"}
        (folder / "main.js").write_text(
            'module.exports = "ready";\n'
            if not dependency
            else 'module.exports = require("leaf");\n'
        )
        if dependency:
            package["dependencies"] = dependency
        else:
            package["bin"] = {"offline-command": "cli.js"}
            command = folder / "cli.js"
            command.write_text('#!/usr/bin/env node\nconsole.log(require("./main"));\n')
            command.chmod(0o755)
        (folder / "package.json").write_text(json.dumps(package))
        run("npm", "pack", str(folder), "--pack-destination", str(front))
        dependency = {name: f"file:{front}/{name}-1.0.0.tgz"}
    (front / "package.json").write_text(
        json.dumps({"private": True, "dependencies": dependency})
    )
    run("npm", "--prefix", "frontend", "install", "--package-lock-only", "--no-audit")
    run("make", "setup")
    stamp = front / "node_modules/.fdg-ready"
    hot(stamp, run)
    return stamp, run


@pytest.mark.parametrize(
    "damage", ["manifest", "main", "command", "redirect", "version"]
)
def test_setup_rechecks_hoisted_dependency_and_command(checkout, damage):
    stamp, run = install_transitive(checkout)
    modules = stamp.parent
    manifest = modules / "leaf/package.json"
    tool = modules / ".bin/offline-command"
    consume = ["node", "-p", 'require("./frontend/node_modules/runtime")']
    assert run(*consume).stdout.strip() == run(str(tool)).stdout.strip() == "ready"
    if damage == "manifest":
        manifest.unlink()
    elif damage == "main":
        (modules / "leaf/main.js").unlink()
    elif damage == "command":
        tool.unlink()
    elif damage == "redirect":
        tool.unlink()
        tool.symlink_to("/usr/bin/false")
    else:
        package = json.loads(manifest.read_text())
        package["version"] = "1.1.0"
        manifest.write_text(json.dumps(package))
    run("make", "setup")
    assert manifest.is_file() and json.loads(manifest.read_text())["version"] == "1.0.0"
    assert tool.resolve() == modules / "leaf/cli.js"
    assert run(*consume).stdout.strip() == run(str(tool)).stdout.strip() == "ready"
    hot(stamp, run)


def test_setup_does_not_certify_missing_transitive_command(checkout):
    stamp, run = install_transitive(checkout)
    tool = stamp.parent / ".bin/offline-command"
    tool.unlink()
    result = run("make", "setup", "npm_config_bin_links=false", success=False)
    assert not stamp.exists() and not tool.exists()
    assert "offline-command" in result.stderr
    run("make", "setup")
    assert stamp.is_file() and run(str(tool)).stdout.strip() == "ready"
    hot(stamp, run)
