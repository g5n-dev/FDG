"""Offline τ-Voice scoring over the tasks declared in each imported results.json."""

import argparse
import json
import sys
from collections import defaultdict
from math import comb
from pathlib import Path
from statistics import fmean
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, ValidationError

_Name = Annotated[str, Field(min_length=1, max_length=256)]
_Domain = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$")]
_Language = Annotated[str, Field(pattern=r"^[A-Za-z]{2,8}([-_][A-Za-z0-9]{1,8}){0,3}$")]
_Index = Annotated[int, Field(ge=0, lt=2**31)]
_COUNTS = (
    "tasks",
    "scored_tasks",
    "expected_trials",
    "scored_trials",
    "passed_trials",
    "error_trials",
    "unscored_trials",
    "missing_trials",
)


class _Input(BaseModel):
    # Only the projection used for scoring is retained. Ignore transcripts,
    # policies, model credentials, tool arguments and other run artifacts.
    model_config = ConfigDict(strict=True, extra="ignore", allow_inf_nan=False)


class _Benchmark(_Input):
    benchmark_version: _Name
    frame_revision: _Name | None = None
    condition_fingerprint: _Name | None = None
    language: _Language | None = None
    domain: _Domain | None = None
    trials: list[_Index] | None = Field(None, max_length=100)
    selected_task_ids: list[_Name] | None = None
    canonical_task_ids: list[_Name] | None = None


class _Environment(_Input):
    domain_name: _Domain


class _Voice(_Input):
    model: _Name | None = None
    provider: _Name | None = None
    cascaded_config_name: _Name | None = None


class _Context(_Input):
    canonical_task_id: _Name


class _Info(_Input):
    language: _Language | None = None
    num_trials: int = Field(ge=1, le=100)
    environment_info: _Environment
    audio_native_config: _Voice | None = None
    benchmark: _Benchmark | None = None
    language_tasks: dict[str, _Context] | None = None


class _Task(_Input):
    id: _Name | _Index


class _Reward(_Input):
    reward: float


class _Trial(_Input):
    id: _Name | None = None
    task_id: _Name | _Index
    trial: _Index | None = None
    termination_reason: _Name | None = None
    reward: float | None = None
    reward_info: _Reward | None = None


class _Results(_Input):
    info: _Info
    tasks: list[_Task] = Field(min_length=1, max_length=10000)
    simulation_index: list[_Trial] | None = Field(None, max_length=50000)
    simulations: list[_Trial] | None = Field(None, max_length=50000)


def _population(data: _Results) -> tuple[set[str], set[int]]:
    info = data.info
    benchmark = info.benchmark
    tasks = {str(task.id) for task in data.tasks}
    if len(tasks) != len(data.tasks) or any(not key.strip() for key in tasks):
        raise ValueError("任务编号须非空且唯一。")
    trials = set(range(info.num_trials))
    if not benchmark:
        return tasks, trials
    if not benchmark.benchmark_version.startswith("voice-"):
        raise ValueError("请选择 τ-Voice 的语音基准结果。")
    if benchmark.trials is not None:
        trials = set(benchmark.trials)
        if len(trials) != info.num_trials or len(trials) != len(benchmark.trials):
            raise ValueError("基准试验序号须唯一，且数量须与 num_trials 一致。")
    canonical_ids = tasks
    if info.language_tasks:
        if info.language_tasks.keys() != tasks:
            raise ValueError("本地化任务与任务清单不一致。")
        canonical_ids = {
            task.canonical_task_id for task in info.language_tasks.values()
        }
        if len(canonical_ids) != len(tasks):
            raise ValueError("本地化任务的规范编号重复。")
    if benchmark.selected_task_ids is not None and (
        set(benchmark.selected_task_ids) != canonical_ids
        or len(benchmark.selected_task_ids) != len(tasks)
    ):
        raise ValueError("基准所选任务与导入的任务清单不一致。")
    if benchmark.canonical_task_ids is not None and not canonical_ids.issubset(
        benchmark.canonical_task_ids
    ):
        raise ValueError("任务不属于该版本的基准清单。")
    return tasks, trials


