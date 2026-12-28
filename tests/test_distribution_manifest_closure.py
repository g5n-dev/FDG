"""Offline source-candidate checks. Fixtures are synthetic names and empty entries."""

import ast
import json
import stat
import subprocess
import sys
from pathlib import Path
from zipfile import ZipFile, ZipInfo

CHECK = Path(__file__).resolve().parents[1] / "scripts/check_distribution.py"
# Independent of the detector. These are entry points, imports and commands
# selected from the README, Makefile and the checked-in verification workflow.
# Keep the reviewed list independent from the candidate and the checker.
BACKEND = [
    "fdg/assessment_ops.py",
    "fdg/assessment_runs.py",
    "fdg/assistant_api.py",
    "fdg/cap_alignment.py",
    "fdg/cap_dialogues.py",
    "fdg/cap_models.py",
    # Browser modeling is loaded by the capabilities router.
    "fdg/site_browser.py",
    "fdg/site_contract.py",
    "fdg/site_model.py",
    "fdg/site_openapi.py",
    "fdg/site_scan.py",
    "fdg/cap_plugins.py",
    "fdg/compare_surface.py",
    "fdg/debug_adapter.py",
    "fdg/debug_workspace.py",
    "fdg/date_acceptance.py",
    "fdg/date_rules.py",
    "fdg/delivery.py",
    "fdg/delivery_dates.py",
    "fdg/delivery_dsl.py",
    "fdg/delivery_evidence.py",
    "fdg/delivery_hooks.py",
    "fdg/delivery_promotion.py",
    "fdg/delivery_site.py",
    "fdg/delivery_store.py",
    "fdg/delivery_tasks.py",
    "fdg/delivery_work.py",
    "fdg/measurement.py",
    "fdg/model_media.py",
    "fdg/opt_automation.py",
    "fdg/opt_evidence.py",
    "fdg/opt_intent.py",
    "fdg/opt_objective.py",
    "fdg/opt_protocol.py",
    "fdg/opt_rules.py",
    "fdg/opt_runner.py",
    "fdg/opt_store.py",
    "fdg/opt_target.py",
    "fdg/optimization.py",
    "fdg/quality.py",
    "fdg/replay_assistant.py",
    "fdg/replay_engine.py",
    "fdg/replay_metrics.py",
    "fdg/replay_notify.py",
    "fdg/replay_protocols.py",
    "fdg/replay_sandbox.py",
    "fdg/replay_store.py",
    "fdg/replay_tree.py",
    "fdg/replay_worker.py",
    "fdg/result_access.py",
    "fdg/result_evidence.py",
    "fdg/review_forms.py",
    "fdg/review_surface.py",
    "fdg/reviews.py",
    "fdg/tau_interaction.py",
    "fdg/tau_voice.py",
    "fdg/trajectory.py",
    "fdg/trajectory_examples.py",
    "fdg/voice.py",
    "fdg/voice_alternatives.py",
    "fdg/voice_asr.py",
    "fdg/voice_assessment_flow_jobs.py",
    "fdg/voice_assessment_runs.py",
    "fdg/voice_assessment_selection.py",
    "fdg/voice_assessment_workflows.py",
    "fdg/voice_assessments.py",
    "fdg/voice_calls.py",
    "fdg/voice_cycles.py",
    "fdg/voice_evaluation.py",
    "fdg/voice_evidence.py",
    "fdg/voice_flows.py",
    "fdg/voice_labels.py",
    "fdg/voice_orders.py",
    "fdg/voice_progress.py",
    "fdg/voice_qa_demo.py",
    "fdg/voice_quality.py",
    "fdg/voice_replay.py",
    "fdg/voice_steps.py",
    "fdg/voice_work.py",
]
# The trusted checkout is independent of the candidate and the release checker.
# Include lazy pages and CSS modules, even when their route is not opened in CI.
NEXT_SOURCES = sorted(
    path.relative_to(CHECK.parents[1]).as_posix()
    for folder in ("app", "components", "lib")
    for path in (CHECK.parents[1] / "frontend" / folder).rglob("*")
    if path.suffix in {".ts", ".tsx", ".css"} and path.is_file()
)
MODEL_CHECKS = [
    "scripts/mock_model_gateway.py",
    "frontend/scripts/test-model-config.mjs",
    "tests/test_model_media.py",
    "tests/test_mock_model_gateway.py",
    "tests/test_model_profiles_closure.py",
    "tests/browser/test_model_profiles_handoff.py",
    "tests/browser/test_model_plan_identity.py",
    "tests/test_model_usage_closure.py",
    "tests/test_model_partial_closure.py",
    "tests/test_model_finish_closure.py",
    "tests/browser/test_model_finish_handoff.py",
]
# The launch tests open these files at run time, outside the import graph.
ONBOARDING = [
    "tests/test_onboarding_closure.py",
    "README.en.md",
    "docs/first-run.md",
    "manual/scenario-first-run.md",
    "manual/10-replay.md",
    "manual/11-delivery.md",
    "examples/delivery.json",
    "examples/outcomes.json",
    "manual/01-data.md",
    "scripts/replay_demo.py",
]
SITE_SCAN_CHECKS = [
    "scripts/demos/site_scan.py",
    "examples/site-scan.json",
    "examples/site-openapi.json",
    "manual/site-scan.md",
    "tests/test_site_browser.py",
    "tests/test_site_openapi.py",
    "tests/test_site_scan.py",
    "tests/browser/test_native_site_scan.py",
    "tests/next/test_site_scan.py",
    "tests/next/test_site_scan_flow.py",
]
REVIEW_PATHS = [
    *ONBOARDING,
    *SITE_SCAN_CHECKS,
    "manual/open-debug.md",
    "tests/test_debug_adapter.py",
    "tests/test_debug_workspace.py",
    "tests/browser/test_delivery.py",
    "tests/test_delivery_contracts.py",
    "tests/test_delivery_dates.py",
    "tests/test_delivery_experiments.py",
    "tests/test_delivery_proposal.py",
    "tests/test_delivery_site.py",
    "tests/test_delivery_work.py",
    "tests/browser/test_debug_workspace.py",
    "tests/browser/test_modeling_layout.py",
    "tests/browser/test_surface_proposal_handoff.py",
    "tests/browser/test_surface_receipt_handoff.py",
    "tests/browser/test_surface_confirmation.py",
    *MODEL_CHECKS,
    "tests/test_review_evidence_closure.py",
    "tests/test_dashboard_review_closure.py",
    "tests/test_sample_access_closure.py",
    "tests/test_case_verification_closure.py",
    "tests/test_measurement.py",
    "tests/test_service_closure.py",
    "tests/test_workbench.py",
    "tests/next/test_service_dashboard.py",
    "tests/next/test_console_shell_ui.py",
    "tests/browser/test_experiment_recovery_handoff.py",
    "tests/browser/test_opt_browser.py",
    "tests/next/test_optimization_evidence.py",
    "tests/test_experiment_recovery_closure.py",
    "tests/test_experiment_return_closure.py",
    "tests/test_optimization.py",
    "tests/test_automation.py",
    "tests/next/test_automation_ui.py",
    "tests/next/test_delivery_workspace.py",
    "tests/next/test_automation_source_recovery.py",
    "tests/test_domain_closure.py",
    "tests/browser/test_review_draft_handoff.py",
    "tests/next/test_voice_focus_ui.py",
    "tests/test_performance.py",
    "tests/test_capabilities.py",
    "tests/test_result_grant_closure.py",
    "tests/browser/test_draft_recovery.py",
    "tests/browser/test_model_handoff.py",
    "tests/browser/test_model_reentry_handoff.py",
    "tests/browser/test_model_settlement_conflict.py",
    "tests/browser/test_model_settlement_handoff.py",
    "tests/test_model_recovery_closure.py",
    "tests/test_result_evidence_closure.py",
    "tests/test_surface_scope_closure.py",
    "tests/browser/test_result_access.py",
    "scripts/result_access.py",
    "tests/test_agent_batch_preflight.py",
    "tests/test_assessment_ops.py",
    "tests/test_assessment_runs.py",
    "tests/test_voice_assessment_flow_jobs.py",
    "tests/test_voice_assessment_runs.py",
    "tests/test_voice_assessment_selection.py",
    "tests/test_voice_assessment_workflows.py",
    "tests/test_tau_interaction.py",
    "tests/test_tau_voice.py",
    "tests/test_voice_assessments.py",
    "tests/test_voice_calls.py",
    "tests/test_voice_contract.py",
    "tests/test_voice_cycles.py",
    "tests/test_review_partition.py",
    "manual/02-reviews.md",
    "manual/06-engineering.md",
    "manual/replay-upgrade.md",
    "manual/voice-asr.md",
    "tests/browser/test_review_browser.py",
    "tests/browser/test_review_surface.py",
    "tests/browser/test_review_device_handoff.py",
    "tests/next/test_administration.py",
]
ENTRYPOINTS = [
    *REVIEW_PATHS,
    "web/mark.svg",
    ".gitignore",
    "DEVELOPMENT.md",
    "docs/extensions.md",
    "docs/frontend-attribution.md",
    "fdg/__init__.py",
    "tests/__init__.py",
    *BACKEND,
    "fdg/__main__.py",
    "fdg/core.py",
    "fdg/frontend.py",
    "fdg/seed.py",
    "fdg/workbench.py",
    "web/index.html",
    "web/workspace.js",
    "web/model-draft.js",
    "web/model-config.js",
    "web/model-studio.js",
    "web/portfolio.js",
    "web/session-sync.js",
    "web/site-scan.js",
    "web/site-scan-ui.js",
    "web/site-scan.d.ts",
    "web/assistant.js",
    "web/evidence.js",
    "web/assertions.js",
    "web/case-progress.js",
    "web/trajectory-examples.js",
    "web/compare-surface.js",
    "web/optimization.js",
    "web/delivery-contracts.js",
    "web/delivery-evaluate.js",
    "web/delivery-mappings.js",
    "web/delivery-metrics.js",
    "web/delivery-modules.js",
    "web/delivery-ui.js",
    "web/delivery-work.js",
    "web/delivery.css",
    "web/delivery.js",
    "web/opt_editor.js",
    "web/opt_intent.js",
    "web/opt_views.js",
    "web/reviews.js",
    "web/review-answer.js",
    "web/review-score.js",
    "web/review-surface.js",
    "web/cap_model_ui.js",
    "web/cap_ui.js",
    "web/member-change.js",
    "web/target-binding.js",
    "web/tool-catalog.js",
    "web/capabilities.js",
    "web/debug-workspace.js",
    "fdg/target_binding.py",
    "fdg/capabilities.py",
    "web/base.css",
    "web/theme.css",
    "web/reviews.css",
    "web/optimization.css",
    "web/capabilities.css",
    "frontend/app/layout.tsx",
    "frontend/app/globals.css",
    "frontend/components/Workbench.tsx",
    "frontend/components/Administration.tsx",
    "frontend/components/Brand.tsx",
    "frontend/components/Modeling.tsx",
    "frontend/components/Modeling.module.css",
    "frontend/components/SiteScan.tsx",
    "frontend/components/SiteInterfaces.tsx",
    "frontend/components/SiteScan.module.css",
    "frontend/components/PortfolioAnalysis.tsx",
    "frontend/components/PortfolioAnalysis.module.css",
    "frontend/lib/api.ts",
    "frontend/lib/navigation.ts",
    "frontend/lib/prefs.ts",
    "frontend/next.config.mjs",
    "frontend/tsconfig.json",
    "frontend/eslint.config.mjs",
    "frontend/scripts/check-install.mjs",
    "frontend/scripts/check-sibling-keys.mjs",
    "frontend/scripts/dev.mjs",
    "frontend/scripts/test-planner.mjs",
    "frontend/scripts/test-model-draft.mjs",
    "scripts/dev.py",
    "scripts/smoke_lifecycle.py",
    "scripts/check_tenant_collision.py",
    "scripts/verify_recovery.py",
    "scripts/benchmark.py",
    "scripts/benchmark_delivery.py",
    "scripts/benchmark_voice.py",
    "tests/support.py",
    "examples/booking-optimization.flow.yaml",
    "manual/intent-audit/probe_feishu_depth.py",
    "tests/test_feishu_recovery_closure.py",
    "tests/test_cross_flow.py",
    "tests/test_reviews.py",
    "tests/browser/test_workbench_browser.py",
    "tests/browser/test_cap_browser.py",
    "tests/browser/test_tool_connectors.py",
    "tests/browser/test_trajectory_extra.py",
    "tests/browser/conftest.py",
    "tests/next/conftest.py",
    "tests/next/test_evaluation_runs_ui.py",
    "tests/next/test_evaluation_workflows_ui.py",
    "tests/next/test_tau_voice_ui.py",
    "tests/next/test_voice_assessments_ui.py",
    "tests/next/test_voice_calls_ui.py",
    "scripts/check_distribution.py",
    "scripts/check_python_install.py",
    "scripts/dependency_inventory.py",
    "docs/distribution-audit.md",
    "docs/release-checklist.md",
    "docs/voice-agent-assessments.md",
]

