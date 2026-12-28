"""An independent list can omit a startup file or point at a same-length old export."""

import ast
import json
import os
import subprocess
import sys
from zipfile import ZIP_DEFLATED, ZipFile
from zlib import crc32

import pytest

from scripts import check_distribution as audit
from tests.test_distribution_manifest_closure import (
    BACKEND,
    CHECK,
    CORE,
    ENTRYPOINTS,
    MEDIA,
    NEXT_SOURCES,
    REVIEW_PATHS,
)


def reference():
    return {name: b"v1" for name in CORE}


def registry(source):
    return {
        "files": sorted(source),
        "media": MEDIA,
        "sizes": {key: len(value) for key, value in source.items()},
        "crc32": {key: f"{crc32(value):08x}" for key, value in source.items()},
    }


def archive(tmp_path, payload, wrapper="FDG/"):
    path = tmp_path / "candidate.zip"
    with ZipFile(path, "w", compression=ZIP_DEFLATED) as bundle:
        for key in sorted(payload):
            bundle.writestr(wrapper + key, payload[key])
    return path


@pytest.mark.parametrize("required", sorted(ENTRYPOINTS))
def test_missing_entry_point_in_both_review_and_archive_blocks_rebuild(
    tmp_path, required
):
    assert (CHECK.parents[1] / required).is_file()
    reviewed = reference()
    del reviewed[required]
    manifest = registry(reviewed)
    # The file, its manifest row and its attribution can all be absent together.
    if required in MEDIA:
        manifest["media"] = {k: v for k, v in MEDIA.items() if k != required}
    result = audit.inspect_candidate(archive(tmp_path, reviewed), manifest)
    assert result["status"] == "blocked"
    assert result["missing_required"] == [required]
    assert not result["missing"] and not result["unexpected"]


@pytest.mark.parametrize("wrapper", ["", "root/"])
def test_equal_size_drift_detected_by_declared_crc_without_opening_payload(
    tmp_path, monkeypatch, wrapper
):
    source = reference()
    stale = source | {"fdg/main.py": b"v0", "frontend/package-lock.json": b"v2"}
    path = archive(tmp_path, stale, wrapper)

    def no_open(*args, **kwargs):
        raise AssertionError("ZIP entry bodies are off limits")

    monkeypatch.setattr(ZipFile, "open", no_open)
    result = audit.inspect_candidate(path, registry(source))
    assert result["status"] == "blocked" and not result["size_mismatches"]
    assert result["crc32_mismatches"] == ["fdg/main.py", "frontend/package-lock.json"]
    assert result["crc32_checked"] and result["sizes_checked"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("crc32", None),
        ("crc32", {}),
        ("crc32", {"README.md": "ab12cdef"}),
        ("size", {}),
        ("checksums", {}),
        ("crc23", {}),
        ("crc32", "bad"),
    ],
)
def test_unusable_or_misspelled_metadata_does_not_silently_disable_checks(
    tmp_path, field, value
):
    src = reference()
    with pytest.raises(ValueError):
        audit.inspect_candidate(archive(tmp_path, src), registry(src) | {field: value})


@pytest.mark.parametrize(
    "value", [False, 12, "0", "0xaabbcc", "FFFFZZZZ", "FF000000\n"]
)
def test_crc_fields_require_exact_hex_digits(tmp_path, value):
    src = reference()
    data = registry(src)
    data["crc32"]["README.md"] = value
    with pytest.raises(ValueError):
        audit.inspect_candidate(archive(tmp_path, src), data)


