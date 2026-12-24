"""Synthetic τ-Voice result files, including incomplete and contested imports."""

import json
import subprocess
import sys

import pytest

from fdg.tau_voice import score_results


def cell(domain="airline", locale="en", model="demo"):
    return {
        "info": {
            "environment_info": {"domain_name": domain},
            "audio_native_config": {"model": model},
            "num_trials": 2,
            "language": locale,
        },
        "tasks": [{"id": "1"}, {"id": "2"}],
        "simulation_index": [
            {"task_id": 1, "trial": 0, "reward": 1},
            {"task_id": "1", "trial": 1, "reward": 1},
            {"task_id": "2", "trial": 0, "reward": 0},
            {"task_id": "2", "trial": 1, "reward": 0},
        ],
    }


def test_scores_trials_within_tasks_then_tasks_within_cells():
    first = cell()
    first["simulation_index"][1]["termination_reason"] = "infrastructure_error"
    second = cell("retail")
    second["tasks"].pop()
    second.pop("simulation_index")
    second["simulations"] = [
        {
            "task_id": "1",
            "trial": i,
            "reward_info": {"reward": 1.0},
            "messages": [{"text": "private conversation"}],
        }
        for i in (0, 1)
    ]
    report = score_results([second, first])
    assert report["score"] == report["observed_score"] == 0.75
    assert report["complete"]
    assert report["tasks"] == report["scored_tasks"] == 3
    assert report["passed_trials"] == 3
    assert report["scored_trials"] == 5
    assert report["expected_trials"] == 6
    assert report["error_trials"] == 1
    assert report["pass_hat_k"] == {"1": 0.75}
    assert report["cells"][0]["domain"] == "airline"
    assert report["cells"][1]["pass_hat_k"] == {"1": 1, "2": 1}
    assert "private" not in json.dumps(report)


def test_repeated_trials_all_pass_probability_uses_combinations():
    data = cell()
    data["info"]["num_trials"] = 3
    data["simulation_index"].extend(
        [
            {"task_id": 1, "trial": 2, "reward": 0},
            {"task_id": 2, "trial": 2, "reward": 1},
        ]
    )
    assert score_results([data])["pass_hat_k"] == {"1": 0.5, "2": 1 / 6, "3": 0}


def test_task_with_only_infrastructure_errors_prevents_final_score():
    data = cell()
    for row in data["simulation_index"][2:]:
        row["termination_reason"] = "infrastructure_error"
    report = score_results([data])
    for result in [report, *report["cells"]]:
        assert result["scored_tasks"] == 1 and result["tasks"] == 2
        assert result["missing_trials"] == result["unscored_trials"] == 0
        assert result["error_trials"] == 2 and result["observed_score"] == 1
        assert not result["complete"] and result["score"] is None


def test_zero_reward_infrastructure_failure_unscored_and_missing_are_distinct():
    data = cell()
    data["simulation_index"] = [
        {"task_id": 1, "trial": 0, "reward": 0},
        {"task_id": 1, "trial": 1, "reward": None},
        {
            "task_id": 2,
            "trial": 0,
            "reward": 0,
            "termination_reason": "unexpected_error",
        },
    ]
    report = score_results([data])
    assert not report["complete"] and report["score"] is None
    assert report["observed_score"] == 0
    assert report["scored_trials"] == report["missing_trials"] == 1
    assert report["error_trials"] == report["unscored_trials"] == 1
    assert report["scored_tasks"] == 1
    for row in data["simulation_index"]:
        row["termination_reason"] = "infrastructure_error"
    data["simulation_index"].append(
        {"task_id": 2, "trial": 1, "termination_reason": "infrastructure_error"}
    )
    report = score_results([data])
    assert report["observed_score"] is None and not report["complete"]
    assert report["error_trials"] == 4 and report["pass_hat_k"] == {}


def test_preserves_explicit_trial_indices_and_localized_task_mapping():
    data = cell(locale="zh")
    data["info"]["benchmark"] = {
        "benchmark_version": "voice-v2",
        "domain": "airline",
        "language": "zh",
        "trials": [1, 2],
        "canonical_task_ids": ["a", "b", "c"],
        "selected_task_ids": ["a", "b"],
    }
    data["info"]["language_tasks"] = {
        "1": {"canonical_task_id": "a"},
        "2": {"canonical_task_id": "b"},
    }
    for row in data["simulation_index"]:
        row["trial"] += 1
    assert score_results([data])["score"] == 0.5
    data["info"]["language_tasks"]["2"]["canonical_task_id"] = "c"
    with pytest.raises(ValueError):
        score_results([data])


