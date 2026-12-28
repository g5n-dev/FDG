"""Closed vocabulary for delivery task pages. No scripts or client-supplied actions."""

from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Field

from .delivery_store import Key, Strict, Version

# Frozen inputs for the v1 exercise. Only the candidate changes on replay.
# Reuse these rows at submission so a report from another demo cannot stand in.
EXAMPLE_CASES = [
    dict(
        case_id="R-01",
        expected="周六 15:00",
        baseline="周五 15:00",
        candidate="周六 15:00",
    ),
    dict(
        case_id="R-02",
        expected="周一 09:00",
        baseline="周一 09:00",
        candidate="周一 09:00",
    ),
    dict(
        case_id="R-03",
        expected="周日 09:00",
        baseline="周日 09:00",
        candidate="周六 09:00",
    ),
    dict(case_id="R-04", expected="周三 14:00", baseline="周三 14:00", candidate=None),
]


class Block(Strict):
    type: Literal["criteria", "evidence", "signoff", "approval"]


class Checklist(Strict):
    type: Literal["checklist"]
    items: list[Key] = Field(min_length=1, max_length=12)


class Guide(Strict):
    type: Literal["guide"]
    stage: Literal["scope", "data", "baseline", "improve", "verify", "handover"]


class Evaluation(Strict):
    type: Literal["evaluation"]
    sample: str = Field(min_length=1, max_length=90, pattern=r"^[^/?#]+$")
    sample_revision: Version
    gold_version: Version
    mode: Literal["full", "io"]


class Comparison(Strict):
    type: Literal["comparison"]
    target: Key
    source: Literal["example", "local"]
    require_no_regression: bool = True
    baseline_run: Key | None = Field(default=None, exclude_if=lambda v: v is None)


Module = Annotated[
    Block | Checklist | Guide | Evaluation | Comparison, Field(discriminator="type")
]


def find(task, kind):
    return next((b for b in task.get("modules", []) if b["type"] == kind), None)


def modules(task):
    """Expand legacy tasks without changing a frozen definition or its digest."""
    submit = "signoff" if task["kind"] == "signoff" else "evidence"
    blocks = task.get("modules")
    if blocks is None:
        before = [{"type": "criteria"}] if task["kind"] == "review" else []
        return [*before, {"type": submit}, {"type": "approval"}]

    kinds = [b["type"] for b in blocks]
    if (
        len(kinds) != len(set(kinds))
        or kinds[-2:] != [submit, "approval"]
        or not set(kinds[:-2])
        <= {"guide", "criteria", "checklist", "evaluation", "comparison"}
    ):
        raise HTTPException(
            422,
            f"{task['id']} 模块不可重复，须以 {submit}、approval 结束。",
        )
    for kind, evidence in (("evaluation", "evaluation"), ("comparison", "debug")):
        if kind in kinds and (
            task["kind"] == "signoff" or task["evidence"] != evidence
        ):
            raise HTTPException(
                422, f"{task['id']} 的 {kind} 模块须绑定 {evidence} 凭据。"
            )
    for block in blocks:
        if "metrics" in task and block.get("stage") == "handover":
            raise HTTPException(
                422, f"{task['id']} 指标契约以独立复测结束，请使用 verify 指引。"
            )
        if (
            block["type"] == "comparison"
            and block.get("baseline_run")
            and block["source"] != "local"
        ):
            raise HTTPException(422, "合成演练使用固定回执，请勿指定自备基线。")
        if block["type"] == "checklist":
            items = block["items"]
            if len(set(items)) != len(items) or any(
                "\n" in x or "\r" in x for x in items
            ):
                raise HTTPException(422, f"{task['id']} 核对项须单行且不能重复。")
    return blocks


def expand(spec):
    tasks = [dict(task, modules=modules(task)) for task in spec["tasks"]]
    return dict(spec, tasks=tasks)


def check_bindings(db, user, spec):
    """Check references only. Reading a definition must never run an assessment."""
    from .core import load, visible_sample
    from .debug_workspace import _read_run, _targets
    from .reviews import require_current_gold
    from .workbench import require_evaluation_access

    targets = None
    for task in spec["tasks"]:
        if block := find(task, "evaluation"):
            sid = block["sample"]
            sample = visible_sample(db, user["tenant"], sid)
            require_evaluation_access(db, user, sid, block["mode"])
            latest = db.execute(
                "SELECT * FROM gold WHERE tenant=? AND sample_id=? ORDER BY revision DESC LIMIT 1",
                (user["tenant"], sid),
            ).fetchone()
            if (
                not latest
                or latest["revision"] != block["gold_version"]
                or sample["revision"] != block["sample_revision"]
            ):
                raise HTTPException(
                    409, f"{task['id']} 请核对当前样本及最新冻结金标版本。"
                )
            require_current_gold(db, sample, latest)
            expected = load(latest["expectation"], {})
            if not isinstance(expected, dict) or not expected:
                raise HTTPException(409, f"{task['id']} 金标没有可执行的期望字段。")
        if block := find(task, "comparison"):
            if targets is None:
                targets = _targets(db, user)
            if block["target"] not in targets:
                raise HTTPException(409, f"{task['id']} 的对照目标不在授权范围内。")
            if ref := block.get("baseline_run"):
                if task["owner"] != user["id"]:
                    raise HTTPException(422, "绑定个人调试基线的任务须由本人执行。")
                meta, _ = _read_run(db, user, targets, ref)
                if meta["target"] != block["target"] or meta["source"] != "local":
                    raise HTTPException(409, "基线报告与指定目标或来源不符。")


def check_submission(task, checks):
    expected = next((b["items"] for b in modules(task) if b["type"] == "checklist"), [])
    if checks != expected:
        raise HTTPException(422, "请按本版任务清单逐项核对后再提交。")


def actions(user, contract, task):
    """Project controls for this read only. Writes recheck live state and identity."""
    if contract["state"] != "active":
        return []
    actor = user["id"]
    if user["role"] == "fde":
        if actor == task["owner"] and task["state"] in ("ready", "returned"):
            return ["submit"]
        if task["claim"] and actor in (task["owner"], contract["definition"]["owner"]):
            return ["withdraw"]
    if (
        user["role"] == "approver"
        and actor == task["reviewer"]
        and actor != task["owner"]
        and task["state"] == "submitted"
    ):
        return ["accept", "reject"]
    return []
