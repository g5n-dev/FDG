"""Saved evaluation plans and immutable, contract-scoped comparison runs."""

from collections import defaultdict
from dataclasses import dataclass
import json
from typing import Annotated, Literal

from anyio import to_thread
from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import Field, ValidationError

from . import assessment_ops, assessment_runs, voice_assessments
from .core import (
    actor,
    audit,
    concurrency_limit,
    digest,
    dump,
    get_db,
    load,
    now,
    suspend_writer,
)
from .voice_assessments import Scenario, Strict

router = APIRouter(
    prefix=voice_assessments.PATH + "/evaluations", tags=["语音评测配置与对比"]
)
U, DB = Depends(actor), Depends(get_db)
Identifier = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$")]
CaseKey = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,119}$")]
Name = Annotated[str, Field(min_length=1, max_length=100)]
MetricID = Annotated[str, Field(min_length=1, max_length=160)]
_batch_limit = concurrency_limit("fdg_assessment_batches", 2)


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_assessment_plans(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            id TEXT NOT NULL, created_at TEXT NOT NULL, fingerprint TEXT NOT NULL,
            configuration TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,id),
            FOREIGN KEY(tenant,project_id,contract_version)
                REFERENCES voice_contracts(tenant,project_id,version)
        );
        CREATE TABLE IF NOT EXISTS voice_assessment_runs(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            id TEXT NOT NULL, plan_id TEXT NOT NULL, created_at TEXT NOT NULL,
            fingerprint TEXT NOT NULL, metadata TEXT NOT NULL, output TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,id),
            FOREIGN KEY(tenant,project_id,contract_version,plan_id)
                REFERENCES voice_assessment_plans(tenant,project_id,contract_version,id)
        );
    """)


class EvaluationThreshold(Strict):
    op: Literal["gte", "lte"]
    value: float = Field(ge=-(10**15), le=10**15)


class EvaluationPlanInput(Strict):
    id: Identifier
    name: Name
    adapter: MetricID
    method_profile: CaseKey | None = None
    metric_ids: list[MetricID] = Field(min_length=1, max_length=40)
    thresholds: dict[MetricID, EvaluationThreshold] = Field(
        default_factory=dict, max_length=40
    )


class EvaluationVersionedName(Strict):
    name: Name
    version: Name


class EvaluationDataset(EvaluationVersionedName):
    case_namespace: CaseKey | None = None


class EvaluationRunInput(Strict):
    id: Identifier
    name: Name
    plan_id: Identifier
    dataset: EvaluationDataset
    model: EvaluationVersionedName
    input: dict = Field(min_length=1, max_length=40)


class AssessmentCaseRef(Strict):
    case_id: CaseKey
    sample_id: Identifier


class InternalSampleSelection(Strict):
    scenario: Scenario
    samples: list[AssessmentCaseRef] = Field(min_length=1, max_length=500)


class SavedBenchmarkSelection(Strict):
    benchmark_id: Identifier


def _scope(db, user, project_id, version):
    scope = voice_assessments._scope(db, user, project_id, version)
    if user["mode"] != "full":
        raise HTTPException(403, "保存评测和跨批次对比需要完整接入权限。")
    return scope


def _fingerprint(value):
    try:
        return digest(
            json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)
        )
    except (ValueError, RecursionError):
        raise HTTPException(422, "评测参数含无效数值或嵌套过深。") from None


def _plan(db, key):
    return db.execute(
        """SELECT configuration,fingerprint,created_at FROM voice_assessment_plans
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()


def _run(db, key):
    return db.execute(
        """SELECT metadata,output,fingerprint,created_at FROM voice_assessment_runs
           WHERE tenant=? AND project_id=? AND contract_version=? AND id=?""",
        key,
    ).fetchone()


def _plan_data(row):
    return {**load(row["configuration"]), "created_at": row["created_at"]}


def _run_data(row, *, include_cases=False):
    result = load(row["output"])
    if not include_cases:
        result.pop("cases", None)
        result.pop("annotation_revisions", None)
    return {**load(row["metadata"]), **result, "created_at": row["created_at"]}


def _summary(run):
    return {**load(run["metadata"]), "created_at": run["created_at"]}


def _repeated(row, fingerprint):
    if not row:
        return False
    if row["fingerprint"] != fingerprint:
        raise HTTPException(409, "该编号已有记录，请为新的配置或运行使用新编号。")
    return True