# Keep the explicit entry points above even when a checkout is itself incomplete.
ENTRYPOINTS.extend(
    name
    for name in NEXT_SOURCES
    if name not in ENTRYPOINTS and name != "frontend/app/page.tsx"
)


CORE = [
    "README.md",
    "CONTRIBUTING.md",
    "SECURITY.md",
    ".github/workflows/fdg-verify.yml",
    "Makefile",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-dev.lock",
    "fdg/main.py",
    "web/app.js",
    "frontend/package.json",
    "frontend/package-lock.json",
    "frontend/app/page.tsx",
    "scripts/verify.py",
    *ENTRYPOINTS,
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    "docs/media-rights.md",
    "fdg/assets/service-01.wav",
    "tests/test_example.py",
]
MEDIA = {
    "fdg/assets/service-01.wav": "docs/media-rights.md",
    "web/mark.svg": "docs/media-rights.md",
}


def candidate(tmp_path, entries, *, symlink=False):
    path = tmp_path / "internal.zip"
    with ZipFile(path, "w") as bundle:
        for name in entries:
            bundle.writestr("FDG/" + name, b"")
        if symlink:
            info = ZipInfo("FDG/docs/example.md")
            info.create_system = 3
            info.external_attr = (stat.S_IFLNK | 0o777) << 16
            bundle.writestr(info, b"")
    return path


