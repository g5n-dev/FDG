"""Check Git index paths or compare ZIP names with an independent, reviewed list.

Does not read ZIP entry bodies, extract, build, upload or approve a release.
"""

import argparse
import json
import os
import re
import stat
import subprocess
import sys
from itertools import chain, pairwise
from pathlib import Path, PurePosixPath
from unicodedata import normalize
from zipfile import BadZipFile, ZipFile

# This checker can run outside the checkout. Never derive release requirements
# from the candidate, its manifest or whichever modules happen to be installed.
PACKAGE_MARKERS = {"fdg/__init__.py", "tests/__init__.py"}
REQUIRED = {
    ".gitignore",
    "README.md",
    "CONTRIBUTING.md",
    "DEVELOPMENT.md",
    "SECURITY.md",
    "Makefile",
    ".github/workflows/fdg-verify.yml",
    "requirements.txt",
    "requirements-dev.txt",
    "requirements-dev.lock",
    "fdg/main.py",
    "web/app.js",
    "web/mark.svg",
    "frontend/package.json",
    "frontend/package-lock.json",
    "scripts/verify.py",
    # Startup, development, verification and the documented release audit.
    "fdg/__main__.py",
    "fdg/core.py",
    "fdg/frontend.py",
    "fdg/seed.py",
    # Full application modules, including lazy imports and the isolated
    # replay subprocess. The ASGI factory can skip absent route modules.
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
    # Native routes and the JS modules imported from Next, including their
    # transitive dependencies. The candidate and manifest can omit the same file.
    "fdg/workbench.py",
    "web/workspace.js",
    "web/model-draft.js",
    "web/model-config.js",
    "web/model-studio.js",
    "web/portfolio.js",
    "web/member-change.js",
    "web/session-sync.js",
    "web/site-scan.js",
    "web/site-scan-ui.js",
    "web/site-scan.d.ts",
    "web/target-binding.js",
    "web/tool-catalog.js",
    "web/capabilities.js",
    "web/debug-workspace.js",
    "web/cap_ui.js",
    "web/cap_model_ui.js",
    "web/evidence.js",
    "web/case-progress.js",
    "web/assertions.js",
    "web/compare-surface.js",
    "web/trajectory-examples.js",
    "web/assistant.js",
    "web/reviews.js",
    "web/review-score.js",
    "web/review-answer.js",
    "web/review-surface.js",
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
    "fdg/target_binding.py",
    "fdg/capabilities.py",
    # Keep this reviewed set explicit for checks outside a checkout. Next
    # resolves lazy imports and CSS modules even on routes CI never opens.
    "frontend/app/console.css",
    "frontend/app/controls.css",
    "frontend/app/error.tsx",
    "frontend/app/globals.css",
    "frontend/app/layout.tsx",
    "frontend/app/page.tsx",
    "frontend/app/shell.css",
    "frontend/components/Administration.module.css",
    "frontend/components/Administration.tsx",
    "frontend/components/Automation.tsx",
    "frontend/components/Delivery.tsx",
    "frontend/components/Delivery.module.css",
    "frontend/components/Brand.tsx",
    "frontend/components/Dashboard.module.css",
    "frontend/components/Dashboard.tsx",
    "frontend/components/Followup.module.css",
    "frontend/components/Followup.tsx",
    "frontend/components/Login.module.css",
    "frontend/components/Login.tsx",
    "frontend/components/Modeling.module.css",
    "frontend/components/Modeling.tsx",
    "frontend/components/ModulePage.tsx",
    "frontend/components/PortfolioAnalysis.module.css",
    "frontend/components/PortfolioAnalysis.tsx",
    "frontend/components/Shell.tsx",
    "frontend/components/SiteScan.module.css",
    "frontend/components/SiteScan.tsx",
    "frontend/components/SiteInterfaces.tsx",
    "frontend/components/Workbench.tsx",
    "frontend/components/automation/PlanningChat.module.css",
    "frontend/components/automation/PlanningChat.tsx",
    "frontend/components/automation/RunQuestions.tsx",
    "frontend/components/automation/Setup.tsx",
    "frontend/components/automation/automation.module.css",
    "frontend/components/automation/model.ts",
    "frontend/components/automation/planner.ts",
    "frontend/components/automation/useCreation.ts",
    "frontend/components/dashboard/ContourLandscape.tsx",
    "frontend/components/dashboard/Guide.module.css",
    "frontend/components/dashboard/Guide.tsx",
    "frontend/components/evidence/comparison.tsx",
    "frontend/components/evidence/evaluation.tsx",
    "frontend/components/evidence/evidence.module.css",
    "frontend/components/evidence/index.tsx",
    "frontend/components/evidence/overview.tsx",
    "frontend/components/evidence/rubrics.tsx",
    "frontend/components/evidence/shared.tsx",
    "frontend/components/ui/DateFilter.tsx",
    "frontend/components/ui/DateRange.module.css",
    "frontend/components/ui/DateRangeFields.tsx",
    "frontend/components/ui/Feedback.tsx",
    "frontend/components/ui/MetricCard.module.css",
    "frontend/components/ui/MetricCard.tsx",
    "frontend/components/ui/MetricDelta.module.css",
    "frontend/components/ui/MetricDelta.tsx",
    "frontend/components/ui/PageFinder.module.css",
    "frontend/components/ui/PageFinder.tsx",
    "frontend/components/ui/PageHeader.tsx",
    "frontend/components/ui/RevisionDiff.module.css",
    "frontend/components/ui/RevisionDiff.tsx",
    "frontend/components/voice/Annotate.module.css",
    "frontend/components/voice/Annotate.tsx",
    "frontend/components/voice/AssessmentTimeline.tsx",
    "frontend/components/voice/ReviewProgress.module.css",
    "frontend/components/voice/ReviewProgress.tsx",
    "frontend/components/voice/ReviewRatings.tsx",
    "frontend/components/voice/Assessments.module.css",
    "frontend/components/voice/Assessments.tsx",
    "frontend/components/voice/Calls.module.css",
    "frontend/components/voice/Calls.tsx",
    "frontend/components/voice/Contract.tsx",
    "frontend/components/voice/EvaluationRuns.module.css",
    "frontend/components/voice/EvaluationRuns.tsx",
    "frontend/components/voice/EvaluationWorkflows.module.css",
    "frontend/components/voice/EvaluationWorkflows.tsx",
    "frontend/components/voice/Flows.module.css",
    "frontend/components/voice/Flows.tsx",
    "frontend/components/voice/IntentProgress.module.css",
    "frontend/components/voice/IntentProgress.tsx",
    "frontend/components/voice/MetricSubscriptions.module.css",
    "frontend/components/voice/MetricSubscriptions.tsx",
    "frontend/components/voice/Progress.module.css",
    "frontend/components/voice/Progress.tsx",
    "frontend/components/voice/Replay.module.css",
    "frontend/components/voice/Replay.tsx",
    "frontend/components/voice/ReplayAssistant.module.css",
    "frontend/components/voice/ReplayAssistant.tsx",
    "frontend/components/voice/ReplayTree.module.css",
    "frontend/components/voice/ReplayTree.tsx",
    "frontend/components/voice/ReplayViews.module.css",
    "frontend/components/voice/Review.tsx",
    "frontend/components/voice/Schedules.tsx",
    "frontend/components/voice/SharedReplay.tsx",
    "frontend/components/voice/TauVoice.module.css",
    "frontend/components/voice/TauVoice.tsx",
    "frontend/components/voice/Voice.module.css",
    "frontend/components/voice/Work.module.css",
    "frontend/components/voice/Work.tsx",
    "frontend/components/voice/index.tsx",
    "frontend/components/voice/model.ts",
    "frontend/lib/api.ts",
    "frontend/lib/compatibility.ts",
    "frontend/lib/metric-direction.ts",
    "frontend/lib/navigation.ts",
    "frontend/lib/prefs.ts",
    "frontend/lib/types.ts",
    "frontend/eslint.config.mjs",
    "frontend/next.config.mjs",
    "frontend/scripts/check-install.mjs",
    "frontend/scripts/check-sibling-keys.mjs",
    "frontend/scripts/dev.mjs",
    "frontend/scripts/test-planner.mjs",
    "frontend/scripts/test-model-draft.mjs",
    "frontend/scripts/test-model-config.mjs",
    "frontend/tsconfig.json",
    "scripts/benchmark.py",
    "scripts/benchmark_delivery.py",
    "scripts/benchmark_voice.py",
    "scripts/check_tenant_collision.py",
    "scripts/dev.py",
    "scripts/mock_model_gateway.py",
    "scripts/check_distribution.py",
    "scripts/check_python_install.py",
    "scripts/dependency_inventory.py",
    "docs/distribution-audit.md",
    "docs/extensions.md",
    "docs/frontend-attribution.md",
    "docs/release-checklist.md",
    # Linked from both READMEs and the docs index.
    "docs/voice-agent-assessments.md",
    "scripts/smoke_lifecycle.py",
    "scripts/verify_recovery.py",
    "tests/browser/test_trajectory_extra.py",
    "tests/browser/test_workbench_browser.py",
    "tests/browser/test_cap_browser.py",
    "tests/browser/test_tool_connectors.py",
    "tests/support.py",
    # The backend and browser tests import this design template from disk.
    "examples/booking-optimization.flow.yaml",
    # The documented offline Feishu exercise imports the simulator dynamically.
    # A standalone frontend build also succeeds without these Python files.
    "manual/intent-audit/probe_feishu_depth.py",
    "tests/test_feishu_recovery_closure.py",
    "tests/test_cross_flow.py",
    "tests/test_reviews.py",
    # First-run and model setup tests read the guides and launch the replay
    # helper by path. Neither pytest discovery nor import checks find them.
    "tests/test_onboarding_closure.py",
    "README.en.md",
    "docs/first-run.md",
    "manual/scenario-first-run.md",
    "manual/10-replay.md",
    "manual/11-delivery.md",
    "examples/delivery.json",
    "examples/outcomes.json",
    "manual/01-data.md",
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
    # The real-browser exercise imports the loopback portal and reads its
    # synthetic grant. Operator site registries are never part of the demo.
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
    "scripts/replay_demo.py",
    # Offline setup and recovery links from README and CONTRIBUTING.
    "manual/06-engineering.md",
    "manual/replay-upgrade.md",
    "manual/voice-asr.md",
    "manual/02-reviews.md",
    # Discovery by directory can silently drop these browser scenarios.
    "tests/next/test_console_shell_ui.py",
    "tests/browser/test_review_browser.py",
    # Both recovery renderers import opened() during pytest collection.
    "tests/browser/test_review_surface.py",
    "tests/browser/test_review_device_handoff.py",
    # Imported at runtime by the delayed-response scenarios, not at collection.
    "tests/test_review_evidence_closure.py",
    "tests/test_dashboard_review_closure.py",
    "tests/test_sample_access_closure.py",
    "tests/test_case_verification_closure.py",
    "tests/test_measurement.py",
    "tests/test_service_closure.py",
    "tests/test_workbench.py",
    # The dashboard and recovery handoff share browser helpers, API fixtures
    # and a deferred import of the automation worker in the return scenario.
    "tests/next/test_service_dashboard.py",
    "tests/browser/test_experiment_recovery_handoff.py",
    "tests/browser/test_opt_browser.py",
    "tests/next/test_optimization_evidence.py",
    "tests/test_experiment_recovery_closure.py",
    "tests/test_experiment_return_closure.py",
    "tests/test_optimization.py",
    "tests/test_automation.py",
    # Keep recovery, draft and concurrent writer checks with their shared helpers.
    "tests/next/test_automation_ui.py",
    "tests/next/test_delivery_workspace.py",
    "tests/next/test_automation_source_recovery.py",
    "tests/test_domain_closure.py",
    "tests/browser/test_review_draft_handoff.py",
    "tests/next/test_voice_focus_ui.py",
    "tests/test_performance.py",
    "tests/test_capabilities.py",
    "tests/test_result_grant_closure.py",
    # Keep draft recovery, result evidence and model settlement reproducible,
    # including helpers imported only after a fixture has been prepared.
    "tests/browser/test_draft_recovery.py",
    "tests/browser/test_model_handoff.py",
    "tests/browser/test_model_profiles_handoff.py",
    "tests/browser/test_model_plan_identity.py",
    "tests/test_model_usage_closure.py",
    "tests/test_model_partial_closure.py",
    "tests/test_model_finish_closure.py",
    "tests/browser/test_model_finish_handoff.py",
    "tests/browser/test_surface_proposal_handoff.py",
    "tests/browser/test_surface_receipt_handoff.py",
    "tests/browser/test_surface_confirmation.py",
    "tests/browser/test_model_reentry_handoff.py",
    "tests/browser/test_model_settlement_conflict.py",
    "tests/browser/test_model_settlement_handoff.py",
    "tests/test_model_recovery_closure.py",
    "tests/test_model_media.py",
    "tests/test_mock_model_gateway.py",
    "tests/test_model_profiles_closure.py",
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
    # The assessment suites import these contract and cycle fixtures at
    # collection time; the ZIP must keep them even when no route opens them.
    "tests/test_voice_contract.py",
    "tests/test_voice_cycles.py",
    "tests/test_review_partition.py",
    "tests/next/test_administration.py",
    "tests/browser/conftest.py",
    "tests/next/conftest.py",
    "tests/next/test_evaluation_runs_ui.py",
    "tests/next/test_evaluation_workflows_ui.py",
    "tests/next/test_tau_voice_ui.py",
    "tests/next/test_voice_assessments_ui.py",
    "tests/next/test_voice_calls_ui.py",
    "web/base.css",
    "web/capabilities.css",
    "web/index.html",
    "web/optimization.css",
    "web/reviews.css",
    "web/theme.css",
}
PROJECT_LICENSES = {"LICENSE", "LICENSE.md", "LICENSE.txt", "COPYING"}
NOTICES = {
    "THIRD_PARTY_NOTICES.md",
    "THIRD_PARTY_NOTICES.txt",
    "NOTICE",
    "NOTICE.md",
    "NOTICE.txt",
}
EXCLUDED_DIRS = {
    "var",
    ".git",
    ".venv",
    ".venv-asr",
    "__pycache__",
    ".pytest_cache",
    ".mypy_cache",
    ".ruff_cache",
    "artifacts",
    "node_modules",
    ".next",
    "htmlcov",
}
EXCLUDED_SUFFIXES = (
    ".db",
    ".db-wal",
    ".db-shm",
    ".db-journal",
    ".pem",
    ".key",
    ".p12",
    ".pfx",
    ".bak",
    ".log",
    ".pyc",
    ".pyo",
    ".tsbuildinfo",
    ".zip",
    ".zip.sha256",
    ".tar",
    ".tar.gz",
    ".tgz",
    ".onnx",
    ".safetensors",
)
# Demo media is outside the source-only baseline. Keep these paths in sync
# with voice.py and voice_qa_demo.py without importing the application.
VOICE_DEMOS = {
    "service": {
        "fdg/assets/voice-demo.wav",
        *(f"fdg/assets/service-{n:02}.wav" for n in range(1, 6)),
    },
    "quality": {
        f"fdg/assets/qa-{name}.wav"
        for name in ("normal", "silence", "overlap", "followup")
    },
}
MEDIA = {
    ".wav",
    ".mp3",
    ".m4a",
    ".flac",
    ".ogg",
    ".mp4",
    ".mov",
    ".webm",
    ".gif",
    ".svg",
    ".webp",
    ".jpg",
    ".jpeg",
    ".png",
    ".ico",
    ".woff",
    ".woff2",
    ".ttf",
    ".otf",
}


