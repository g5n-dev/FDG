"""Offline declaration, lock and installation agreement. No license conclusions."""

import json
import os
import shutil
import subprocess
import sys
from importlib import metadata
from pathlib import Path

import pytest

from scripts.dependency_inventory import inventory

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/dependency_inventory.py"
LEAF = "node_modules/@example/demo/node_modules/inner"
DIRECT = "node_modules/@example/demo"


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data), encoding="utf-8")


@pytest.fixture
def project(tmp_path):
    (tmp_path / "scripts").mkdir()
    shutil.copyfile(SCRIPT, tmp_path / "scripts/dependency_inventory.py")
    pin = "packaging==" + metadata.version("packaging")
    for name in ("requirements.txt", "requirements-dev.lock"):
        (tmp_path / name).write_text(pin + "\n")
    (tmp_path / "requirements-dev.txt").write_text("-r requirements.txt\n")
    root = tmp_path / "frontend"
    root_deps = {"dependencies": {"@example/demo": "1.0.0"}}
    write(root / "package.json", root_deps)
    packages = {
        "": root_deps,
        DIRECT: {
            "version": "1.0.0",
            "license": "MIT",
            "dependencies": {"inner": "^1"},
            "resolved": "PRIVATE_SOURCE_SHOULD_NOT_APPEAR",
        },
        LEAF: {"version": "1.2.0", "license": "ISC"},
        "node_modules/optional": {
            "version": "2.0.0",
            "license": "MIT",
            "optional": True,
        },
    }
    write(root / "package-lock.json", {"packages": packages})
    for path, name in ((DIRECT, "@example/demo"), (LEAF, "inner")):
        write(root / path / "package.json", dict(packages[path], name=name))
        (root / path / "LICENSE").write_text("SYNTHETIC_BODY_MUST_STAY_LOCAL")
    return tmp_path


def cli(project, code):
    result = subprocess.run(
        [sys.executable, "-B", str(project / "scripts/dependency_inventory.py")],
        cwd=project,
        check=False,
        capture_output=True,
        text=True,
        timeout=12,
    )
    assert result.returncode == code, (result.returncode, result.stderr)
    assert "PRIVATE_SOURCE_SHOULD_NOT_APPEAR" not in result.stdout + result.stderr
    assert "SYNTHETIC_BODY_MUST_STAY_LOCAL" not in result.stdout + result.stderr
    return json.loads(result.stdout)


def test_installation_is_distinct_from_optional_and_notice_candidates(project):
    result = cli(project, 0)
    assert result["unresolved"] == 0 and not result["discrepancies"]
    direct, nested, optional = result["npm"]
    assert direct["kind"] == "direct" and nested["kind"] == "indirect"
    assert direct["state"] == nested["state"] == "matched"
    assert direct["notice_candidates"] == ["LICENSE"]
    assert optional["state"] == "optional_absent"
    assert result["optional_absent"] == 1
    assert result["python"][0]["notice_candidates"]


@pytest.mark.parametrize("change", ["name", "version", "license", "absent"])
def test_nested_installation_drift_blocks_until_repaired(project, change):
    meta = project / "frontend" / LEAF / "package.json"
    original = meta.read_text()
    if change == "absent":
        meta.unlink()
    else:
        write(meta, {**json.loads(original), change: "something-else"})
    result = cli(project, 1)
    assert any(item["name"] == LEAF for item in result["discrepancies"])
    assert result["npm"][1]["notice_candidates"] == []
    meta.write_text(original)
    assert not cli(project, 0)["discrepancies"]


@pytest.mark.parametrize(
    "value", ["  ", "UNKNOWN", "NOASSERTION", "UNLICENSED", {"type": "MIT"}]
)
def test_placeholder_metadata_cannot_claim_a_resolved_license(project, value):
    path = project / "frontend/package-lock.json"
    data = json.loads(path.read_text())
    data["packages"][LEAF]["license"] = value
    write(path, data)
    assert cli(project, 1)["unresolved"] == 1