def _observations(rows: list[_Trial], tasks: set[str], trials: set[int]) -> dict:
    observations = {}
    ids = set()
    for row in rows:
        trial = row.trial
        if trial is None and len(trials) == 1:
            trial = next(iter(trials))
        task = str(row.task_id)
        if task not in tasks or trial not in trials:
            raise ValueError(
                "请核对任务编号和试验序号。默认从 0 开始，重复试验须提供 trial。"
            )
        if (task, trial) in observations or (row.id is not None and row.id in ids):
            raise ValueError("同一任务和试验只能记录一次，调用编号须唯一。")
        ids.add(row.id)
        reward = row.reward_info.reward if row.reward_info is not None else row.reward
        if "reward" in row.model_fields_set and row.reward != reward:
            raise ValueError("同一条调用的 reward 与 reward_info.reward 冲突。")
        if reward not in (0, 1, None):
            raise ValueError("τ-Voice 的任务奖励须为 0 或 1，尚未评分时留空。")
        observations[task, trial] = (row.id, row.termination_reason, reward)
    return observations


def _check_trajectories(observations: dict, trajectories: list[dict]) -> None:
    # Compare against the same normalized task and trial IDs used for scoring,
    # including the implied index of a single-trial benchmark.
    index = {
        sid: (task, trial, reason, reward)
        for (task, trial), (sid, reason, reward) in observations.items()
        if sid is not None
    }
    for trace in trajectories:
        sid = trace.get("id")
        if not isinstance(sid, str) or sid not in index:
            raise ValueError("通话轨迹与任务结果的模拟编号不一致。")
        task, trial, reason, reward = index[sid]
        try:
            row = _Trial.model_validate({"task_id": task, **trace})
        except ValidationError:
            raise ValueError("请核对通话轨迹的任务编号、试验序号和奖励格式。") from None
        if str(row.task_id) != task or (row.trial is not None and row.trial != trial):
            raise ValueError("轨迹与任务结果的任务编号或试验序号不一致。")
        if reason and row.termination_reason and reason != row.termination_reason:
            raise ValueError("轨迹与任务结果的终止原因不一致。")
        known_rewards = {
            reward,
            row.reward,
            row.reward_info.reward if row.reward_info else None,
        } - {None}
        if len(known_rewards) > 1 or not known_rewards.issubset({0, 1}):
            raise ValueError("轨迹与任务结果的奖励冲突或超出范围。")


def _score_cell(data: _Results, trajectories: list[dict] | None) -> dict:
    info = data.info
    domain = info.environment_info.domain_name
    locale = info.language
    if info.benchmark:
        benchmark = info.benchmark
        if benchmark.domain and benchmark.domain != domain:
            raise ValueError("基准领域与运行环境不一致。")
        if locale and benchmark.language and benchmark.language != locale:
            raise ValueError("基准语种与运行语言不一致。")
        locale = locale or benchmark.language
    tasks, trials = _population(data)
    if data.simulation_index is None and data.simulations is None:
        raise ValueError("请导入含 simulation_index 或 simulations 的 results.json。")
    observations = _observations(
        data.simulation_index or data.simulations or [], tasks, trials
    )
    if (
        data.simulation_index
        and data.simulations
        and (observations != _observations(data.simulations, tasks, trials))
    ):
        raise ValueError("索引与调用明细不一致，请重新导出结果。")

    if trajectories:
        _check_trajectories(observations, trajectories)

    rewards: dict[str, list[int]] = defaultdict(list)
    errors = unscored = 0
    for (task, _), (_, reason, reward) in observations.items():
        if reason in {"infrastructure_error", "unexpected_error"}:
            errors += 1
        elif reward is None:
            unscored += 1
        else:
            rewards[task].append(int(reward))

    expected = len(tasks) * len(trials)
    missing = expected - len(observations)
    counts = [(sum(values), len(values)) for values in rewards.values()]
    # pass^k asks that all k draws without replacement succeed. Keeping k
    # common prevents different tasks from silently leaving the comparison.
    max_k = min((n for _, n in counts), default=0)
    passes = {
        str(k): fmean(comb(success, k) / comb(n, k) for success, n in counts)
        for k in range(1, max_k + 1)
    }
    complete = len(counts) == len(tasks) and missing == unscored == 0
    return {
        "domain": domain,
        "locale": locale or "en",  # Legacy English-only runs have no language key.
        "tasks": len(tasks),
        "scored_tasks": len(counts),
        "expected_trials": expected,
        "scored_trials": sum(n for _, n in counts),
        "passed_trials": sum(success for success, _ in counts),
        "error_trials": errors,
        "unscored_trials": unscored,
        "missing_trials": missing,
        "observed_score": passes.get("1"),
        "score": passes["1"] if complete else None,
        "complete": complete,
        "pass_hat_k": passes,
    }