@pytest.mark.parametrize(
    "path",
    [
        ".gitignore",
        "DEVELOPMENT.md",
        "docs/extensions.md",
        "docs/frontend-attribution.md",
        *BACKEND,
        "fdg/__main__.py",
        "fdg/workbench.py",
        "web/site-scan.d.ts",
        "web/theme.css",
        *(name for name in CORE if name.startswith("web/") and name.endswith(".js")),
        "fdg/target_binding.py",
        "frontend/scripts/check-sibling-keys.mjs",
        "frontend/scripts/test-model-draft.mjs",
        "fdg/capabilities.py",
        *sorted({"frontend/components/Administration.tsx", *NEXT_SOURCES}),
        *REVIEW_PATHS,
        "examples/booking-optimization.flow.yaml",
        "manual/intent-audit/probe_feishu_depth.py",
        "LICENSE",
        "THIRD_PARTY_NOTICES.md",
        "docs/media-rights.md",
        "fdg/assets/service-01.wav",
        "web/mark.svg",
    ],
)
def test_declared_empty_essential_entries_are_not_evidence(tmp_path, path):
    source = reference()
    source[path] = b""
    report = audit.inspect_candidate(archive(tmp_path, source), registry(source))
    assert report["status"] == "blocked" and report["empty_required"] == [path]