def check(path, files, *, media=None, expected=1):
    args = [sys.executable, "-B", str(CHECK), str(path)]
    if files is not None:
        manifest = path.with_suffix(".json")
        manifest.write_text(
            json.dumps({"files": files, "media": media or {}}), encoding="utf-8"
        )
        args.extend(["--manifest", str(manifest)])
    result = subprocess.run(
        args, capture_output=True, text=True, timeout=10, check=False
    )
    assert result.returncode == expected, result.stderr
    return json.loads(result.stdout)


def test_candidate_requires_independent_manifest_and_attribution(tmp_path):
    path = candidate(tmp_path, CORE)
    report = check(path, None)
    assert report["status"] == "blocked" and not report["manifest_checked"]
    assert report["media_without_record"] == list(MEDIA)
    assert check(path, CORE, media=MEDIA, expected=0)["status"] == "names_match"
    report = check(path, CORE, media={next(iter(MEDIA)): "docs/missing.md"})
    assert report["media_without_record"] == list(MEDIA)
    files = [
        x
        for x in CORE
        if x not in {"LICENSE", "THIRD_PARTY_NOTICES.md", "frontend/package-lock.json"}
    ]
    report = check(candidate(tmp_path, files), files, media=MEDIA)
    assert set(report["missing_required"]) == {
        "project_license",
        "third_party_notices",
        "frontend/package-lock.json",
    }


