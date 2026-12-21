"""Read only synthetic directory records. Never stage or package project files."""

import json
import sys
from contextlib import nullcontext
from types import SimpleNamespace
from zipfile import ZipInfo

import pytest

from scripts import check_distribution as audit
from tests.test_distribution_manifest_closure import CORE, MEDIA


def directory(monkeypatch, files, *, folders=(), wrapper="FDG/", sizes=None):
    rows = []
    for name in [*folders, *files]:
        info = ZipInfo(wrapper + name)
        info.file_size = (sizes or {}).get(name, 0)
        rows.append(info)
    monkeypatch.setattr(
        audit, "ZipFile", lambda _: nullcontext(SimpleNamespace(infolist=lambda: rows))
    )


def report(monkeypatch, extra=(), **options):
    files = [*CORE, *extra]
    directory(monkeypatch, files, **options)
    return audit.inspect_candidate("unused", {"files": files, "media": MEDIA})


@pytest.mark.parametrize(
    "extra,folders",
    [
        (["frontend"], []),
        (["docs/README.md/details.txt", "docs/README.md"], []),
        (["docs/compiled"], ["docs/compiled/"]),
        (["docs/README.MD/section.txt", "docs/readme.md"], []),
        (["Docs/overview.md"], []),
        (["docs/École/first.txt", "docs/E\u0301cole/next.txt"], []),
    ],
)
def test_directory_manifest_blocks_unrebuildable_tree(monkeypatch, extra, folders):
    result = report(monkeypatch, extra, folders=folders)
    assert result["status"] == "blocked"
    assert result["collisions"]


def test_directory_manifest_allows_explicit_and_implied_same_parent(monkeypatch):
    result = report(
        monkeypatch, ["docs/second.md"], folders=["docs/", "frontend/", "frontend/app/"]
    )
    assert result["status"] == "names_match"
    assert result["file_count"] == len(CORE) + 1


@pytest.mark.parametrize(
    "extra,wrapper",
    [
        (["carried/frontend/out/index.html"], "FDG/"),
        (["backup/frontend/OUT-VERIFY/part.js"], ""),
        ([], "artifacts/"),
    ],
)
def test_generated_outputs_remain_excluded_after_wrapping(monkeypatch, extra, wrapper):
    result = report(monkeypatch, extra, wrapper=wrapper)
    assert result["status"] == "blocked"
    assert result["forbidden"]


@pytest.mark.parametrize("duplicate", ["files", "media", "record"])
def test_ambiguous_reviewed_manifest_never_selects_last_value(
    tmp_path, monkeypatch, capsys, duplicate
):
    directory(monkeypatch, CORE)
    key = json.dumps(next(iter(MEDIA)))
    if duplicate == "record":
        data = (
            '{"files":'
            + json.dumps(CORE)
            + ',"media":{'
            + key
            + ':"retired.md",'
            + json.dumps(MEDIA)[1:]
            + "}"
        )
    else:
        data = (
            '{"'
            + duplicate
            + '":null,'
            + json.dumps({"files": CORE, "media": MEDIA})[1:]
        )
    manifest = tmp_path / "reviewed.json"
    manifest.write_text(data, encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["check", "unused", "--manifest", str(manifest)])
    assert audit.main() == 2
    assert not capsys.readouterr().out


def test_stale_attribution_cannot_mechanically_pass(monkeypatch):
    directory(monkeypatch, CORE)
    obsolete = {"fdg/assets/no-longer-shipped.wav": "docs/media-rights.md"}
    result = audit.inspect_candidate(
        "unused", {"files": CORE, "media": MEDIA | obsolete}
    )
    assert result["status"] == "blocked" and result["unused_media_records"] == list(
        obsolete
    )


def test_explicit_reviewed_sizes_detect_same_name_different_revision(monkeypatch):
    sizes = dict.fromkeys(CORE, 123)
    manifest = {"files": CORE, "media": MEDIA, "sizes": sizes}
    directory(monkeypatch, CORE, sizes=sizes)
    same = audit.inspect_candidate("unused", manifest)
    assert same["status"] == "names_match" and same["sizes_checked"]
    directory(monkeypatch, CORE, sizes={**sizes, "fdg/main.py": 122, "README.md": 124})
    changed = audit.inspect_candidate("unused", manifest)
    assert changed["status"] == "blocked" and not changed["missing"]
    assert changed["size_mismatches"] == ["README.md", "fdg/main.py"]


@pytest.mark.parametrize(
    "invalid",
    [
        None,
        {},
        {"README.md": 2},
        {**dict.fromkeys(CORE, 0), "README.md": True},
        {**dict.fromkeys(CORE, 0), "README.md": -1},
        {**dict.fromkeys(CORE, 0), "not-reviewed.md": 0},
    ],
)
def test_size_manifest_rejects_incomplete_or_invalid_evidence(monkeypatch, invalid):
    directory(monkeypatch, CORE)
    with pytest.raises(ValueError):
        audit.inspect_candidate(
            "unused", {"files": CORE, "media": MEDIA, "sizes": invalid}
        )


def test_directory_size_evidence_cli_roundtrip(tmp_path, monkeypatch, capsys):
    manifest = tmp_path / "reviewed.json"
    registry = {"files": CORE, "media": MEDIA, "sizes": dict.fromkeys(CORE, 11)}
    manifest.write_text(json.dumps(registry), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["check", "unused", "--manifest", str(manifest)])
    directory(monkeypatch, CORE, sizes=registry["sizes"], wrapper="")
    assert audit.main() == 0
    assert json.loads(capsys.readouterr().out)["sizes_checked"] is True
    directory(monkeypatch, CORE, sizes={**registry["sizes"], "scripts/verify.py": 10})
    assert audit.main() == 1
    assert json.loads(capsys.readouterr().out)["size_mismatches"] == [
        "scripts/verify.py"
    ]
    manifest.write_text(json.dumps({"files": CORE, "media": MEDIA}), encoding="utf-8")
    assert audit.main() == 0
    assert json.loads(capsys.readouterr().out)["sizes_checked"] is False