@pytest.mark.parametrize(
    "patch",
    [
        {"task_id": 3},
        {"task_id": "2"},
        {"trial": 2},
        {"trial": True},
        {"reward": True},
        {"reward": -1},
        {"reward": 0.5},
        {"reward": "1"},
        {"reward": float("inf")},
        {"reward_info": {"reward": 0}},
    ],
)
def test_rejects_unknown_duplicate_or_nonbinary_trials(patch):
    data = cell()
    data["simulation_index"][0].update(patch)
    with pytest.raises(ValueError):
        score_results([data])


def test_conflicting_summaries_cells_and_models_fail_closed():
    data = cell()
    data["simulations"] = [{"task_id": 1, "trial": 0, "reward_info": {"reward": 1}}]
    for documents in (
        [data],
        [cell(), cell()],
        [cell(), cell("retail", model="another")],
        [cell() | {"tasks": [{"id": 1}, {"id": "1"}]}],
        [cell() | {"simulation_index": None}],
        [cell() | {"info": {"num_trials": 0}}],
        [],
    ):
        with pytest.raises(ValueError):
            score_results(documents)


def run_cli(*paths):
    return subprocess.run(
        [sys.executable, "-m", "fdg.tau_voice", *paths],
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_cli_large_directory_with_index_and_another_file(tmp_path):
    first, second = cell(), cell("retail")
    root = tmp_path / "first"
    (root / "simulations").mkdir(parents=True)
    (root / "results.json").write_text(json.dumps(first) + " " * (13 * 1024**2))
    (root / "simulations" / "ignored.json").write_text("bad data")
    file = tmp_path / "second.json"
    file.write_text(json.dumps(second))
    process = run_cli(file, root)
    assert process.returncode == 0 and process.stderr == ""
    assert json.loads(process.stdout) == {
        "benchmark": "tau-voice",
        "version": 1,
        "task": score_results([first, second]),
        "interaction": None,
    }


def test_cli_legacy_split_trajectories_and_reject_symlinks(tmp_path):
    root = tmp_path / "legacy"
    folder = root / "simulations"
    folder.mkdir(parents=True)
    data = cell()
    rows = data.pop("simulation_index")
    file = root / "results.json"
    file.write_text(json.dumps(data))
    for idx, row in enumerate(rows):
        row["reward_info"] = {"reward": row.pop("reward")}
        row["messages"] = ["private transcript"]
        (folder / f"{idx}.json").write_text(json.dumps(row))
    process = run_cli(file)
    assert process.returncode == 0 and process.stderr == ""
    assert json.loads(process.stdout)["task"] == score_results([cell()])
    external = tmp_path / "private.json"
    (folder / "0.json").rename(external)
    (folder / "0.json").symlink_to(external)
    process = run_cli(root)
    assert process.returncode != 0 and process.stdout == ""
    assert process.stderr and "private" not in process.stderr


def test_cli_validation_does_not_echo_input(tmp_path):
    file = tmp_path / "results.json"
    data = cell()
    data["simulation_index"][0]["reward"] = "private token"
    file.write_text(json.dumps(data))
    process = run_cli(tmp_path)
    assert process.returncode != 0 and process.stdout == ""
    assert process.stderr and "private" not in process.stderr


def test_trace_must_agree_with_implied_trial_number_and_known_outcome():
    data = cell()
    data["info"]["num_trials"] = 1
    data["tasks"] = [{"id": "1"}]
    data["simulation_index"] = [
        {"id": "s", "task_id": "1", "reward": 1, "termination_reason": "user_stop"}
    ]
    trace = {"id": "s", "task_id": 1, "trial": 0, "reward_info": {"reward": 1}}
    assert score_results([data], trajectories=[trace])["score"] == 1
    for patch in (
        {"trial": 17},
        {"termination_reason": "infrastructure_error"},
        {"reward_info": {"reward": 0}},
        {"reward": 0},
        {"reward": True},
    ):
        with pytest.raises(ValueError):
            score_results([data], trajectories=[trace | patch])
    data["info"]["benchmark"] = {"benchmark_version": "voice-v2", "trials": [17]}
    assert score_results([data], trajectories=[trace | {"trial": 17}])["score"] == 1
    with pytest.raises(ValueError):
        score_results([data], trajectories=[trace])