def test_onboarding_includes_the_documented_commands_and_local_helpers():
    from scripts.check_distribution import REQUIRED

    suite = "tests/test_onboarding_closure.py"
    source = ast.parse((CHECK.parents[1] / suite).read_bytes())
    paths = {
        node.value
        for node in ast.walk(source)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and node.value.endswith((".md", ".py"))
    }
    assert {"manual/01-data.md", "scripts/replay_demo.py"} <= paths
    assert {suite, *paths} <= REQUIRED


def test_matching_candidate_and_manifest_cannot_omit_console_components(tmp_path):
    from scripts.check_distribution import inspect_candidate

    omitted = {
        "frontend/app/console.css",
        "frontend/app/shell.css",
        "tests/next/test_console_shell_ui.py",
    }
    omitted.update(
        path
        for path in NEXT_SOURCES
        if path.startswith(
            ("frontend/components/ui/", "frontend/components/dashboard/")
        )
    )
    assert "frontend/components/ui/PageHeader.tsx" in omitted
    files = [name for name in CORE if name not in omitted]
    report = inspect_candidate(
        candidate(tmp_path, files), {"files": files, "media": MEDIA}
    )
    assert report["status"] == "blocked"
    assert report["missing_required"] == sorted(omitted)
    assert not report["missing"] and not report["unexpected"]


