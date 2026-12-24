"""Compose existing assessment plans with repeatable data selection and comparison."""

from dataclasses import dataclass

from fastapi import APIRouter, HTTPException, Query
from pydantic import Field

from . import assessment_runs, voice_assessment_flow_jobs as jobs
from . import voice_assessment_runs as runs
from . import voice_assessment_selection as sources
from .core import digest, load, membership, now
from .voice_assessments import Strict

router = APIRouter(prefix=runs.router.prefix + "/workflows", tags=["自动评测编排"])
U, DB = runs.U, runs.DB
init = jobs.init


class AssessmentWorkflowInput(Strict):
    id: runs.Identifier
    name: runs.Name
    left: sources.SourceSelector
    right: sources.SourceSelector
    policy: sources.SelectionPolicy = "common"
    limit: int = Field(100, ge=1, le=500)
    interval_minutes: int | None = Field(None, ge=15, le=10080)


class StartAssessmentWorkflow(Strict):
    id: runs.Identifier


class ToggleAssessmentWorkflow(Strict):
    enabled: bool


def _workflow(db, scope, workflow_id):
    workflow = jobs.get_workflow(db, scope, workflow_id)
    if not workflow:
        raise HTTPException(404, "找不到本合同版本的评测编排。")
    return workflow


def _source_plan(db, scope, selector):
    row = runs._plan(db, (*scope, selector.plan_id))
    if not row:
        raise HTTPException(404, "找不到本合同版本的评测配置。")
    plan = runs._plan_data(row)
    if selector.kind == "samples":
        adapter = next(
            (
                item
                for item in assessment_runs.catalog()
                if item["id"] == plan["adapter"]
            ),
            None,
        )
        if not adapter or adapter["input_kind"] != "samples":
            raise HTTPException(422, "从样本抽取需要支持内部样本的评测配置。")
        if any(
            metric.get("scenario") not in (None, selector.scenario)
            for metric in plan["definitions"]
        ):
            raise HTTPException(422, "评测配置与抽取场景不一致。")
        runs._current_definitions(plan)
    return plan