def _valid(name):
    return isinstance(name, str) and all(
        p
        and p not in {".", ".."}
        and not p.endswith((" ", "."))
        and "\\" not in p
        and ":" not in p
        and p.isprintable()
        for p in name.split("/")
    )


def _excluded(name):
    parts = name.casefold().split("/")
    filename = parts[-1]
    return (
        bool(EXCLUDED_DIRS.intersection(parts))
        or any(
            parent == "frontend" and child in {"out", "out-verify"}
            for parent, child in pairwise(parts)
        )
        or filename in {"initial-accounts.txt", ".ds_store", "next-env.d.ts"}
        or filename.startswith(("credentials_", ".coverage"))
        or filename == "model.bin"
        # ZIPs may omit every parent directory entry.
        or any(
            part.startswith((".env", "models--systran--faster-whisper-"))
            for part in parts
        )
        or any(pair == (".cache", "huggingface") for pair in pairwise(parts))
        or ".sqlite" in filename
        or filename.endswith(EXCLUDED_SUFFIXES)
    )


def _unique_object(pairs):
    # A second field must not silently replace a reviewed list or attribution.
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError
    return fields


def _manifest(data):
    if data is None:
        return set(), {}, None, None
    if not isinstance(data, dict):
        raise TypeError
    if data.keys() - {"files", "media", "sizes", "crc32"}:
        # A misspelling must not silently disable the associated check.
        raise ValueError
    files, media = data.get("files"), data.get("media", {})
    if (
        not isinstance(files, list)
        or not files
        or not all(map(_valid, files))
        or len(set(files)) != len(files)
        or not isinstance(media, dict)
        or not all(_valid(name) and _valid(source) for name, source in media.items())
    ):
        raise ValueError
    expected = set(files)
    sizes = data.get("sizes")
    if "sizes" in data and (
        not isinstance(sizes, dict)
        or sizes.keys() != expected
        or any(type(value) is not int or value < 0 for value in sizes.values())
    ):
        raise ValueError
    checksums = data.get("crc32")
    if "crc32" in data:
        if (
            not isinstance(checksums, dict)
            or checksums.keys() != expected
            or any(
                not isinstance(value, str) or not re.fullmatch(r"[A-Fa-f0-9]{8}", value)
                for value in checksums.values()
            )
        ):
            raise ValueError
        checksums = {name: int(value, 16) for name, value in checksums.items()}
    return expected, media, sizes, checksums


