"""Typed, forward-only local procedures. No provider dispatch or executable expressions."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Step(Strict):
    id: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
    kind: Literal["collect", "condition", "manual", "action", "receipt", "handoff"]
    title: str = Field(default="", max_length=100)
    owner: str = Field(default="", max_length=100)
    field: str = Field(default="", max_length=80)
    op: Literal["present", "equals", "not_equals"] = "present"
    value: str = Field(default="", max_length=200)
    yes: str = Field(default="next", max_length=40)
    no: str = Field(default="handoff", max_length=40)


class Definition(Strict):
    name: str = Field(max_length=100)
    trigger: Literal["confirmed", "predicted"] = "confirmed"
    steps: list[Step] = Field(max_length=24)


TERMINALS = {"handoff", "stop", "done"}
CALL_FIELDS = {
    "call.receipt",
    "call.resolved",
    "call.transferred",
    "call.external_id",
    "call.risks",
}


def validate(definition: Definition, mode: str) -> list[str]:
    issues = []
    if not definition.name:
        issues.append("请填写流程名称。")
    steps = definition.steps
    if not steps:
        return [*issues, "至少配置一个步骤。业务路径尚未确定时可以先指定人工接手。"]
    index = {s.id: i for i, s in enumerate(steps)}
    if len(index) != len(steps) or index.keys() & (TERMINALS | {"next"}):
        issues.append("步骤编号重复或占用了保留名称。")
    reachable = {0}
    inputs = set()
    for i, s in enumerate(steps):
        prefix = f"第 {i + 1} 步"
        if i not in reachable:
            issues.append(prefix + "没有可达的上游分支。")
        if not s.title or not s.owner:
            issues.append(prefix + "请填写名称和负责队列或系统。")
        if s.kind == "handoff":
            continue
        if not s.field or s.field in {"__proto__", "constructor", "prototype"}:
            issues.append(prefix + "请提供有效的事实字段。")
        if s.field.casefold().startswith("call."):
            if s.field not in CALL_FIELDS:
                issues.append(prefix + "含未知的通话字段。")
            elif mode == "io" and s.field in {"call.receipt", "call.resolved"}:
                issues.append(prefix + "在仅会话工作区无法使用业务回执或解决结果。")
            if s.kind in {"manual", "action"}:
                issues.append(prefix + "需要独立的人工决定或办理结果字段。")
            if s.kind == "receipt" and s.yes == "done" and s.field != "call.receipt":
                issues.append(prefix + "请使用回执字段核验完成，不能只凭通话属性。")
        if s.kind in {"manual", "action", "receipt"} and s.field in inputs:
            issues.append(prefix + "请使用独立的办理或回执字段，不能复用先前的输入。")
        # Reading a prior fact for branching is allowed. A receipt cannot be
        # satisfied by the same value a preceding data collection step accepted.
        inputs.add(s.field)
        if s.op != "present" and not s.value:
            issues.append(prefix + "比较条件缺少目标值。")
        branches = [(s.yes, True)]
        if s.op != "present":
            branches.append((s.no, False))
        for destination, positive in branches:
            if destination in TERMINALS:
                if destination == "done" and not (positive and s.kind == "receipt"):
                    issues.append(prefix + "只有回执核验通过才能标记完成。")
                continue
            to = i + 1 if destination == "next" else index.get(destination, -1)
            if to <= i or to >= len(steps):
                issues.append(prefix + "请指向有效的后续步骤或结束方式。")
            elif i in reachable:
                reachable.add(to)
    return list(dict.fromkeys(issues))


def evaluate(definition: Definition, facts: dict[str, str]) -> dict:
    """Resolve one path against a fact snapshot. A missing fact is never a negative answer."""
    steps = definition.steps
    by_id = {s.id: i for i, s in enumerate(steps)}
    index = 0
    trace = []
    for _ in steps:
        s = steps[index]
        row = {"id": s.id, "title": s.title, "owner": s.owner, "result": ""}
        trace.append(row)
        current = {"at": s.id, "trace": trace}
        if s.kind == "handoff":
            row["result"] = "转交人工"
            return dict(**current, status="handoff", reason=f"等待「{s.owner}」接手。")
        actual = facts.get(s.field, "").strip()
        if not actual:
            row["result"] = "缺少事实"
            return dict(
                **current,
                status="waiting",
                reason=f"等待「{s.owner}」提供「{s.field}」。",
            )
        met = s.op == "present" or (
            actual == s.value if s.op == "equals" else actual != s.value
        )
        row["result"] = "条件满足" if met else "条件不满足"
        dest = s.yes if met else s.no
        if dest == "done" and s.kind == "receipt" and met:
            return dict(
                **current, status="verified", reason="已满足本地配置的回执条件。"
            )
        if dest == "handoff":
            return dict(
                **current, status="handoff", reason=f"按分支交由「{s.owner}」复核。"
            )
        if dest == "stop":
            return dict(**current, status="stopped", reason="本条路径已按配置停止。")
        index = index + 1 if dest == "next" else by_id[dest]
    raise ValueError("流程缺少有效结束节点")
