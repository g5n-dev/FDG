"""Exercise the scheduler's failure path without touching live reports or running child suites."""

import subprocess
from collections import Counter
from pathlib import Path

import pytest
import verify_iteration as audit


def test_control_timeout_replaces_previous_success_and_preserves_every_suite(
    tmp_path, monkeypatch
):
    log = tmp_path / "controls.log"
    log.write_text("previous run passed")
    monkeypatch.setattr(audit, "OUT", tmp_path)
    seen = {}

    def execute(args, **options):
        idx = args.index("--junitxml") + 1
        group = Path(args[idx]).stem
        assert options["timeout"] == 240
        seen[group] = [Path(item) for item in args[idx + 1 :]]
        if group == "tests":
            raise subprocess.TimeoutExpired(args, 240, output=b"partial output")
        return subprocess.CompletedProcess(args, 0, "ok", "")

    monkeypatch.setattr(subprocess, "run", execute)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    report = log.read_text()
    assert "previous run passed" not in report
    assert "[tests]" in report and "240" in report and "超时" in report
    assert "partial output" not in report
    paths = [
        p for group in seen.values() for p in group if p.parent == audit.ROOT / "tests"
    ]
    # A passing backend suite cannot cover the responsive tenant switch or
    # the two renderers of the expert questionnaire.
    all_paths = Counter(p for group in seen.values() for p in group)
    assert all_paths[audit.ROOT / "tests/next/test_administration.py"] == 1
    assert all_paths[audit.ROOT / "tests/browser/test_review_device_handoff.py"] == 2
    required = sorted((audit.ROOT / "tests").glob("test_*_closure.py"))
    for path in required:
        assert paths.count(path) == 1
    assert Counter(seen["voice_backend"]) == Counter(
        path for path in required if path.name.startswith("test_voice_")
    )


def test_control_logs_hide_synthetic_request_headers_without_losing_failure(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)

    def execute(args, **options):
        return subprocess.CompletedProcess(
            args,
            1,
            "  - cookie: fdg=fixture-one\nfailed assertion\n",
            "  - X-CSRF-Token: fixture-two\nretry failed\n",
        )

    monkeypatch.setattr(subprocess, "run", execute)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    result = (tmp_path / "controls.log").read_text()
    assert "fixture-" not in result
    assert (
        "[tests]" in result
        and "failed assertion" in result
        and "retry failed" in result
    )