@pytest.mark.parametrize(
    "kind", ["runtime", "dev", "version", "frontend", "transitive"]
)
def test_declaration_lock_drift_cannot_silently_omit_attribution(project, kind):
    if kind == "runtime":
        (project / "requirements.txt").write_text("new-runtime==1.0\n")
    elif kind == "dev":
        (project / "requirements-dev.txt").write_text(
            "-r requirements.txt\nnew-dev>=1\n"
        )
    elif kind == "version":
        (project / "requirements.txt").write_text("PaCkaGinG<1\n")
    elif kind == "frontend":
        write(
            project / "frontend/package.json",
            {"dependencies": {"@example/demo": "2.0.0"}},
        )
    else:
        lock = project / "frontend/package-lock.json"
        data = json.loads(lock.read_text())
        del data["packages"][LEAF]
        write(lock, data)
    assert cli(project, 1)["discrepancies"]


def test_missing_notice_candidate_is_not_confused_with_missing_license_metadata(
    project,
):
    folder = project / "frontend" / LEAF
    (folder / "LICENSE").write_bytes(b"")
    (folder / "LICENSE.extra").symlink_to(folder.parent / "other")
    report = inventory(project)
    assert report["unresolved"] == 0
    assert report["npm"][1]["notice_candidates"] == []
    assert report["missing_notice_candidates"]["npm"] == [LEAF]
    (folder / "COPYING.txt").write_text("SYNTHETIC_BODY_MUST_STAY_LOCAL")
    report = cli(project, 0)
    assert report["missing_notice_candidates"]["npm"] == []
    assert report["npm"][1]["notice_candidates"] == ["COPYING.txt"]


def test_unreadable_or_unusable_lock_is_not_a_completed_inventory(project):
    lock = project / "frontend/package-lock.json"
    lock.write_text('{"packages": {"": {}}}')
    result = cli(project, 2)
    assert result["status"] == "incomplete" and "unresolved" not in result


def test_incomplete_directories_are_not_followed_outside_the_project(project):
    directory = project / "frontend" / DIRECT
    moved = project / "outside"
    directory.rename(moved)
    directory.symlink_to(moved, target_is_directory=True)
    assert cli(project, 2)["status"] == "incomplete"


@pytest.mark.parametrize(
    "kind",
    ["installed_dep", "omitted_optional", "direct_pin", "duplicate_key", "bad_flag"],
)
def test_silent_inconsistency_inside_the_npm_lock_is_not_a_pass(project, kind):
    root = project / "frontend"
    lock = root / "package-lock.json"
    nested = root / LEAF / "package.json"
    direct = root / DIRECT / "package.json"
    packages = json.loads(lock.read_text())["packages"]
    if kind == "duplicate_key":
        lock.write_text(
            lock.read_text().replace(
                '"license": "ISC"', '"license": "other", "license": "ISC"'
            )
        )
        assert cli(project, 2)["status"] == "incomplete"
        return
    if kind == "installed_dep":
        write(
            nested,
            {**json.loads(nested.read_text()), "dependencies": {"additional": "1.0.0"}},
        )
    elif kind == "omitted_optional":
        packages[DIRECT]["optionalDependencies"] = {"omitted": "2.0.0"}
        write(direct, dict(packages[DIRECT], name="@example/demo"))
    elif kind == "direct_pin":
        packages[DIRECT]["version"] = "5.0.0"
        write(direct, dict(packages[DIRECT], name="@example/demo"))
    elif kind == "bad_flag":
        packages["node_modules/optional"]["optional"] = "false"
    write(lock, {"packages": packages})
    if kind == "bad_flag":
        assert cli(project, 2)["status"] == "incomplete"
    else:
        assert cli(project, 1)["discrepancies"]


def test_hoisted_packages_and_platform_exclusions_are_not_double_counted(project):
    root = project / "frontend"
    lock = root / "package-lock.json"
    packages = json.loads(lock.read_text())["packages"]
    packages["node_modules/inner"] = packages.pop(LEAF)
    (root / LEAF).rename(root / "node_modules/inner")
    write(lock, {"packages": packages})
    with (project / "requirements.txt").open("a") as f:
        f.write("ignored-direct==1 ; python_version < '2'\n")
    with (project / "requirements-dev.lock").open("a") as f:
        f.write("ignored-direct==1 ; python_version < '2'\n")
    report = cli(project, 0)
    assert report["other_platform"] == 1
    assert sum(item["state"] == "matched" for item in report["npm"]) == 2


