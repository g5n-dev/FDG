"""Generated local files stay out of Git candidates and source manifests."""

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_distribution_tree_closure import report
from tests.test_release_ignore_closure import candidates as git_candidates

candidates = git_candidates

LOCAL = {
    "private/workspace.db-journal",
    "private/workspace.db.bak",
    "workspace/cert.p12",
    "workspace/cert.pfx",
    "private/asr/model.bin",
    "workspace/model.onnx",
    "workspace/model.safetensors",
    "work/.cache/huggingface/hub/models--Systran--faster-whisper-base/blobs/fixture",
    "models--Systran--faster-whisper-tiny/snapshots/local/tokenizer.json",
    "custom/.env.local/channels.json",
}
PUBLIC = {
    "docs/voice-asr.md",
    "web/model.js",
    "examples/voice-call.json",
    "tests/model.bin.md",
    "examples/config.json",
    "examples/local.db-example",
}


def test_local_model_cache_and_database_sidecars_never_enter_git_candidates(candidates):
    assert candidates(*LOCAL, *PUBLIC) == PUBLIC


@pytest.mark.parametrize("wrapper", ("", "FDG/"))
def test_implied_config_and_model_directories_are_private_even_if_listed(
    monkeypatch, wrapper
):
    result = report(monkeypatch, sorted(LOCAL | PUBLIC), wrapper=wrapper)
    assert result["status"] == "blocked"
    assert set(result["forbidden"]) == LOCAL
    assert not result["unexpected"]
    assert (
        report(monkeypatch, sorted(PUBLIC), wrapper=wrapper)["status"] == "names_match"
    )


@pytest.fixture
def repository(tmp_path):
    """An independent empty index. No donor settings, objects, remotes or hooks."""

    repo = tmp_path / "临时检查"
    repo.mkdir()
    project = Path(__file__).resolve().parents[1]
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def git(*args):
        subprocess.run(
            ["git", *args], cwd=repo, env=env, check=True, capture_output=True
        )

    def inspect(path, **extra):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(project / "scripts/check_distribution.py"),
                "--index",
                str(path),
            ],
            cwd=tmp_path,
            env={**env, **extra},
            text=True,
            capture_output=True,
            timeout=10,
        )

    git("init", "-q")
    (repo / ".gitignore").write_bytes((project / ".gitignore").read_bytes())
    return repo, git, inspect


def test_index_audit_detects_already_tracked_private_files_without_reading_content(
    repository,
):

    repo, git, inspect = repository
    ignored = repo / "fixture" / "临时数据.db-journal"
    ignored.parent.mkdir()
    ignored.write_text("synthetic-marker-only")
    (repo / "README.md").write_text("合成测试")
    git("add", "--", ".gitignore", "README.md")
    git("add", "-f", "--", "fixture/临时数据.db-journal")
    ignored.unlink()
    result = inspect(repo, GIT_INDEX_FILE=str(repo / "fake-index"))
    assert result.returncode == 1, result.stderr
    report = json.loads(result.stdout)
    assert report["status"] == "blocked" and report["file_count"] == 3
    assert report["forbidden"] == ["fixture/临时数据.db-journal"]
    assert "synthetic-marker-only" not in result.stdout + result.stderr
    git("rm", "-f", "--cached", "--", "fixture/临时数据.db-journal")
    repaired = inspect(repo)
    assert (
        repaired.returncode == 0
        and json.loads(repaired.stdout)["status"] == "index_paths_checked"
    )


def test_index_audit_rejects_missing_empty_nested_or_nonregular_sources(repository):
    repo, git, inspect = repository
    nested = repo / "nested"
    nested.mkdir()
    git("add", "--", ".gitignore")
    (nested / "link").symlink_to("../.gitignore")
    git("add", "--", "nested/link")
    result = inspect(repo)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)["invalid_entries"] == 1
    for directory in [repo.parent, nested]:
        failure = inspect(directory)
        assert (
            failure.returncode == 2
            and not failure.stdout
            and "未完成" in failure.stderr
        )
    git("rm", "-f", "--cached", "--", "nested/link", ".gitignore")
    assert inspect(repo).returncode == 2