def test_controls_give_each_suite_its_own_disposable_workspace(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    monkeypatch.setenv("FDG_DATA_DIR", str(tmp_path / "untouched"))
    used = {}

    def execute(args, **options):
        group = Path(args[args.index("--junitxml") + 1]).stem
        used[group] = options["env"].get("FDG_DATA_DIR")
        if used[group]:
            path = Path(used[group])
            assert path != tmp_path / "untouched"
            path.mkdir(exist_ok=True)
            (path / "synthetic").touch()
        return subprocess.CompletedProcess(args, 1, "", "probe")

    monkeypatch.setattr(subprocess, "run", execute)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    assert used and all(used.values()) and len(set(used.values())) == len(used)
    assert all(not Path(v).exists() for v in used.values())


def test_integration_backend_runs_once_under_the_original_deadline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    seen = {}

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        seen[Path(args[idx]).stem] = [Path(p) for p in args[idx + 1 :]]
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    target = audit.ROOT / "tests"
    separate = {
        p
        for p in target.glob("test_*_closure.py")
        if p.name.startswith(
            ("test_plugin_", "test_replay_", "test_distribution_", "test_export_")
        )
    }
    separate.add(target / "test_replay_dual_receipts.py")
    separate.add(target / "test_metric_upgrade_closure.py")
    assert Counter(seen["integration_backend"]) == Counter(separate)
    counted = Counter(p for files in seen.values() for p in files if p.parent == target)
    assert all(counted[p] == 1 for p in separate)


def test_experiment_and_model_receipts_run_once_under_original_deadline(
    tmp_path, monkeypatch
):
    """Keep the general suite below its deadline without dropping any receipts."""
    monkeypatch.setattr(audit, "OUT", tmp_path)
    paths = []

    def observe(args, **options):
        i = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        paths.extend((Path(args[i]).stem, Path(p)) for p in args[i + 1 :])
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    folder = audit.ROOT / "tests"
    expected = {
        p
        for p in folder.glob("test_*_closure.py")
        if p.name.startswith(("test_experiment_", "test_model_"))
    }
    expected.update(
        folder / name
        for name in (
            "test_model_media.py",
            "test_mock_model_gateway.py",
            "test_compare_receipt_closure.py",
            "test_feishu_slot_closure.py",
            "test_service_origin_closure.py",
            "test_compare_surface.py",
        )
    )
    assert Counter(p for group, p in paths if group == "receipt_backend") == Counter(
        expected
    )
    assert Counter(p for _, p in paths if p in expected) == Counter(expected)


def test_install_checks_run_once_under_original_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    suites = {}

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        suites[Path(args[idx]).stem] = [Path(p) for p in args[idx + 1 :]]
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    folder = audit.ROOT / "tests"
    expected = set(folder.glob("test_setup*_closure.py"))
    expected.add(folder / "test_verify_preparation_closure.py")
    assert Counter(suites["install_backend"]) == Counter(expected)
    assert Counter(
        p for suite in suites.values() for p in suite if p in expected
    ) == Counter(expected)


def test_ingest_receipts_collected_once_per_renderer_under_original_deadline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    calls = []

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        mode = options["env"].get("FDG_TEST_FRONTEND", "native")
        calls.extend((Path(p), mode) for p in args[idx + 1 :])
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    folder = audit.ROOT / "tests"
    api = folder / "test_capabilities.py"
    browser = folder / "browser" / "test_cap_browser.py"
    for name in (
        "test_draft_recovery.py",
        "test_result_access.py",
        "test_model_profiles_handoff.py",
        "test_model_plan_identity.py",
        "test_model_settlement_conflict.py",
        "test_model_settlement_handoff.py",
    ):
        page = folder / "browser" / name
        assert Counter(m for p, m in calls if p == page) == Counter(["native", "next"])
    assert Counter((p, m) for p, m in calls if p in (api, browser)) == Counter(
        [(api, "native"), (browser, "native"), (browser, "next")]
    )


def test_iteration_monitors_and_workflow_editor_have_full_renderer_coverage(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    calls = []

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        mode = options["env"].get("FDG_TEST_FRONTEND", "native")
        calls.extend((Path(p), mode) for p in args[idx + 1 :])
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    folder = audit.ROOT / "tests"
    editor = folder / "browser" / "test_workflow_binding.py"
    monitor = folder / "next" / "test_automation_ui.py"
    recovery = folder / "next" / "test_automation_source_recovery.py"
    assert Counter(
        (p, m) for p, m in calls if p in (editor, monitor, recovery)
    ) == Counter(
        [(editor, "native"), (editor, "next"), (monitor, "next"), (recovery, "next")]
    )


def test_slow_renderers_keep_every_file_and_original_deadline(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    suites = {}

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        group = Path(args[idx]).stem
        renderer = options["env"].get("FDG_TEST_FRONTEND", "native")
        suites[group] = (renderer, [Path(p).name for p in args[idx + 1 :]])
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    for native, parts in (
        ("settlement_native", ("settlement_next",)),
        ("review_native", ("review_next", "audit_next")),
        ("continuity_native", ("continuity_next", "session_next")),
    ):
        assert suites[native][0] == "native"
        assert all(
            k in suites and suites[k][0] == "next" and suites[k][1] for k in parts
        )
        assert Counter(p for k in parts for p in suites[k][1]) == Counter(
            suites[native][1]
        )
    assert "test_review_device_handoff.py" in suites["questionnaire_next"][1]
    assert "test_automation_source_recovery.py" in suites["monitor_next"][1]
    assert "test_voice_case_continuity.py" in suites["call_next"][1]
    for k in ("questionnaire_next", "monitor_next", "call_next"):
        assert suites[k][0] == "next"
        for name in suites[k][1]:
            assert (
                sum(
                    files.count(name)
                    for mode, files in suites.values()
                    if mode == "next"
                )
                == 1
            )


def test_business_model_and_portfolio_suites_run_on_both_entry_points(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    covered = []

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        renderer = options["env"].get("FDG_TEST_FRONTEND", "native")
        covered.extend((Path(p).name, renderer) for p in args[idx + 1 :])
        assert options["timeout"] == 240
        return subprocess.CompletedProcess(args, 1, "", "check selection")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    for name, renderer in (
        ("test_service_dashboard.py", "next"),
        ("test_voice_service_demo_ui.py", "next"),
        ("test_workbench_browser.py", "native"),
        ("test_dashboard_review_closure.py", "native"),
    ):
        assert [mode for path, mode in covered if path == name] == [renderer], name


def test_source_and_dashboard_evidence_run_once_under_original_deadline(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(audit, "OUT", tmp_path)
    seen = {}

    def observe(args, **options):
        idx = args.index("--junitxml") + 1
        assert options["timeout"] == 240
        seen[Path(args[idx]).stem] = [Path(p) for p in args[idx + 1 :]]
        return subprocess.CompletedProcess(args, 1, "", "manifest only")

    monkeypatch.setattr(subprocess, "run", observe)
    with pytest.raises(RuntimeError, match="controls.log"):
        audit.controls()
    expected = [
        audit.ROOT / "tests" / ("test_" + name + "_closure.py")
        for name in ("dashboard_review", "source_scope", "result_evidence")
    ]
    assert Counter(seen["source_backend"]) == Counter(expected)
    assert Counter(
        p for paths in seen.values() for p in paths if p in expected
    ) == Counter(expected)