def test_python_transitive_lock_entry_is_required_even_if_locally_present(
    project, monkeypatch
):
    original = metadata.requires

    def requires(name):
        return (
            ["fdg-missing-transitive>=1", "ignored ; extra == 'not-requested'"]
            if name == "packaging"
            else original(name)
        )

    monkeypatch.setattr(metadata, "requires", requires)
    report = inventory(project)
    assert report["status"] == "attention"
    assert report["discrepancies"] == [
        {
            "source": "packaging",
            "name": "fdg-missing-transitive",
            "reason": "lock_conflict",
        }
    ]


def test_requested_python_extras_follow_transitive_edges_once(project, monkeypatch):
    # The additional dependency comes from a second package, reached via
    # extras on both edges. Cycles must not duplicate the reported omission.
    version = metadata.version("pytest")
    with (project / "requirements-dev.lock").open("a") as f:
        f.write(f"pytest=={version}\n")
    requirements = {
        "packaging": [
            "pytest[extra-b]; extra == 'extra-a'",
            "other-platform; extra == 'extra-a' and python_version < '2'",
        ],
        "pytest": [
            "packaging[extra_a]; extra == 'extra-b'",
            "fdg-extra-child>=2; extra == 'extra-b'",
            "unrelated; extra == 'extra-c'",
        ],
    }
    monkeypatch.setattr(metadata, "requires", requirements.get)
    assert inventory(project)["status"] == "metadata_checked"
    (project / "requirements.txt").write_text("packaging[extra_a]>=1\n")
    result = inventory(project)
    assert result["status"] == "attention"
    assert result["discrepancies"] == [
        {"source": "pytest", "name": "fdg-extra-child", "reason": "lock_conflict"}
    ]
    (project / "requirements.txt").write_text("packaging>=1\n")
    assert inventory(project)["status"] == "metadata_checked"


@pytest.mark.parametrize("where", ["requirements.txt", "requirements-dev.lock"])
def test_python_extras_in_direct_or_locked_requirement(project, monkeypatch, where):
    monkeypatch.setattr(metadata, "requires", lambda name: ["h2<5; extra == 'http2'"])
    path = project / where
    path.write_text(path.read_text().replace("packaging==", "packaging[http2]=="))
    assert inventory(project)["discrepancies"] == [
        {"source": "packaging", "name": "h2", "reason": "lock_conflict"}
    ]


@pytest.mark.parametrize("source", ["", DIRECT, LEAF])
def test_required_peer_cannot_disappear_or_use_its_own_private_copy(project, source):
    root = project / "frontend"
    path = root / "package-lock.json"
    data = json.loads(path.read_text())
    packages = data["packages"]
    required = "2.1.0-rc.1"
    peer = {"name": "host", "version": required, "license": "ISC"}
    packages[source]["peerDependencies"] = {"host": required}
    package = root / source / "package.json"
    write(
        package,
        {**json.loads(package.read_text()), "peerDependencies": {"host": required}},
    )
    if source:
        private = source + "/node_modules/host"
        packages[private] = peer
        write(root / private / "package.json", peer)
    write(path, data)
    assert any(x["name"] == "host" for x in cli(project, 1)["discrepancies"])
    parent = DIRECT + "/" if source == LEAF else ""
    target = parent + "node_modules/host"
    packages[target] = dict(peer, version="2.1.0")
    write(root / target / "package.json", packages[target])
    write(path, data)
    assert any(x["reason"] == "pin_mismatch" for x in cli(project, 1)["discrepancies"])
    packages[target] = peer
    write(root / target / "package.json", peer)
    write(path, data)
    assert cli(project, 0)["status"] == "metadata_checked"