def score_results(
    results: list[dict], *, trajectories: list[dict] | None = None
) -> dict:
    """Score the imported cells only, without claiming official frame coverage."""
    if not isinstance(results, list) or not 1 <= len(results) <= 64:
        raise ValueError("请选择 1 至 64 个 τ-Voice 结果文件。")
    if trajectories and len(results) != 1:
        raise ValueError("搭配通话轨迹时请选择一个语言和领域的任务结果。")
    cells = {}
    configs = set()
    for raw in results:
        try:
            data = _Results.model_validate(raw)
        except ValidationError:
            raise ValueError(
                "请核对 τ-Voice 结果中的 info、任务清单和调用类型。试验次数为 1 至 100。"
            ) from None
        info = data.info
        voice = info.audio_native_config
        benchmark = info.benchmark
        configs.add(
            (
                voice.model if voice else None,
                voice.provider if voice else None,
                voice.cascaded_config_name if voice else None,
                benchmark.benchmark_version if benchmark else None,
                benchmark.frame_revision if benchmark else None,
                benchmark.condition_fingerprint if benchmark else None,
            )
        )
        if len(configs) > 1:
            raise ValueError("同批结果须来自相同模型、基准版本和运行条件。")
        cell = _score_cell(data, trajectories)
        key = (cell["locale"].casefold().replace("_", "-"), cell["domain"].casefold())
        if key in cells:
            raise ValueError("同一语种和领域只能导入一份结果。")
        cells[key] = cell

    ordered = [cells[key] for key in sorted(cells)]
    scored = [cell["pass_hat_k"] for cell in ordered if cell["scored_trials"]]
    max_k = min(map(len, scored), default=0)
    passes = {
        str(k): fmean(group[str(k)] for group in scored) for k in range(1, max_k + 1)
    }
    complete = all(cell["complete"] for cell in ordered)
    return {
        **{name: sum(cell[name] for cell in ordered) for name in _COUNTS},
        "observed_score": passes.get("1"),
        "score": passes["1"] if complete else None,
        "complete": complete,
        "pass_hat_k": passes,
        "cells": ordered,
    }


def _read_projection(path: Path, schema: type[_Input]) -> dict:
    if path.is_symlink() or not path.is_file():
        raise ValueError("仅支持普通 JSON 文件。")
    return schema.model_validate_json(path.read_bytes()).model_dump(exclude_unset=True)


def _read_results(path: Path) -> dict:
    if path.is_dir():
        path = path / "results.json"
    data = _read_projection(path, _Results)
    if data.get("simulation_index") is not None or data.get("simulations"):
        return data

    # Legacy exports store one complete trajectory per file. Only discover
    # direct siblings in the standard layout, never paths from the input.
    folder = path.parent / "simulations"
    if path.name != "results.json" or not folder.exists():
        return data
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("请检查 simulations 目录。")
    rows: list[dict] = []
    for entry in folder.iterdir():
        if entry.suffix != ".json":
            continue
        if len(rows) >= 50000:
            raise ValueError("每个结果目录至多支持 50000 条调用。")
        rows.append(_read_projection(entry, _Trial))
    if rows:
        data["simulations"] = rows
    return data


def main() -> int:
    parser = argparse.ArgumentParser(description="离线汇总 τ-Voice 任务成绩")
    parser.add_argument(
        "paths", metavar="PATH", type=Path, nargs="+", help="results.json 文件或其目录"
    )
    paths = parser.parse_args().paths
    if len(paths) > 64:
        parser.error("请选择 1 至 64 个 τ-Voice 结果文件。")
    try:
        results = [_read_results(path) for path in paths]
    except (OSError, ValueError, RecursionError):
        # Validation errors can contain credentials or entire conversations.
        print(
            "读取失败，请核对结果路径、文件权限和 τ-Voice JSON 格式。", file=sys.stderr
        )
        return 1
    try:
        task = score_results(results)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    report = {"benchmark": "tau-voice", "version": 1, "task": task, "interaction": None}
    print(json.dumps(report, ensure_ascii=False, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