def test_matching_candidate_and_manifest_cannot_omit_model_studio(tmp_path):
    from scripts.check_distribution import inspect_candidate

    # A stale source export and its own manifest could agree on all older paths.
    omitted = {
        "fdg/model_media.py",
        "web/model-config.js",
        "web/model-studio.js",
        *MODEL_CHECKS,
    }
    files = [name for name in CORE if name not in omitted]
    report = inspect_candidate(
        candidate(tmp_path, files), {"files": files, "media": MEDIA}
    )
    assert report["status"] == "blocked"
    assert report["missing_required"] == sorted(omitted)
    assert not report["missing"] and not report["unexpected"]


def test_matching_candidate_and_manifest_cannot_omit_open_debug(tmp_path):
    from scripts.check_distribution import inspect_candidate

    # A previous release can omit this entire workflow and still boot.
    omitted = {
        "fdg/debug_adapter.py",
        "fdg/debug_workspace.py",
        "web/debug-workspace.js",
        "manual/open-debug.md",
        "tests/test_debug_adapter.py",
        "tests/test_debug_workspace.py",
        "tests/browser/test_debug_workspace.py",
        "tests/browser/test_modeling_layout.py",
    }
    files = [name for name in CORE if name not in omitted]
    report = inspect_candidate(
        candidate(tmp_path, files), {"files": files, "media": MEDIA}
    )
    assert report["status"] == "blocked"
    assert report["missing_required"] == sorted(omitted)
    assert not report["missing"] and not report["unexpected"]


def test_matching_candidate_and_manifest_cannot_omit_browser_modeling(tmp_path):
    from scripts.check_distribution import inspect_candidate

    omitted = {
        "fdg/site_browser.py",
        "fdg/site_contract.py",
        "fdg/site_model.py",
        "fdg/site_openapi.py",
        "fdg/site_scan.py",
        "web/site-scan.js",
        "web/site-scan-ui.js",
        "web/site-scan.d.ts",
        "frontend/components/SiteScan.tsx",
        "frontend/components/SiteInterfaces.tsx",
        "frontend/components/SiteScan.module.css",
        *SITE_SCAN_CHECKS,
    }
    files = [name for name in CORE if name not in omitted]
    report = inspect_candidate(
        candidate(tmp_path, files), {"files": files, "media": MEDIA}
    )
    assert report["status"] == "blocked"
    assert report["missing_required"] == sorted(omitted)
    assert not report["missing"] and not report["unexpected"]