@pytest.mark.parametrize("source", ["", DIRECT])
def test_optional_peer_may_be_absent_but_declaration_must_match_lock(project, source):
    root = project / "frontend"
    lock = root / "package-lock.json"
    data = json.loads(lock.read_text())
    package = root / source / "package.json"
    declared = json.loads(package.read_text())
    peer = {
        "peerDependencies": {"adapter": "^2"},
        "peerDependenciesMeta": {"adapter": {"optional": True}},
    }
    write(package, {**declared, **peer})
    assert cli(project, 1)["discrepancies"]
    data["packages"][source].update(peer)
    write(lock, data)
    assert cli(project, 0)["status"] == "metadata_checked"
    write(package, {**declared, "peerDependencies": peer["peerDependencies"]})
    assert cli(project, 1)["discrepancies"]


@pytest.mark.parametrize("edge", ["dependencies", "peerDependencies"])
def test_installed_parent_needs_required_children_even_if_marked_optional(
    project, edge
):
    root = project / "frontend"
    lock = root / "package-lock.json"
    data = json.loads(lock.read_text())
    package = root / DIRECT / "package.json"
    parent = data["packages"][DIRECT]
    parent.setdefault(edge, {})["optional"] = "2.0.0"
    write(package, dict(parent, name="@example/demo"))
    write(lock, data)
    assert any(x["name"] == "optional" for x in cli(project, 1)["discrepancies"])
    package_meta = data["packages"]["node_modules/optional"]
    write(
        root / "node_modules/optional/package.json", dict(package_meta, name="optional")
    )
    assert cli(project, 0)["status"] == "metadata_checked"


def test_absent_optional_parent_does_not_force_platform_specific_child(project):
    root = project / "frontend"
    lock = root / "package-lock.json"
    data = json.loads(lock.read_text())
    packages = data["packages"]
    packages["node_modules/optional"]["dependencies"] = {"platform-child": "1.0.0"}
    packages["node_modules/platform-child"] = {
        "version": "1.0.0",
        "optional": True,
        "license": "ISC",
    }
    write(lock, data)
    assert cli(project, 0)["optional_absent"] == 2


@pytest.mark.parametrize("where", ["lock", "installed", "both"])
def test_peer_optional_flags_are_booleans_even_when_numeric_one_compares_equal(
    project, where
):
    root = project / "frontend"
    lock = root / "package-lock.json"
    data = json.loads(lock.read_text())
    package = root / DIRECT / "package.json"
    for obj, side in (
        (data["packages"][DIRECT], "lock"),
        (json.loads(package.read_text()), "installed"),
    ):
        flag = 1 if where in {side, "both"} else True
        obj["peerDependencies"] = {"host": "1.0.0"}
        obj["peerDependenciesMeta"] = {"host": {"optional": flag}}
        if side == "installed":
            write(package, obj)
    write(lock, data)
    assert cli(project, 2)["status"] == "incomplete"


def install_next(project, location="node_modules/next"):
    frontend = project / "frontend"
    lock = frontend / "package-lock.json"
    data = json.loads(lock.read_text())
    entry = {"name": "next", "version": "16.5.3", "license": "MIT"}
    data["packages"][location] = entry
    write(lock, data)
    write(frontend / location / "package.json", entry)
    return frontend / location / "dist/compiled"


def test_next_compiled_inventories_paths_without_borrowing_lock_metadata(project):
    compiled = install_next(project)
    first = compiled / "first"
    second = compiled / "second"
    write(
        first / "package.json",
        {"name": "inner", "resolved": "PRIVATE_SOURCE_SHOULD_NOT_APPEAR"},
    )
    write(
        second / "package.json", {"name": "inner", "version": "3.0.0", "license": "MIT"}
    )
    (second / "LICENSE").write_text("SYNTHETIC_BODY_MUST_STAY_LOCAL")
    (first / "COPYING").touch()
    write(compiled / "@scope/tool/package.json", {"name": "@scope/tool"})
    write(compiled / "@scope/tool/helpers/package.json", {"type": "module"})
    write(compiled / "tool-v2/package.json", {"name": "@scope/tool"})
    report = cli(project, 0)
    assert report["status"] == "metadata_checked" and len(report["npm"]) == 4
    nested = report["next_compiled"]
    prefix = "node_modules/next/dist/compiled/"
    assert nested["status"] == "review_required"
    assert nested["unlisted_names"] == ["@scope/tool"]
    assert nested["missing_version"] == nested["missing_license"] == 4
    assert nested["missing_name"] == 1
    assert nested["hosts"] == [
        {"path": "node_modules/next", "version": "16.5.3", "state": "matched"}
    ]
    rows = {p["path"]: p for p in nested["records"]}
    assert list(rows) == sorted(rows) and len(rows) == 5
    assert rows[prefix + "first"] == {
        "path": prefix + "first",
        "name": "inner",
        "in_lock_by_name": True,
        "version": None,
        "license": None,
        "notice_candidates": [],
    }
    assert rows[prefix + "second"]["notice_candidates"] == ["LICENSE"]
    assert rows[prefix + "second"]["version"] == "3.0.0"
    assert rows[prefix + "@scope/tool/helpers"]["name"] is None
    assert rows[prefix + "@scope/tool/helpers"]["in_lock_by_name"] is None
    assert len(nested["missing_notice_candidates"]) == 4