def test_clean_contributor_can_recheck_after_metadata_recovery(tmp_path):
    source = reference()
    source["fdg/__init__.py"] = b""
    source["tests/__init__.py"] = b""
    path = archive(tmp_path, source)
    manifest = tmp_path / "reviewed.json"

    def run(data, code):
        manifest.write_text(json.dumps(data), encoding="utf-8")
        result = subprocess.run(
            [
                sys.executable,
                "-I",
                "-B",
                str(CHECK),
                str(path),
                "--manifest",
                str(manifest),
                "--require-metadata",
            ],
            cwd=tmp_path,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        assert result.returncode == code, result.stderr
        if code == 2:
            assert not result.stdout
            return
        return json.loads(result.stdout)

    full = registry(source)
    assert run(full, 0)["status"] == "names_match"
    partial = {"files": full["files"], "media": MEDIA}
    assert run(partial, 1)["missing_metadata"] == ["sizes", "crc32"]
    run(full | {"crc32": None}, 2)
    assert run(full, 0)["crc32_checked"]


def test_metadata_required_is_never_treated_as_an_index_check(
    tmp_path, monkeypatch, capsys
):
    # A contributor running the ZIP command against a Git workspace must
    # not receive a green index result in lieu of the requested comparison.
    monkeypatch.setattr(
        sys, "argv", ["audit", "--index", str(tmp_path), "--require-metadata"]
    )
    with pytest.raises(SystemExit) as rejected:
        audit.main()
    assert rejected.value.code == 2
    captured = capsys.readouterr()
    assert "仅适用于 ZIP" in captured.err and not captured.out


def test_index_and_candidate_require_independent_evidence(
    tmp_path, monkeypatch, capsys
):
    repo = tmp_path / "synthetic"
    repo.mkdir()
    monkeypatch.setattr(sys, "argv", ["audit", "--index", str(repo)])
    assert audit.main() == 2
    assert not capsys.readouterr().out
    env = {
        "PATH": os.environ["PATH"],
        "HOME": str(tmp_path),
        "GIT_CONFIG_NOSYSTEM": "1",
    }

    def git(*args):
        subprocess.run(
            ["git", *args],
            cwd=repo,
            env=env,
            check=True,
            timeout=10,
            capture_output=True,
        )

    git("init", "-q")
    assert audit.main() == 2  # The new index is still empty.
    assert not capsys.readouterr().out
    (repo / "README.md").write_text("合成版本")
    git("add", "--", "README.md")
    assert audit.main() == 0
    assert json.loads(capsys.readouterr().out)["status"] == "index_paths_checked"
    (repo / "local.db").write_text("fixture")
    git("add", "--", "local.db")
    assert audit.main() == 1
    assert json.loads(capsys.readouterr().out)["forbidden"] == ["local.db"]
    src = reference()
    candidate = archive(tmp_path, src)
    monkeypatch.setattr(sys, "argv", ["audit", str(candidate), "--require-metadata"])
    assert audit.main() == 1
    report = json.loads(capsys.readouterr().out)
    assert not report["manifest_checked"] and report["missing_metadata"] == [
        "sizes",
        "crc32",
    ]


def test_full_backend_review_covers_registered_routes_local_imports_and_worker():
    # Read trusted checkout source only. The ZIP and its manifest may both be stale.
    from fdg.main import MODULES
    from fdg.replay_sandbox import WORKER

    root = CHECK.parents[1]
    used = {f"fdg/{name}.py" for name in MODULES}
    used.add(WORKER.relative_to(root).as_posix())
    for name in CORE:
        if not name.startswith("fdg/") or not name.endswith(".py"):
            continue
        for node in ast.walk(ast.parse((root / name).read_bytes())):
            if not isinstance(node, ast.ImportFrom) or node.level != 1:
                continue
            modules = (
                [node.module] if node.module else [item.name for item in node.names]
            )
            used.update(f"fdg/{module}.py" for module in modules)
    assert not used.difference(CORE)


def test_matching_manifests_cannot_hide_a_missing_backend_or_ignore_policy(tmp_path):
    source = reference()
    omitted = {
        ".gitignore",
        "fdg/replay_protocols.py",
        "fdg/result_access.py",
        "fdg/replay_worker.py",
    }
    for key in omitted:
        del source[key]
    report = audit.inspect_candidate(
        archive(tmp_path, source), registry(source), require_metadata=True
    )
    assert report["sizes_checked"] and report["crc32_checked"]
    assert not report["missing"] and not report["unexpected"]
    assert report["status"] == "blocked"
    assert report["missing_required"] == sorted(omitted)


def test_distribution_includes_deferred_test_dependencies():
    # Test collection alone cannot exercise imports inside individual cases.
    root = CHECK.parents[1]
    for name in CORE:
        if (
            not name.startswith(("tests/", "scripts/"))
            or not name.endswith(".py")
            or not (root / name).is_file()
        ):
            continue
        for node in ast.walk(ast.parse((root / name).read_bytes())):
            if isinstance(node, ast.Import):
                modules = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module in {"tests", "tests.browser", "tests.next"}:
                    modules = [f"{node.module}.{alias.name}" for alias in node.names]
                else:
                    modules = [node.module]
            else:
                continue
            for module in modules:
                if module.startswith("tests."):
                    dependency = module.replace(".", "/") + ".py"
                    assert dependency in audit.REQUIRED, (name, dependency)


# Independent fixture names. ZIP entries contain only synthetic marker bytes.
SERVICE_DEMO = {
    "fdg/assets/voice-demo.wav",
    "fdg/assets/service-01.wav",
    "fdg/assets/service-02.wav",
    "fdg/assets/service-03.wav",
    "fdg/assets/service-04.wav",
    "fdg/assets/service-05.wav",
}
QA_DEMO = {
    f"fdg/assets/qa-{name}.wav" for name in ("followup", "normal", "overlap", "silence")
}


def demo_candidate(tmp_path, files, *, wrapper="FDG/"):
    source = reference() | dict.fromkeys(SERVICE_DEMO | QA_DEMO, b"marker")
    for path, value in files.items():
        if value is None:
            del source[path]
        else:
            source[path] = value
    data = registry(source)
    data["media"] = {
        name: "docs/media-rights.md"
        for name in source
        if name.endswith((".wav", ".svg"))
    }
    return archive(tmp_path, source, wrapper), data


@pytest.mark.parametrize("wrapper", ["", "project/"])
def test_voice_demo_media_reports_source_only_scope_and_requires_explicit_check(
    tmp_path, wrapper
):
    path, data = demo_candidate(
        tmp_path, dict.fromkeys(SERVICE_DEMO | QA_DEMO), wrapper=wrapper
    )
    report = audit.inspect_candidate(path, data, require_metadata=True)
    assert report["status"] == "names_match" and not report["missing_required"]
    check = report["voice_demo_media"]
    assert not check["required"] and check["status"] == "incomplete"
    assert check["service"]["missing"] == sorted(SERVICE_DEMO)
    assert check["quality"]["missing"] == sorted(QA_DEMO)
    strict = audit.inspect_candidate(path, data, require_voice_demos=True)
    assert strict["status"] == "blocked" and strict["voice_demo_media"]["required"]
    assert not strict["missing"] and not strict["unexpected"]


@pytest.mark.parametrize(
    "group,record",
    [
        ("quality", "fdg/assets/qa-overlap.wav"),
        ("service", "fdg/assets/service-05.wav"),
        ("service", "fdg/assets/voice-demo.wav"),
    ],
)
@pytest.mark.parametrize("contents,flag", [(None, "missing"), (b"", "empty")])
def test_voice_demo_media_detects_joint_omissions_and_empty_clips(
    tmp_path, group, record, contents, flag
):
    path, data = demo_candidate(
        tmp_path, {record: contents, "examples/extra.wav": b"x"}
    )
    # A names-only manifest cannot hide empty recordings or incomplete demos.
    result = audit.inspect_candidate(
        path, {"files": data["files"], "media": data["media"]}, require_voice_demos=True
    )
    assert result["status"] == "blocked" and not result["missing_required"]
    check = result["voice_demo_media"]
    other = "service" if group == "quality" else "quality"
    assert check[group][flag] == [record] and check["status"] == "incomplete"
    assert not any(check[other].values())


def test_voice_demo_media_never_grants_rights_or_reads_bodies(tmp_path, monkeypatch):
    path, data = demo_candidate(tmp_path, {})

    def deny(*args, **kwargs):
        raise AssertionError("directory check must not open entries")

    monkeypatch.setattr(ZipFile, "open", deny)
    report = audit.inspect_candidate(path, data, require_voice_demos=True)
    assert report["status"] == "names_match"
    assert report["voice_demo_media"]["status"] == "paths_present"
    data["media"].pop("fdg/assets/qa-silence.wav")
    report = audit.inspect_candidate(path, data, require_voice_demos=True)
    assert report["status"] == "blocked"
    assert report["media_without_record"] == ["fdg/assets/qa-silence.wav"]


def test_voice_demo_media_cli_recovery_and_index_exclusion(
    tmp_path, monkeypatch, capsys
):
    path, data = demo_candidate(tmp_path, {"fdg/assets/qa-normal.wav": None})
    manifest = tmp_path / "reviewed.json"
    args = ["audit", str(path), "--manifest", str(manifest), "--require-metadata"]
    manifest.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", args)
    assert audit.main() == 0
    assert (
        json.loads(capsys.readouterr().out)["voice_demo_media"]["status"]
        == "incomplete"
    )
    monkeypatch.setattr(sys, "argv", [*args, "--require-voice-demos"])
    assert audit.main() == 1
    assert json.loads(capsys.readouterr().out)["status"] == "blocked"
    _, restored = demo_candidate(tmp_path, {})
    manifest.write_text(json.dumps(restored), encoding="utf-8")
    assert audit.main() == 0
    assert (
        json.loads(capsys.readouterr().out)["voice_demo_media"]["status"]
        == "paths_present"
    )
    monkeypatch.setattr(
        sys, "argv", ["audit", "--index", str(tmp_path), "--require-voice-demos"]
    )
    with pytest.raises(SystemExit) as error:
        audit.main()
    assert error.value.code == 2


def test_voice_demo_media_does_not_accept_empty_attribution_in_name_only_mode(tmp_path):
    path, data = demo_candidate(tmp_path, {"docs/media-rights.md": b""})
    result = audit.inspect_candidate(
        path, {"files": data["files"], "media": data["media"]}, require_voice_demos=True
    )
    assert result["status"] == "blocked"
    assert result["empty_required"] == ["docs/media-rights.md"]
