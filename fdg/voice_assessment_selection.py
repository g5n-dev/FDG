"""Resolve saved assessment selectors at one UTC cutoff."""

from datetime import datetime, timedelta, timezone
from typing import Annotated, Literal

from pydantic import Field

from .core import digest
from .voice_assessments import SampleDataset, Scenario, Strict

SelectionPolicy = Literal["common", "independent"]
_ID = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,119}$")]


class SelectionModel(Strict):
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(min_length=1, max_length=100)


class SampleSelector(Strict):
    kind: Literal["samples"] = "samples"
    plan_id: _ID
    scenario: Scenario
    dataset: SampleDataset
    model: SelectionModel
    locale: str | None = Field(
        None, min_length=2, max_length=35, pattern=r"^[A-Za-z0-9]+(?:-[A-Za-z0-9]+)*$"
    )
    window_hours: int | None = Field(None, ge=1, le=24 * 365)
    include_legacy: bool = False


class LatestSelector(Strict):
    kind: Literal["latest_run"] = "latest_run"
    plan_id: _ID
    dataset: SampleDataset
    model: SelectionModel


SourceSelector = Annotated[SampleSelector | LatestSelector, Field(discriminator="kind")]


def validate_selection(
    left: SourceSelector, right: SourceSelector, policy: SelectionPolicy
) -> None:
    if policy not in ("common", "independent"):
        raise ValueError("未知的选数方式。")
    for selector in (left, right):
        if isinstance(selector, SampleSelector) and selector.include_legacy:
            if policy != "independent" or selector.dataset.case_namespace is not None:
                raise ValueError(
                    "历史未编目样本只能用于不设任务命名空间的各侧独立选数。"
                )
    if policy != "common":
        return
    if not isinstance(left, SampleSelector) or not isinstance(right, SampleSelector):
        raise ValueError("仅共同任务模式需要两侧都从内部选数。")
    if left.scenario != right.scenario:
        raise ValueError("仅共同任务模式需要两侧场景相同。")
    a, b = left.dataset, right.dataset
    if a.case_namespace is not None or b.case_namespace is not None:
        aligned = a.case_namespace is not None and a.case_namespace == b.case_namespace
    else:
        aligned = (a.name, a.version) == (b.name, b.version)
    if not aligned:
        raise ValueError("仅共同任务模式需要相同的数据集版本或相同的共同任务命名空间。")


def _timestamp(value: str | datetime) -> datetime:
    value = datetime.fromisoformat(value) if isinstance(value, str) else value
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("选数截止时间需要明确时区。")
    return value.astimezone(timezone.utc)


def _cohort(
    side: Literal["left", "right"], selector: SampleSelector, cutoff: datetime
) -> tuple[str, dict]:
    # Prefixes are fixed by the caller. Stored JSON supplies identifiers and
    # model fields only; no audio or full sample body crosses this query.
    sql = f"""
        {side}_eligible AS (
            SELECT id, created_at, json_extract(payload, '$.collection.case_id') AS case_id
            FROM voice_assessment_samples
            WHERE tenant=:tenant AND project_id=:project AND contract_version=:contract
              AND scenario=:{side}_scenario AND created_at<=:cutoff
              AND json_extract(payload,'$.model')=:{side}_model
              AND json_extract(payload,'$.version')=:{side}_model_version
              AND (:{side}_locale IS NULL OR json_extract(payload,'$.locale')=:{side}_locale)
              AND (:{side}_since IS NULL OR created_at>=:{side}_since)
              AND (
                (json_extract(payload,'$.collection.dataset.name')=:{side}_dataset
                 AND json_extract(payload,'$.collection.dataset.version')=:{side}_dataset_version
                 AND json_extract(payload,'$.collection.dataset.case_namespace') IS :{side}_namespace
                 AND json_extract(payload,'$.collection.case_id') IS NOT NULL)
                OR (:{side}_legacy AND json_extract(payload,'$.collection') IS NULL)
              )
        ),
        {side}_dedup AS (
            SELECT id, created_at, case_id, row_number() OVER (
                PARTITION BY case_id IS NULL, coalesce(case_id,id)
                ORDER BY created_at DESC,id
            ) AS rank
            FROM {side}_eligible
        ),
        {side}_pool AS (SELECT id,created_at,case_id FROM {side}_dedup WHERE rank=1)
    """
    since = (
        cutoff - timedelta(hours=selector.window_hours)
        if selector.window_hours
        else None
    )
    data = {
        "scenario": selector.scenario,
        "model": selector.model.name,
        "model_version": selector.model.version,
        "locale": selector.locale,
        "since": since.isoformat() if since else None,
        "dataset": selector.dataset.name,
        "dataset_version": selector.dataset.version,
        "namespace": selector.dataset.case_namespace,
        "legacy": selector.include_legacy,
    }
    return sql, {f"{side}_{key}": value for key, value in data.items()}


def _result(
    selector: SampleSelector, available: int, samples: list[dict], reason: str
) -> dict:
    result = {
        "available": available,
        "selected": len(samples),
        "unkeyed": sum(sample["case_id"].startswith("legacy:") for sample in samples),
        "reason": None if samples else reason,
    }
    if samples:
        result["input"] = {"scenario": selector.scenario, "samples": samples}
    return result