def test_next_compiled_keeps_unpaired_notices_and_roots_separate(project):
    locations = ["node_modules/next", DIRECT + "/node_modules/next"]
    for host in locations:
        compiled = install_next(project, host)
        write(compiled / "lib/package.json", {"name": "demo"})
        (compiled / "lib/vendor").mkdir()
        (compiled / "lib/vendor/NOTICE.txt").write_text(
            "SYNTHETIC_BODY_MUST_STAY_LOCAL"
        )
        (compiled / "without-manifest").mkdir()
        (compiled / "without-manifest/index.js").write_text(
            "PRIVATE_SOURCE_SHOULD_NOT_APPEAR"
        )
    nested = cli(project, 0)["next_compiled"]
    assert len(nested["hosts"]) == 2
    assert nested["unlisted_names"] == ["demo"]
    assert nested["standalone_notice_candidates"] == sorted(
        host + "/dist/compiled/lib/vendor/NOTICE.txt" for host in locations
    )
    assert nested["unmanifested_roots"] == sorted(
        host + "/dist/compiled/without-manifest" for host in locations
    )
    assert nested["missing_notice_candidates"] == sorted(
        host + "/dist/compiled/lib" for host in locations
    )
    assert all(not item["notice_candidates"] for item in nested["records"])


def test_next_compiled_tracks_assets_and_unmanifested_siblings_per_host(project):
    expected = []
    for host in ("node_modules/next", DIRECT + "/node_modules/next"):
        compiled = install_next(project, host)
        prefix = host + "/dist/compiled/"
        write(compiled / "@scope/tool/package.json", {"name": "tool", "license": "MIT"})
        write(compiled / "@scope/tool/fonts/package.json", {"type": "module"})
        (compiled / "@scope/tool/LICENSE").write_text("SYNTHETIC_BODY_MUST_STAY_LOCAL")
        (compiled / "@scope/tool/fonts/vendor").mkdir()
        (compiled / "@scope/tool/fonts/vendor/NOTICE").write_text("third party")
        for name, nearest in (
            ("entry.js", None),
            ("@scope/sibling/dist/runtime.js", None),
            ("@scope/tool/engine/runtime.wasm", "@scope/tool/package.json"),
            ("@scope/tool/fonts/vendor/face.ttf", "@scope/tool/fonts/package.json"),
            ("@scope/tool/fonts/COPYING", "@scope/tool/fonts/package.json"),
        ):
            file = compiled / name
            file.parent.mkdir(parents=True, exist_ok=True)
            data = (
                b""
                if name.endswith("COPYING")
                else b"\xffPRIVATE_SOURCE_SHOULD_NOT_APPEAR"
            )
            file.write_bytes(data)
            expected.append(
                {
                    "path": prefix + name,
                    "bytes": len(data),
                    "nearest_manifest": prefix + nearest if nearest else None,
                }
            )
    result = cli(project, 0)["next_compiled"]
    assert result["status"] == "review_required"
    assert not result["unmanifested_roots"]
    assert result["resources"] == sorted(expected, key=lambda item: item["path"])
    assert result["unmanifested_resources"] == sorted(
        row["path"] for row in expected if row["nearest_manifest"] is None
    )
    assert len(result["standalone_notice_candidates"]) == 2