@router.get("/catalog")
def catalog(project_id: str, version: int, u=U, db=DB):
    _scope(db, u, project_id, version)
    return {"adapters": assessment_runs.catalog()}


@router.get("/plans")
def list_plans(
    project_id: str,
    version: int,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    scope = _scope(db, u, project_id, version)
    rows = db.execute(
        """SELECT configuration,created_at FROM voice_assessment_plans
           WHERE tenant=? AND project_id=? AND contract_version=?
           ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",
        (*scope, limit + 1, offset),
    ).fetchall()
    return {
        "items": [_plan_data(row) for row in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


@router.post("/plans")
def save_plan(project_id: str, version: int, body: EvaluationPlanInput, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
    key = (*scope, body.id)
    data = body.model_dump()
    fingerprint = _fingerprint(data)
    prior = _plan(db, key)
    if _repeated(prior, fingerprint):
        return _plan_data(prior)
    if body.adapter == "external@1" and not body.method_profile:
        raise HTTPException(422, "第三方汇总须填写可核对的评测方法口径版本。")
    try:
        definitions = assessment_runs.resolve_plan(
            body.adapter, body.metric_ids, data["thresholds"]
        )
    except ValueError as error:
        raise HTTPException(422, str(error)) from None
    if len({item["scenario"] for item in definitions if item.get("scenario")}) > 1:
        raise HTTPException(422, "请为不同场景分别保存评测配置。")
    configuration = {**data, "definitions": definitions}
    created_at = now()
    db.execute(
        """INSERT INTO voice_assessment_plans
           (tenant,project_id,contract_version,id,created_at,fingerprint,configuration)
           VALUES(?,?,?,?,?,?,?)""",
        (*key, created_at, fingerprint, dump(configuration)),
    )
    audit(
        db,
        u,
        "voice.assessment.plan",
        body.id,
        {
            "project_id": project_id,
            "contract_version": version,
            "adapter": body.adapter,
            "metrics": len(definitions),
        },
    )
    return {**configuration, "created_at": created_at}


@router.get("/plans/{plan_id}")
def read_plan(project_id: str, version: int, plan_id: str, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
    row = _plan(db, (*scope, plan_id))
    if not row:
        raise HTTPException(404, "找不到本合同版本的评测配置。")
    return _plan_data(row)


@router.get("/runs")
def list_runs(
    project_id: str,
    version: int,
    limit: int = Query(100, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    scope = _scope(db, u, project_id, version)
    rows = db.execute(
        """SELECT metadata,created_at FROM voice_assessment_runs
           WHERE tenant=? AND project_id=? AND contract_version=?
           ORDER BY created_at DESC,id LIMIT ? OFFSET ?""",
        (*scope, limit + 1, offset),
    ).fetchall()
    return {
        "items": [_summary(row) for row in rows[:limit]],
        "next_offset": offset + limit if len(rows) > limit else None,
    }


def _owned_run(db, key):
    row = _run(db, key)
    if not row:
        raise HTTPException(404, "找不到本合同版本的评测运行。")
    return row


@router.get("/runs/{run_id}")
def read_run(project_id: str, version: int, run_id: str, u=U, db=DB):
    scope = _scope(db, u, project_id, version)
    return _run_data(_owned_run(db, (*scope, run_id)))


@router.get("/compare")
def compare(
    project_id: str, version: int, left: Identifier, right: Identifier, u=U, db=DB
):
    scope = _scope(db, u, project_id, version)
    first, second = _comparison_runs(db, scope, left, right)
    return assessment_runs.compare_runs(first, second)


def _comparison_runs(db, scope, left, right):
    if left == right:
        raise HTTPException(422, "请选择两次不同的运行。")
    first = _run_data(_owned_run(db, (*scope, left)), include_cases=True)
    second = _run_data(_owned_run(db, (*scope, right)), include_cases=True)
    return first, second


@router.get("/compare/cases")
def compare_cases(
    project_id: str,
    version: int,
    left: Identifier,
    right: Identifier,
    metric: MetricID,
    limit: int = Query(25, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    u=U,
    db=DB,
):
    scope = _scope(db, u, project_id, version)
    first, second = _comparison_runs(db, scope, left, right)
    items = assessment_runs.compare_case_rows(first, second, metric)
    return {
        "items": items[offset : offset + limit],
        "total": len(items),
        "next_offset": offset + limit if len(items) > offset + limit else None,
    }


def _read_internal(db, scope, body, plan, *, as_of=None):
    data = InternalSampleSelection.model_validate(body.input)
    ids = [case.sample_id for case in data.samples]
    if len(set(ids)) != len(ids) or len({case.case_id for case in data.samples}) != len(
        ids
    ):
        raise ValueError("样本编号和任务键在一次运行内应各自唯一。")
    if plan["adapter"] == "inhouse@1" and any(
        (op := assessment_ops.OPERATORS.get(metric_id)) is None
        or op.scenario != data.scenario
        for metric_id in plan["metric_ids"]
    ):
        raise ValueError("配置的指标须属于本次运行的场景。")
    # Only placeholders, never identifiers from the request, are interpolated.
    placeholders = ",".join("?" for _ in ids)
    rows = db.execute(
        """SELECT id,payload FROM voice_assessment_samples
           WHERE tenant=? AND project_id=? AND contract_version=? AND scenario=?
           AND id IN ("""
        + placeholders
        + ")",
        (*scope, data.scenario, *ids),
    )
    samples = {row["id"]: load(row["payload"]) for row in rows}
    if samples.keys() != set(ids):
        raise HTTPException(404, "当前合同的指定场景中找不到部分样本。")
    if any(
        (sample["model"], sample["version"]) != (body.model.name, body.model.version)
        for sample in samples.values()
    ):
        raise ValueError("内部样本的模型名称和版本须与本次运行一致。")
    annotations: dict[str, list[dict]] = defaultdict(list)
    if as_of is None:
        review_query = (
            voice_assessments._LATEST + " AND a.sample_id IN (" + placeholders + ")"
        )
        review_args = (*scope, *ids)
    else:
        # Retrying an automatic run must use the revisions available at its cutoff.
        review_query = (
            """
            SELECT sample_id,reviewer,revision,payload,created_at FROM (
                SELECT sample_id,reviewer,revision,payload,created_at,
                  row_number() OVER (
                    PARTITION BY sample_id,reviewer ORDER BY revision DESC
                  ) AS position
                FROM voice_assessment_annotations
                WHERE tenant=? AND project_id=? AND contract_version=?
                  AND created_at<=? AND sample_id IN ("""
            + placeholders
            + """)
            ) AS a WHERE position=1"""
        )
        review_args = (*scope, as_of, *ids)
    for row in db.execute(
        review_query + " ORDER BY a.sample_id,a.reviewer", review_args
    ):
        annotations[row["sample_id"]].append(voice_assessments._annotation(row))

    cases = {
        case.case_id: {
            "sample": samples[case.sample_id],
            "annotations": annotations[case.sample_id],
        }
        for case in data.samples
    }
    references = [
        {
            "case_id": case.case_id,
            "sample_id": case.sample_id,
            "review_count": len(annotations[case.sample_id]),
        }
        for case in data.samples
    ]
    revisions = {
        sample_id: [(review["reviewer"], review["revision"]) for review in reviews]
        for sample_id, reviews in annotations.items()
    }
    return (
        {"rows": [{"case_id": key, **value} for key, value in cases.items()]},
        {"kind": "samples", "scenario": data.scenario, "samples": references},
        revisions,
    )


def _inputs(db, scope, body, plan):
    adapters = {info["id"]: info for info in assessment_runs.catalog()}
    kind = adapters[plan["adapter"]]["input_kind"]
    if kind == "samples":
        return _read_internal(db, scope, body, plan)
    if kind == "benchmark":
        data = SavedBenchmarkSelection.model_validate(body.input)
        row = voice_assessments._benchmark_row(db, (*scope, data.benchmark_id))
        if not row:
            raise HTTPException(404, "找不到本合同版本的基准结果。")
        return (
            {"report": load(row["report"])},
            {"kind": "benchmark", "benchmark_id": data.benchmark_id},
            {},
        )
    return body.input, {"kind": "json"}, {}


@dataclass(frozen=True)
class _PreparedRun:
    key: tuple[str, str, int, str]
    fingerprint: str
    plan: dict


def _prepare_run(project_id, version, body, u, db):
    scope = _scope(db, u, project_id, version)
    key = (*scope, body.id)
    fingerprint = _fingerprint(body.model_dump())
    prior = _run(db, key)
    if _repeated(prior, fingerprint):
        return _run_data(prior)
    record = _plan(db, (*scope, body.plan_id))
    if not record:
        raise HTTPException(404, "找不到本合同版本的评测配置。")
    prepared = _PreparedRun(key, fingerprint, _plan_data(record))
    db.commit()
    return prepared


def _check_current_actor(request, db, prepared, original):
    current = actor(request, db)
    tenant, project_id, version, _ = prepared.key
    if (current["tenant"], current["id"]) != (tenant, original["id"]):
        raise HTTPException(403, "工作区权限已改变，请重新登录后运行。")
    return _scope(db, current, project_id, version), current


def _current_definitions(plan):
    try:
        current = assessment_runs.resolve_plan(
            plan["adapter"], plan["metric_ids"], plan["thresholds"]
        )
    except ValueError:
        raise HTTPException(409, "当前缺少该配置所需的评测插件或指标版本。") from None
    if current != plan["definitions"]:
        raise HTTPException(409, "注册的评测定义与已保存配置不同，请创建新的评测配置。")
    return current


def _score_run(request, body, original, prepared):
    plan = prepared.plan
    current = _current_definitions(plan)
    try:
        # Freeze the evidence and review revisions in a short read snapshot.
        with request.app.state.connect() as snapshot:
            scope, _ = _check_current_actor(request, snapshot, prepared, original)
            payload, source, revisions = _inputs(snapshot, scope, body, plan)
        return _evaluate_inputs(body, plan, current, payload, source, revisions)
    except ValidationError:
        raise HTTPException(422, "评测输入不符合所选适配器的格式。") from None
    except ValueError as error:
        raise HTTPException(422, str(error)) from None


def _evaluate_inputs(
    body, plan, current, payload, source, revisions, *, workflow_id=None
):
    source = {**source, "fingerprint": _fingerprint(payload)}
    scored = assessment_runs.calculate(
        plan["adapter"], current, plan["thresholds"], payload
    )
    metadata = body.model_dump(exclude={"input"}, exclude_none=True)
    metadata["adapter"] = plan["adapter"]
    if workflow_id is not None:
        metadata["workflow_id"] = workflow_id
        # Legacy samples contribute to coverage and the aggregate, but an
        # extraction-only key is never evidence that two tasks are aligned.
        scored["cases"] = {
            key: value
            for key, value in scored["cases"].items()
            if not key.startswith("legacy:")
        }
    if plan.get("method_profile"):
        metadata["method_profile"] = plan["method_profile"]
    output = {
        "metrics": scored["metrics"],
        "cases": scored["cases"],
        "source": source,
        "annotation_revisions": revisions,
    }
    return dump(metadata), dump(output), len(scored["metrics"])


def _save_scored_run(request, db, body, original, prepared, scored):
    db.execute("BEGIN IMMEDIATE")
    scope, u = _check_current_actor(request, db, prepared, original)
    key = prepared.key
    prior = _run(db, key)
    if _repeated(prior, prepared.fingerprint):
        return _run_data(prior)
    if _plan(db, (*scope, body.plan_id)) is None:
        raise HTTPException(404, "找不到本合同版本的评测配置。")
    return _insert_scored_run(db, body, u, prepared, scored)


def _insert_scored_run(db, body, u, prepared, scored, *, include_cases=False):
    key = prepared.key
    metadata, output, metric_count = scored
    created_at = now()
    db.execute(
        """INSERT INTO voice_assessment_runs
           (tenant,project_id,contract_version,id,plan_id,created_at,fingerprint,metadata,output)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (*key, body.plan_id, created_at, prepared.fingerprint, metadata, output),
    )
    audit(
        db,
        u,
        "voice.assessment.run",
        body.id,
        {
            "project_id": key[1],
            "contract_version": key[2],
            "plan_id": body.plan_id,
            "adapter": prepared.plan["adapter"],
            "metrics": metric_count,
        },
    )
    return _run_data(_run(db, key), include_cases=include_cases)


async def _batch_slot():
    async with _batch_limit():
        yield


@router.post("/runs", dependencies=[Depends(_batch_slot, scope="function")])
async def save_run(
    project_id: str,
    version: int,
    body: EvaluationRunInput,
    request: Request,
    u=U,
    db=DB,
):
    prepared = await to_thread.run_sync(_prepare_run, project_id, version, body, u, db)
    if not isinstance(prepared, _PreparedRun):
        return prepared
    async with suspend_writer(request, db):
        scored = await to_thread.run_sync(_score_run, request, body, u, prepared)
    return await to_thread.run_sync(
        _save_scored_run, request, db, body, u, prepared, scored
    )
