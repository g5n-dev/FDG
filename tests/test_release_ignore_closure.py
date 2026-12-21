"""Exercise Git's candidate list with empty files in a disposable checkout."""

import os
import subprocess
from pathlib import Path

import pytest

from fdg.core import uid

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def candidates(tmp_path):
    # Never consult a developer's index or global ignore patterns.
    repo = tmp_path / "checkout"
    repo.mkdir()
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def git(*args):
        return subprocess.run(
            ["git", "-c", "core.excludesFile=" + os.devnull, *args],
            cwd=repo,
            env=env,
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()

    git("init", "-q")
    (repo / ".gitignore").write_bytes((ROOT / ".gitignore").read_bytes())

    def enumerate_paths(*names):
        for name in names:
            file = repo / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.touch()
        return set(git("ls-files", "--others", "--exclude-standard")) - {".gitignore"}

    return enumerate_paths


def test_custom_workspace_never_offers_initial_passwords_for_commit(candidates):
    keep = {"examples/credentials_template.json", "docs/initial-accounts.md"}
    assert (
        candidates(
            *keep,
            "initial-accounts.txt",
            "workspace/initial-accounts.txt",
            "nested/test/initial-accounts.txt",
            "nested/test/" + uid("credentials_"),
            "nested/test/fdg.sqlite3-wal",
            "var/initial-accounts.txt",
        )
        == keep
    )


def test_only_root_fdg_bundles_and_their_checksums_are_excluded(candidates):
    keep = {
        "examples/FDG-fixture.zip",
        "examples/FDG-fixture.zip.sha256",
        "docs/release-checklist.md",
        "fdg/replay_notify.py",
        "FDG-Design.html",
    }
    assert (
        candidates(
            *keep,
            "FDG-Local.zip",
            "FDG-Local.zip.sha256",
            "FDG-Business-Optimization.zip",
            "FDG-Design-v0.2.zip",
        )
        == keep
    )