def _tree_collisions(entries, folders):
    # ZIP directories are optional. Track every implied parent even when only
    # leaf files are present. A node may be a directory or one regular file.
    nodes: dict[tuple[int, str], tuple[str, bool, int]] = {}
    conflicts = set()
    files = ((name, False) for name, _ in entries)
    directories = ((name, True) for name in folders)
    for name, directory in chain(files, directories):
        parent = 0
        parts = name.split("/")
        for index, part in enumerate(parts):
            branch = directory or index < len(parts) - 1
            key = (parent, normalize("NFC", part).casefold())
            if key in nodes:
                previous, was_branch, parent = nodes[key]
                if previous != part or not (branch and was_branch):
                    conflicts.add("/".join(parts[: index + 1]))
            else:
                parent = len(nodes) + 1
                nodes[key] = (part, branch, parent)
    return conflicts


def inspect_candidate(
    path, manifest=None, *, require_metadata=False, require_voice_demos=False
):
    expected, records, sizes, checksums = _manifest(manifest)
    declared_crc = {}
    invalid = 0
    entries, folders = [], []
    with ZipFile(path) as candidate:
        for entry in candidate.infolist():
            kind = stat.S_IFMT(entry.external_attr >> 16)
            wanted = stat.S_IFDIR if entry.is_dir() else stat.S_IFREG
            name = entry.orig_filename.removesuffix("/")
            if kind not in (0, wanted) or not _valid(name):
                invalid += 1
            elif entry.is_dir():
                folders.append(name)
            else:
                entries.append((name, entry.file_size))
                if checksums is not None:
                    declared_crc[name] = entry.CRC
    # A source tree may be stored at the archive root or in one wrapper folder.
    root = entries[0][0].split("/", 1)[0] + "/" if entries else ""
    if not any(x == root + "README.md" for x, _ in entries) or not all(
        x.startswith(root) for x, _ in entries
    ):
        root = ""
    names = {name.removeprefix(root) for name, _ in entries}
    collisions = {x.removeprefix(root) for x in _tree_collisions(entries, folders)}
    forbidden = {name for name in names if _excluded(name)}
    if root and _excluded(root[:-1]):
        forbidden.add(root)
    for folder in folders:
        if folder + "/" != root and _excluded(folder.removeprefix(root)):
            forbidden.add(folder.removeprefix(root) + "/")
    # Package markers are required but can legitimately have zero bytes.
    missing = (REQUIRED | PACKAGE_MARKERS) - names
    if not names.intersection(PROJECT_LICENSES):
        missing.add("project_license")
    if not names.intersection(NOTICES):
        missing.add("third_party_notices")
    media = {x for x in names if PurePosixPath(x).suffix.lower() in MEDIA}
    records_in_bundle = names - media
    mandatory = REQUIRED | PROJECT_LICENSES | NOTICES | media | set(records.values())
    mismatches, crc_mismatches, empty = set(), set(), set()
    # Name-only source checks remain independent of the optional voice demos.
    metadata = (
        sizes is not None
        or checksums is not None
        or require_metadata
        or require_voice_demos
    )
    zero_bytes = set()
    for filename, count in entries:
        name = filename.removeprefix(root)
        if not count:
            zero_bytes.add(name)
            if metadata and name in mandatory:
                empty.add(name)
        if sizes is not None and name in sizes and sizes[name] != count:
            mismatches.add(name)
        if (
            checksums is not None
            and name in checksums
            and checksums[name] != declared_crc[filename]
        ):
            crc_mismatches.add(name)
    demos = {
        key: {"missing": sorted(paths - names), "empty": sorted(paths & zero_bytes)}
        for key, paths in VOICE_DEMOS.items()
    }
    incomplete = any(row["missing"] or row["empty"] for row in demos.values())
    report = {
        "missing_required": sorted(missing),
        "missing": sorted(expected - names),
        "unexpected": sorted(names - expected) if manifest is not None else [],
        "forbidden": sorted(forbidden),
        "size_mismatches": sorted(mismatches),
        "crc32_mismatches": sorted(crc_mismatches),
        "empty_required": sorted(empty),
        "missing_metadata": [
            key
            for key, value in (("sizes", sizes), ("crc32", checksums))
            if require_metadata and value is None
        ],
        "unused_media_records": sorted(records.keys() - media),
        "invalid_entries": invalid,
        "collisions": sorted(collisions),
        "media_without_record": sorted(
            x for x in media if records.get(x) not in records_in_bundle
        ),
    }
    return {
        "status": "blocked"
        if manifest is None
        or any(report.values())
        or (require_voice_demos and incomplete)
        else "names_match",
        "voice_demo_media": {
            "required": require_voice_demos,
            "status": "incomplete" if incomplete else "paths_present",
            **demos,
        },
        "manifest_checked": manifest is not None,
        "sizes_checked": sizes is not None,
        "crc32_checked": checksums is not None,
        "scope": "仅核对目录中的路径与选定的字节数、CRC32 声明。不读包内正文，不确认内容、版本、许可或可发布性。",
        "file_count": len(entries),
        **report,
    }