def _sample_selection(
    db,
    side: Literal["left", "right"],
    selector: SampleSelector,
    cutoff: datetime,
    bindings: dict,
) -> dict:
    cte, params = _cohort(side, selector, cutoff)
    rows = db.execute(
        f"""
        WITH {cte}
        SELECT id, case_id, count(*) OVER () AS available
        FROM {side}_pool
        ORDER BY created_at DESC,id
        LIMIT :limit
        """,
        bindings | params,
    ).fetchall()
    samples = [
        {
            "case_id": row["case_id"] or f"legacy:{side}:{digest(row['id'])}",
            "sample_id": row["id"],
        }
        for row in rows
    ]
    return _result(
        selector,
        rows[0]["available"] if rows else 0,
        samples,
        "截止时间内没有符合条件的内部样本。",
    )


def _common_selection(
    db, left: SampleSelector, right: SampleSelector, cutoff: datetime, bindings: dict
) -> dict:
    left_cte, left_params = _cohort("left", left, cutoff)
    right_cte, right_params = _cohort("right", right, cutoff)
    rows = db.execute(
        f"""
        WITH {left_cte}, {right_cte},
        shared AS (
            SELECT a.case_id, a.id AS left_id, b.id AS right_id,
                   min(a.created_at,b.created_at) AS recency,
                   count(*) OVER () AS shared_available
            FROM left_pool a JOIN right_pool b ON a.case_id=b.case_id
            ORDER BY recency DESC,a.case_id
            LIMIT :limit
        )
        SELECT (
            SELECT count(*) FROM left_pool
        ) AS left_available, (
            SELECT count(*) FROM right_pool
        ) AS right_available, shared.*
        FROM (SELECT 1) LEFT JOIN shared ON TRUE
        ORDER BY recency DESC,case_id
        """,
        bindings | left_params | right_params,
    ).fetchall()
    first = rows[0]
    result = {"shared_available": first["shared_available"] or 0}
    for side, selector in (("left", left), ("right", right)):
        samples = [
            {"case_id": row["case_id"], "sample_id": row[f"{side}_id"]}
            for row in rows
            if row["case_id"] is not None
        ]
        result[side] = _result(
            selector,
            first[f"{side}_available"],
            samples,
            "截止时间内没有符合条件的共同任务。",
        )
    return result


def _latest_run(db, selector: LatestSelector, bindings: dict) -> dict:
    row = db.execute(
        """
        SELECT id, count(*) OVER () AS available
        FROM voice_assessment_runs
        WHERE tenant=:tenant AND project_id=:project AND contract_version=:contract
          AND created_at<=:cutoff AND plan_id=:plan_id
          AND json_extract(metadata,'$.model.name')=:model
          AND json_extract(metadata,'$.model.version')=:model_version
          AND json_extract(metadata,'$.dataset.name')=:dataset
          AND json_extract(metadata,'$.dataset.version')=:dataset_version
          AND json_extract(metadata,'$.dataset.case_namespace') IS :namespace
          AND json_extract(metadata,'$.workflow_id') IS NULL
        ORDER BY created_at DESC,id
        LIMIT 1
        """,
        bindings
        | {
            "plan_id": selector.plan_id,
            "model": selector.model.name,
            "model_version": selector.model.version,
            "dataset": selector.dataset.name,
            "dataset_version": selector.dataset.version,
            "namespace": selector.dataset.case_namespace,
        },
    ).fetchone()
    if row:
        return {
            "available": row["available"],
            "selected": 1,
            "unkeyed": 0,
            "reason": None,
            "run_id": row["id"],
        }
    return {
        "available": 0,
        "selected": 0,
        "unkeyed": 0,
        "reason": "截止时间内没有符合条件的已保存批次。",
    }


def select_inputs(
    db,
    scope,
    left: SourceSelector,
    right: SourceSelector,
    policy: SelectionPolicy,
    limit: int,
    as_of: str | datetime,
) -> dict:
    """Select exact matches with a stable order and a bounded projection."""
    validate_selection(left, right, policy)
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("每侧选数上限须为 1 至 500。")
    cutoff = _timestamp(as_of)
    tenant, project, contract = scope
    bindings = {
        "tenant": tenant,
        "project": project,
        "contract": contract,
        "cutoff": cutoff.isoformat(timespec="microseconds"),
        "limit": limit,
    }
    if (
        policy == "common"
        and isinstance(left, SampleSelector)
        and isinstance(right, SampleSelector)
    ):
        return _common_selection(db, left, right, cutoff, bindings)
    result: dict = {"shared_available": None}
    sources: tuple[tuple[Literal["left", "right"], SourceSelector], ...] = (
        ("left", left),
        ("right", right),
    )
    for side, selector in sources:
        if isinstance(selector, SampleSelector):
            result[side] = _sample_selection(db, side, selector, cutoff, bindings)
        else:
            result[side] = _latest_run(db, selector, bindings)
    return result