def test_candidate_never_falls_back_to_contents_of_its_own_zip(tmp_path):
    path = candidate(tmp_path, CORE[:-1] + ["examples/new.json"])
    report = check(path, CORE, media=MEDIA)
    assert report["missing"] == ["tests/test_example.py"]
    assert report["unexpected"] == ["examples/new.json"]
    assert not report["forbidden"]


def test_manifest_cannot_admit_generated_or_private_files(tmp_path):
    unexpected = [
        "account/initial-accounts.txt",
        "custom/state.db-wal",
        "cache/item.sqlite3-shm",
        "other/.env.local",
        "other/credentials_12345678901234567890",
        "docs/dev.pem",
        "frontend/out-verify/index.html",
        "frontend/.next/cache/latest.js",
        "scratch/node_modules/a/index.js",
        "tests/__pycache__/a.pyc",
        "work/model.onnx",
        "artifacts/verify/summary.json",
        "workspace/old.zip.sha256",
        "frontend/next-env.d.ts",
    ]
    report = check(
        candidate(tmp_path, CORE + unexpected), CORE + unexpected, media=MEDIA
    )
    assert set(report["forbidden"]) == set(unexpected)
    assert not report["unexpected"]


def test_candidate_rejects_aliased_or_non_regular_entries(tmp_path):
    report = check(
        candidate(
            tmp_path,
            CORE + ["docs/../demo.md", "Readme.md", "docs\\demo.md"],
            symlink=True,
        ),
        CORE,
        media=MEDIA,
    )
    assert report["invalid_entries"] == 3
    assert report["collisions"] == ["Readme.md"]


def test_candidate_detector_does_not_read_zip_payload(tmp_path, monkeypatch):
    from scripts.check_distribution import inspect_candidate

    path = candidate(tmp_path, CORE)

    def reject(*_args, **_kwargs):
        raise AssertionError("must inspect central directory only")

    monkeypatch.setattr(ZipFile, "open", reject)
    assert (
        inspect_candidate(path, {"files": CORE, "media": MEDIA})["status"]
        == "names_match"
    )


def test_broken_manifests_and_archives_never_report_clean(tmp_path):
    path = candidate(tmp_path, CORE)
    for broken in [["../other"], [*CORE, "README.md"], []]:
        manifest = tmp_path / "bad.json"
        manifest.write_text(json.dumps({"files": broken}), encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-B", str(CHECK), str(path), "--manifest", str(manifest)],
            capture_output=True,
            text=True,
            check=False,
            timeout=10,
        )
        assert result.returncode == 2 and not result.stdout
    path.write_bytes(b"")
    result = subprocess.run(
        [sys.executable, "-B", str(CHECK), str(path)],
        capture_output=True,
        text=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2 and not result.stdout


def test_attribution_requires_exact_versions_and_includes_indirect_licenses(tmp_path):
    from scripts.dependency_inventory import inventory

    (tmp_path / "requirements-dev.lock").write_text(
        "packaging==0.0.0\nfdg-synthetic-missing==0.0.0\nfdg-optional==1 ; python_version < '2'\n",
        encoding="utf-8",
    )
    (tmp_path / "frontend").mkdir()
    lock = {
        "packages": {
            "": {"dependencies": {"sample": "1"}},
            "node_modules/sample": {
                "version": "1",
                "license": "MIT",
                "resolved": "synthetic-placeholder",
            },
            "node_modules/sample/node_modules/other": {"version": "2", "dev": True},
        }
    }
    (tmp_path / "frontend/package-lock.json").write_text(
        json.dumps(lock), encoding="utf-8"
    )
    result = inventory(tmp_path)
    assert [r["state"] for r in result["python"]] == [
        "mismatch",
        "missing",
        "other_platform",
    ]
    assert all(not r.get("license") for r in result["python"])
    assert [r["kind"] for r in result["npm"]] == ["direct", "indirect"]
    assert [r["license"] for r in result["npm"]] == ["MIT", None]
    assert result["unresolved"] == 3
    assert "synthetic-placeholder" not in str(result)