def inspect_index(root):
    """Inspect the selected index only. Never read a worktree file or Git blob."""
    if not (root / ".git").exists():
        raise ValueError
    result = subprocess.run(
        [
            "git",
            "--no-optional-locks",
            "-c",
            "core.fsmonitor=false",
            "ls-files",
            "--stage",
            "-z",
        ],
        cwd=root,
        env={
            "PATH": os.environ.get("PATH", os.defpath),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "GIT_TERMINAL_PROMPT": "0",
            "GIT_NO_LAZY_FETCH": "1",
        },
        timeout=20,
        capture_output=True,
        check=True,
    )
    if not result.stdout.endswith(b"\0"):
        raise ValueError
    rows = result.stdout[:-1].split(b"\0")
    invalid = 0
    entries = []
    for raw in rows:
        header, name = raw.decode("utf-8").split("\t", 1)
        mode, _, stage = header.split()
        if mode not in ("100644", "100755") or stage != "0" or not _valid(name):
            invalid += 1
        else:
            entries.append((name, 0))
    forbidden = sorted(name for name, _ in entries if _excluded(name))
    collisions = sorted(_tree_collisions(entries, ()))
    return {
        "status": "blocked"
        if invalid or forbidden or collisions
        else "index_paths_checked",
        "scope": "仅核对 Git 索引的路径与条目类型，不检查文件内容、未跟踪文件、历史提交或分发授权。",
        "file_count": len(rows),
        "forbidden": forbidden,
        "invalid_entries": invalid,
        "collisions": collisions,
    }


