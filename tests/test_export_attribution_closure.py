"""The installed package and the renderer included in a static export can differ."""

import json
import subprocess
import sys

import pytest

from tests import test_dependency_inventory_closure as inventory_checks

project = inventory_checks.project
write = inventory_checks.write


def renderer(version):
    return f'{{version:"{version}",rendererPackageName:"react-dom"}}'


@pytest.fixture
def exported(project):
    front = project / "frontend"
    lock = front / "package-lock.json"
    packages = json.loads(lock.read_text())["packages"]
    for name in ("react-dom", "next"):
        row = {"version": "1.2.0", "license": "MIT"}
        packages[f"node_modules/{name}"] = row
        write(front / "node_modules" / name / "package.json", dict(row, name=name))
    write(lock, {"packages": packages})
    built = front / "node_modules/next/dist/compiled/react-dom"
    write(built / "package.json", {"name": "react-dom-builtin"})
    (built / "cjs").mkdir()
    (built / "cjs/react-dom-client.production.js").write_text(
        renderer("2.0.0-canary-7")
    )
    (built / "LICENSE").write_text("PRIVATE_LICENSE_EXAMPLE")
    dst = front / "out-verify"
    (dst / "_next").mkdir(parents=True)
    (dst / "index.html").write_text('<script src="/_next/client.js?build=1"></script>')
    (dst / "404.html").write_text('<script src="_next/client.js"></script>')
    (dst / "_next/client.js").write_text(
        "/* PRIVATE_CODE_EXAMPLE */" + renderer("2.0.0-canary-7")
    )
    (dst / "_next/framework.js").write_text(renderer("1.2.0"))
    (dst / "_next/client.js.LICENSE.txt").write_text("PRIVATE_LICENSE_EXAMPLE")
    (dst / "face.woff2").write_bytes(b"FAKEFONT")
    return dst