def test_next_compiled_file_notices_require_nonempty_exact_siblings(project):
    compiled = install_next(project)
    write(compiled / "lib/package.json", {"name": "lib"})
    write(compiled / "other/package.json", {"name": "other"})
    (compiled / "other/absent.js").write_bytes(b"other")
    (compiled / "lib/index.js").write_bytes(b"file")
    (compiled / "lib/index.js.LEGAL.txt").write_text("SYNTHETIC_BODY_MUST_STAY_LOCAL")
    (compiled / "lib/absent.js.LICENSE.txt").write_bytes(b"unpaired")
    (compiled / "lib/index.js.NOTICE.txt").touch()
    (compiled / "lib/index.js.LEGAL.txt.bak").write_bytes(b"backup")
    result = cli(project, 0)["next_compiled"]
    prefix = "node_modules/next/dist/compiled/lib/"
    assert result["resource_notice_candidates"] == [
        {"path": prefix + "absent.js.LICENSE.txt", "resource": None},
        {"path": prefix + "index.js.LEGAL.txt", "resource": prefix + "index.js"},
    ]
    assert all(not row["notice_candidates"] for row in result["records"])
    assert len(result["resources"]) == 6


def test_next_compiled_nonregular_resource_blocks_until_repaired(project):
    compiled = install_next(project)
    write(compiled / "lib/package.json", {"name": "lib"})
    resource = compiled / "lib/engine.wasm"
    os.mkfifo(resource)
    incomplete = cli(project, 2)
    assert incomplete["status"] == "incomplete" and "next_compiled" not in incomplete
    resource.unlink()
    resource.write_bytes(b"\xff\x00")
    assert cli(project, 0)["next_compiled"]["resources"][0]["bytes"] == 2


@pytest.mark.parametrize(
    "problem", ["missing", "empty", "bad_json", "link", "link_file", "duplicate"]
)
def test_next_compiled_incomplete_collection_is_not_a_clean_inventory(project, problem):
    compiled = install_next(project)
    manifest = compiled / "sample/package.json"
    if problem != "missing":
        compiled.mkdir(parents=True)
    if problem not in ("missing", "empty"):
        write(manifest, {"name": "demo"})
        if problem == "bad_json":
            manifest.write_text("NOT_JSON_PRIVATE_SOURCE_SHOULD_NOT_APPEAR")
        elif problem == "duplicate":
            manifest.write_text('{"name":"demo","name":"other"}')
        else:
            outside = project / "unrelated"
            write(
                outside / "package.json", {"name": "PRIVATE_SOURCE_SHOULD_NOT_APPEAR"}
            )
            if problem == "link":
                (compiled / "outside").symlink_to(outside, target_is_directory=True)
            else:
                manifest.unlink()
                manifest.symlink_to(outside / "package.json")
    incomplete = cli(project, 2)
    assert incomplete["status"] == "incomplete" and "next_compiled" not in incomplete
    shutil.rmtree(compiled, ignore_errors=True)
    write(manifest, {"name": "demo"})
    assert cli(project, 0)["next_compiled"]["unlisted_names"] == ["demo"]


def test_next_compiled_distinguishes_no_host_from_unverified_host(project):
    assert cli(project, 0)["next_compiled"]["status"] == "not_in_lock"
    compiled = install_next(project)
    write(compiled.parents[1] / "package.json", {"name": "next", "version": "16.5.4"})
    nested = cli(project, 1)["next_compiled"]
    assert nested["status"] == "unverified" and not nested["records"]
    assert nested["hosts"][0]["state"] == "version_mismatch"
    lock = project / "frontend/package-lock.json"
    data = json.loads(lock.read_text())
    data["packages"]["node_modules/next"]["optional"] = True
    write(lock, data)
    shutil.rmtree(compiled.parents[1])
    skipped = cli(project, 0)["next_compiled"]
    assert skipped["status"] == "not_installed" and not skipped["records"]
    assert skipped["hosts"][0]["state"] == "optional_absent"