def main():
    parser = argparse.ArgumentParser(description="只读核对 Git 索引或源码 ZIP 目录。")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("archive", type=Path, nargs="?")
    source.add_argument(
        "--index", type=Path, help="独立检查 Git 工作区根目录下的已跟踪路径。"
    )
    parser.add_argument(
        "--manifest", type=Path, help="已核对的 JSON 清单。省略时仅盘点，不能通过。"
    )
    parser.add_argument(
        "--require-metadata",
        action="store_true",
        help="除路径外，还必须核对每个文件的字节数与 ZIP 目录中的 CRC32 声明。",
    )
    parser.add_argument(
        "--require-voice-demos",
        action="store_true",
        help="核对客服、质检两套内置演示所需录音，缺失或空文件时阻止通过。",
    )
    args = parser.parse_args()
    if args.index is not None:
        if (
            args.manifest is not None
            or args.require_metadata
            or args.require_voice_demos
        ):
            parser.error(
                "--manifest、--require-metadata 和 --require-voice-demos 仅适用于 ZIP 目录核对。"
            )
        try:
            result = inspect_index(args.index)
        except (OSError, ValueError, subprocess.SubprocessError):
            print(
                "Git 索引不存在、为空或无法读取，未完成核对。请从工作区根目录重试。",
                file=sys.stderr,
            )
            return 2
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return int(result["status"] != "index_paths_checked")
    try:
        manifest = (
            json.loads(
                args.manifest.read_text(encoding="utf-8"),
                object_pairs_hook=_unique_object,
            )
            if args.manifest
            else None
        )
        if args.manifest and manifest is None:
            raise ValueError
        result = inspect_candidate(
            args.archive,
            manifest,
            require_metadata=args.require_metadata,
            require_voice_demos=args.require_voice_demos,
        )
    except (OSError, TypeError, ValueError, BadZipFile):
        print("归档或清单无法解析，未完成核对。", file=sys.stderr)
        return 2
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return int(result["status"] != "names_match")


if __name__ == "__main__":
    sys.exit(main())