@router.get("")
def list_workflows(
    project_id: str,
    version: int,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    scope = runs._scope(db, u, project_id, version)
    return jobs.list_workflows(db, scope, limit, offset)


@router.post("")
def create_workflow(
    project_id: str, version: int, body: AssessmentWorkflowInput, u=U, db=DB
):
    scope = runs._scope(db, u, project_id, version)
    configuration = body.model_dump(exclude_none=True)
    fingerprint = runs._fingerprint(configuration)
    if jobs.get_workflow(db, scope, body.id, required=False):
        return jobs.save_workflow(db, scope, u, configuration, fingerprint)
    try:
        sources.validate_selection(body.left, body.right, body.policy)
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if body.left == body.right:
        raise HTTPException(422, "请为基线和候选选择不同的来源条件。")
    for selector in (body.left, body.right):
        _source_plan(db, scope, selector)
    return jobs.save_workflow(db, scope, u, configuration, fingerprint)


def _selection(db, scope, workflow, as_of):
    selectors = AssessmentWorkflowInput.model_validate(
        {
            name: workflow[name]
            for name in AssessmentWorkflowInput.model_fields
            if name in workflow
        }
    )
    chosen = sources.select_inputs(
        db,
        scope,
        selectors.left,
        selectors.right,
        selectors.policy,
        selectors.limit,
        as_of,
    )
    return selectors, chosen


def _selection_summary(selected):
    return {
        **{
            side: {
                key: selected[side][key]
                for key in ("available", "selected", "unkeyed", "reason")
                if key in selected[side]
            }
            for side in ("left", "right")
        },
        "shared_available": selected["shared_available"],
    }


@router.get("/{workflow_id}/preview")
def preview(project_id: str, version: int, workflow_id: runs.Identifier, u=U, db=DB):
    scope = runs._scope(db, u, project_id, version)
    workflow = _workflow(db, scope, workflow_id)
    as_of = now()
    _, chosen = _selection(db, scope, workflow, as_of)
    return {"selection": _selection_summary(chosen), "as_of": as_of}


@router.post("/{workflow_id}/toggle")
def toggle(
    project_id: str,
    version: int,
    workflow_id: runs.Identifier,
    body: ToggleAssessmentWorkflow,
    u=U,
    db=DB,
):
    scope = runs._scope(db, u, project_id, version)
    return jobs.toggle_workflow(db, scope, workflow_id, body.enabled, u)


@router.get("/{workflow_id}/runs")
def list_executions(
    project_id: str,
    version: int,
    workflow_id: runs.Identifier,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    scope = runs._scope(db, u, project_id, version)
    _workflow(db, scope, workflow_id)
    return jobs.list_executions(db, scope, workflow_id, limit, offset)


@router.post("/{workflow_id}/runs")
def start_execution(
    project_id: str,
    version: int,
    workflow_id: runs.Identifier,
    body: StartAssessmentWorkflow,
    u=U,
    db=DB,
):
    scope = runs._scope(db, u, project_id, version)
    return jobs.enqueue(db, scope, workflow_id, body.id, u)


@router.get("/{workflow_id}/runs/{execution_id}")
def read_execution(
    project_id: str,
    version: int,
    workflow_id: runs.Identifier,
    execution_id: runs.Identifier,
    u=U,
    db=DB,
):
    scope = runs._scope(db, u, project_id, version)
    execution = jobs.get_execution(db, scope, workflow_id, execution_id)
    if not execution:
        raise HTTPException(404, "找不到本合同版本的编排运行。")
    return execution


@dataclass(frozen=True, repr=False)
class _Projection:
    body: runs.EvaluationRunInput
    prepared: runs._PreparedRun
    definitions: list[dict]
    payload: dict
    source: dict
    revisions: dict


def _projection(db, scope, workflow, job, selector, picked, side):
    # Both sides are projected in the same read transaction before scoring.
    if selector.kind == "latest_run":
        return runs._run_data(
            runs._owned_run(db, (*scope, picked["run_id"])), include_cases=True
        )
    plan = _source_plan(db, scope, selector)
    identity = "wf-" + digest(runs.dump([*scope, workflow["id"], job["id"], side]))[:32]
    title = "基线" if side == "left" else "候选"
    body = runs.EvaluationRunInput(
        id=identity,
        name=(workflow["name"][:90] + " · " + title),
        plan_id=selector.plan_id,
        dataset=runs.EvaluationDataset.model_validate(selector.dataset.model_dump()),
        model=runs.EvaluationVersionedName.model_validate(selector.model.model_dump()),
        input=picked["input"],
    )
    key = (*scope, body.id)
    fingerprint = runs._fingerprint(body.model_dump())
    payload, source, revisions = runs._read_internal(
        db, scope, body, plan, as_of=job["as_of"]
    )
    return _Projection(
        body,
        runs._PreparedRun(key, fingerprint, plan),
        runs._current_definitions(plan),
        payload,
        source,
        revisions,
    )


def _steps(waiting=False):
    return [
        {
            "id": key,
            "status": ("waiting" if key == "select" else "pending")
            if waiting
            else "completed",
        }
        for key in ("select", "evaluate", "compare", "report")
    ]


def calculate_execution(connect, job, workflow, current_user):
    """Freeze selections and read evidence; compute with no writer or SQLite lock held."""
    with connect() as snapshot:
        role = membership(snapshot, current_user["id"], job["tenant"])
        if role is None:
            raise HTTPException(403, "编排运行人的工作区授权已失效。")
        scope = runs._scope(
            snapshot,
            dict(role, is_agent=False),
            job["project_id"],
            job["contract_version"],
        )
        config, picked = _selection(snapshot, scope, workflow, job["as_of"])
        summary = _selection_summary(picked)
        if any(not picked[side]["selected"] for side in ("left", "right")) or (
            picked["left"].get("run_id")
            and picked["left"]["run_id"] == picked["right"].get("run_id")
        ):
            return {
                "status": "waiting",
                "message": "当前范围缺少两侧可用数据，请核对选数预览和任务键。",
                "selection": summary,
                "as_of": job["as_of"],
                "steps": _steps(waiting=True),
            }
        projections = {
            side: _projection(
                snapshot,
                scope,
                workflow,
                job,
                getattr(config, side),
                picked[side],
                side,
            )
            for side in ("left", "right")
        }

    prepared = {}
    report_runs = {}
    for side, item in projections.items():
        if isinstance(item, _Projection):
            scored = runs._evaluate_inputs(
                item.body,
                item.prepared.plan,
                item.definitions,
                item.payload,
                item.source,
                item.revisions,
                workflow_id=workflow["id"],
            )
            prepared[side] = (item.body, item.prepared, scored)
            report_runs[side] = {**load(scored[0]), **load(scored[1])}
        else:
            report_runs[side] = item
    comparison = assessment_runs.compare_runs(report_runs["left"], report_runs["right"])
    return {
        "status": "completed",
        "prepared": prepared,
        "comparison": comparison,
        "selection": summary,
        "as_of": job["as_of"],
        "steps": _steps(),
        "left_run_id": report_runs["left"]["id"],
        "right_run_id": report_runs["right"]["id"],
    }


def persist_execution(db, job, workflow, current_user, result):
    """Publish the two scored sides and their receipt in the worker's one transaction."""
    for body, prepared, scored in result["prepared"].values():
        if runs._run(db, prepared.key):
            raise HTTPException(409, "本次编排的结果编号已占用。")
        runs._insert_scored_run(db, body, current_user, prepared, scored)
    return {
        name: value
        for name, value in result.items()
        if name not in ("status", "prepared")
    }