def inspect(dst, code, *args):
    result = subprocess.run(
        [sys.executable, "-B", "scripts/dependency_inventory.py", *args],
        cwd=dst.parents[1],
        text=True,
        capture_output=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == code, (result.returncode, result.stderr)
    assert "PRIVATE_" not in result.stdout + result.stderr
    return json.loads(result.stdout)


def test_export_tracks_html_renderer_separately_from_locked_and_embedded_packages(
    exported,
):
    assert "frontend_export" not in inspect(exported, 0)
    result = inspect(exported, 1, "--export", "out-verify")
    assert result["status"] == "attention" and not result["discrepancies"]
    detail = result["frontend_export"]
    assert detail["status"] == "review_required"
    active, extra = detail["renderer_markers"]
    assert active["path"] == "_next/client.js" and active["referenced_by"] == [
        "404.html",
        "index.html",
    ]
    assert (
        active["version"] == "2.0.0-canary-7" and not active["matching_installations"]
    )
    assert active["matching_compiled_files"] == [
        "node_modules/next/dist/compiled/react-dom/cjs/react-dom-client.production.js"
    ]
    assert extra["version"] == "1.2.0" and not extra["referenced_by"]
    assert extra["matching_installations"] == ["node_modules/react-dom"]
    assert not extra["matching_compiled_files"]
    assert result["next_compiled"]["records"][0]["version"] is None
    assert detail["resource_notice_candidates"] == [
        {"path": "_next/client.js.LICENSE.txt", "resource": "_next/client.js"}
    ]
    assert {"path": "face.woff2", "bytes": 8} in detail["resources"]


@pytest.mark.parametrize(
    "failure",
    [
        "absent",
        "empty",
        "no_marker",
        "missing_chunk",
        "symlink",
        "external",
        "invalid",
        "decoy",
    ],
)
def test_export_incomplete_cannot_reuse_framework_or_another_directory(
    exported, failure
):
    page = exported / "index.html"
    js = exported / "_next/client.js"
    if failure == "absent":
        exported.rename(exported.with_name("out"))
    elif failure == "empty":
        page.write_text("")
    elif failure == "no_marker":
        js.write_text('version:"2.0.0-canary-7"')
    elif failure == "missing_chunk":
        js.unlink()
    elif failure == "symlink":
        js.unlink()
        js.symlink_to(exported / "_next/framework.js")
    elif failure == "external":
        page.write_text(
            '<script src="https://example.invalid/_next/client.js"></script>'
        )
    elif failure == "invalid":
        js.write_bytes(b"\xff")
    elif failure == "decoy":
        page.write_text('<!-- <script src="/_next/client.js"></script> -->')
    report = inspect(exported, 2, "--export", "out-verify")
    assert report["status"] == "incomplete" and "frontend_export" not in report


def test_export_rereads_repaired_chunk_and_keeps_unmatched_notices(exported):
    (exported / "_next/client.js").write_text(renderer("1.2.0"))
    (exported / "ghost.js.LEGAL.txt").write_text("PRIVATE_NOTICE")
    exported.rename(exported.with_name("out"))
    result = inspect(exported, 0, "--export", "out")
    detail = result["frontend_export"]
    assert (
        result["status"] == "metadata_checked" and detail["status"] == "review_required"
    )
    assert not detail["unmatched_versions"]
    assert {"path": "ghost.js.LEGAL.txt", "resource": None} in detail[
        "resource_notice_candidates"
    ]


def test_nested_renderer_cannot_clear_a_top_level_export_mismatch(exported):
    front = exported.parent
    lock = front / "package-lock.json"
    packages = json.loads(lock.read_text())["packages"]
    packages[""]["dependencies"]["react-dom"] = "1.2.0"
    write(front / "package.json", packages[""])
    nested = inventory_checks.DIRECT + "/node_modules/react-dom"
    version = "2.0.0-canary-7"
    packages[inventory_checks.DIRECT]["dependencies"]["react-dom"] = version
    write(
        front / inventory_checks.DIRECT / "package.json",
        dict(packages[inventory_checks.DIRECT], name="@example/demo"),
    )
    packages[nested] = {"version": version, "license": "MIT"}
    write(lock, {"packages": packages})
    write(front / nested / "package.json", dict(packages[nested], name="react-dom"))
    assert not inspect(exported, 0)["discrepancies"]
    report = inspect(exported, 1, "--export", "out-verify")
    assert report["status"] == "attention" and not report["discrepancies"]
    detail = report["frontend_export"]
    active, _ = detail["renderer_markers"]
    assert active["matching_installations"] == [nested]
    assert active["matching_compiled_files"]
    assert detail["top_level_version"] == "1.2.0"
    assert detail["top_level_mismatches"] == [version]
    # Only changing the actual renderer restores the top-level correspondence.
    (exported / "_next/client.js").write_text(renderer("1.2.0"))
    fixed = inspect(exported, 0, "--export", "out-verify")
    assert fixed["frontend_export"]["top_level_mismatches"] == []


@pytest.mark.parametrize(
    "html",
    [
        '<script type="application/json" src="/_next/client.js"></script>',
        '<script type="text/plain" src="/_next/client.js"></script>',
        '<script nomodule src="/_next/client.js"></script>',
        '<template><script src="/_next/client.js"></script></template>',
        '<noscript><script src="/_next/client.js"></script></noscript>',
    ],
)
def test_inactive_script_cannot_establish_homepage_renderer(exported, html):
    (exported / "_next/client.js").write_text(renderer("1.2.0"))
    (exported / "index.html").write_text(html)
    assert inspect(exported, 2, "--export", "out-verify")["status"] == "incomplete"


@pytest.mark.parametrize("attr", ['type="module"', 'type="text/javascript"', 'type=""'])
def test_executable_script_after_inert_template_still_qualifies(exported, attr):
    (exported / "index.html").write_text(
        '<template><template><script src="/_next/framework.js"></script></template></template>'
        f'<script {attr} src="/_next/client.js"></script>'
    )
    result = inspect(exported, 1, "--export", "out-verify")
    detail = result["frontend_export"]
    assert detail["homepage_script_candidates"] == ["_next/client.js"]
    assert detail["script_references"]["_next/framework.js"] == ["index.html"]
    assert (
        detail["unmatched_versions"]
        == detail["top_level_mismatches"]
        == ["2.0.0-canary-7"]
    )


@pytest.mark.parametrize(
    "link",
    [
        '<link rel="stylesheet" href="/_next/missing.css">',
        '<link rel="StyleSheet" href="./_next/empty.css">',
        '<link rel="alternate stylesheet" href="//example.invalid/PRIVATE_STYLE.css">',
        '<link rel="stylesheet" href="/_next/live.css" href="/_next/missing.css">',
        '<link rel="stylesheet">',
        '<link rel="preload" as="style" href="/_next/missing.css?PRIVATE_QUERY">',
    ],
)
def test_unresolved_stylesheet_cannot_report_clean_export(exported, link):
    # A matching JavaScript renderer must not hide a missing CSS dependency.
    (exported / "_next/client.js").write_text(renderer("1.2.0"))
    (exported / "_next/live.css").write_text("/* PRIVATE_STYLE */")
    (exported / "_next/empty.css").touch()
    page = exported / "index.html"
    original = page.read_text()
    page.write_text(link + original)
    report = inspect(exported, 2, "--export", "out-verify")
    assert report["status"] == "incomplete" and "frontend_export" not in report
    page.write_text('<link rel="stylesheet" href="/_next/live.css">' + original)
    assert inspect(exported, 0, "--export", "out-verify")["frontend_export"][
        "stylesheet_references"
    ] == {"_next/live.css": ["index.html"]}


def test_page_stylesheet_attribution_tracks_direct_and_unreferenced_assets(exported):
    (exported / "_next/site.css").write_text("/* PRIVATE_STYLESHEET */")
    (exported / "_next/dynamic.css").write_text("a {}")
    (exported / "_next/site.css.LEGAL.txt").write_text("PRIVATE_NOTICE")
    page = exported / "index.html"
    page.write_text(
        '<link rel="PRELOAD" as="STYLE" href="/_next/site.css?build=PRIVATE_KEY">'
        '<link rel="alternate StyleSheet" href="./_next/site.css#theme">'
        '<link rel="icon" href="/assets/mark.svg">'
        '<!-- <link rel="stylesheet" href="./_next/absent.css"> -->' + page.read_text()
    )
    nested = exported / "_next/info.html"
    nested.write_text('<link href="site.css" rel="stylesheet">')
    report = inspect(exported, 1, "--export", "out-verify")["frontend_export"]
    assert report["stylesheet_references"] == {
        "_next/site.css": ["_next/info.html", "index.html"],
        "_next/dynamic.css": [],
    }
    assert report["top_level_mismatches"] == ["2.0.0-canary-7"]
    assert {"path": "_next/site.css.LEGAL.txt", "resource": "_next/site.css"} in report[
        "resource_notice_candidates"
    ]


def test_module_chunk_cannot_hide_an_embedded_renderer_version(exported):
    (exported / "_next/client.js").write_text(renderer("1.2.0"))
    (exported / "_next/lazy.mjs").write_text(renderer("2.0.0-canary-7"))
    detail = inspect(exported, 1, "--export", "out-verify")["frontend_export"]
    assert detail["script_references"]["_next/lazy.mjs"] == []
    assert detail["unmatched_versions"] == ["2.0.0-canary-7"]
    page = exported / "index.html"
    page.write_text('<script type="module" src="/_next/lazy.mjs"></script>')
    detail = inspect(exported, 1, "--export", "out-verify")["frontend_export"]
    assert detail["homepage_script_candidates"] == ["_next/lazy.mjs"]
