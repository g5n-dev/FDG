"""Selection cuts only scoped evidence and pairs by explicit task identity."""

import sqlite3

import pytest
from pydantic import TypeAdapter, ValidationError

from fdg import voice_assessment_runs, voice_assessments
from fdg.core import dump
from fdg.voice_assessment_selection import (
    LatestSelector,
    SampleSelector,
    SourceSelector,
    select_inputs,
    validate_selection,
)
from tests.support import client_for, fresh_app
from tests.test_voice_assessments import sample
from tests.test_voice_contract import PROJECTS, body, path
from tests.test_voice_cycles import ok


SCOPE = ("jc", "booking", 1)
CUTOFF = "2026-06-01T12:00:00+00:00"
DATASET = {"name": "R1", "version": "2026-Q2", "case_namespace": "booking"}


@pytest.fixture
def db():
    con = sqlite3.connect(":memory:")
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=ON")
    con.execute(
        """CREATE TABLE voice_contracts (
             tenant TEXT, project_id TEXT, version INTEGER,
             PRIMARY KEY(tenant,project_id,version)
           )"""
    )
    con.executemany(
        "INSERT INTO voice_contracts VALUES(?,?,?)",
        [SCOPE, ("jc", "booking", 2), ("other", "booking", 1), ("jc", "other", 1)],
    )
    voice_assessments.init(con)
    voice_assessment_runs.init(con)
    yield con
    con.close()


def row(
    db,
    id,
    case,
    *,
    dataset=DATASET,
    version="v1",
    created="2026-06-01T11:00:00+00:00",
    scenario="service",
    locale="zh-CN",
    scope=SCOPE,
):
    payload = {"model": "voice-model", "version": version, "locale": locale}
    if case is not None:
        payload["collection"] = {"dataset": dataset, "case_id": case}
    db.execute(
        """INSERT INTO voice_assessment_samples
           (tenant,project_id,contract_version,id,scenario,payload,fingerprint,created_at)
           VALUES(?,?,?,?,?,?,?,?)""",
        (*scope, id, scenario, dump(payload), id, created),
    )


def selector(version="v1", **extra):
    return SampleSelector.model_validate(
        {
            "plan_id": "task-plan",
            "scenario": "service",
            "dataset": DATASET,
            "model": {"name": "voice-model", "version": version},
            **extra,
        }
    )


def latest(version="v1", **extra):
    return LatestSelector.model_validate(
        {
            "plan_id": "external-plan",
            "dataset": DATASET,
            "model": {"name": "voice-model", "version": version},
            **extra,
        }
    )


def saved(
    db,
    id,
    *,
    dataset=DATASET,
    scope=SCOPE,
    plan="external-plan",
    version="v1",
    created=CUTOFF,
    workflow=False,
):
    db.execute(
        """INSERT OR IGNORE INTO voice_assessment_plans
           (tenant,project_id,contract_version,id,created_at,fingerprint,configuration)
           VALUES(?,?,?,?,?,?,?)""",
        (*scope, plan, created, plan, "{}"),
    )
    metadata = {
        "dataset": dataset,
        "model": {"name": "voice-model", "version": version},
    }
    if workflow:
        metadata["workflow_id"] = "generated"
    db.execute(
        """INSERT INTO voice_assessment_runs
           (tenant,project_id,contract_version,id,plan_id,created_at,fingerprint,metadata,output)
           VALUES(?,?,?,?,?,?,?,?,?)""",
        (*scope, id, plan, created, id, dump(metadata), "{}"),
    )


def test_selection_index_upgrade_preserves_legacy_samples(db):
    db.execute("DROP INDEX voice_assessment_sample_selection")
    row(db, "legacy", None)
    before = db.execute("SELECT * FROM voice_assessment_samples").fetchall()

    voice_assessments.init(db)
    voice_assessments.init(db)

    indexes = {
        index["name"]
        for index in db.execute("PRAGMA index_list(voice_assessment_samples)")
    }
    assert {
        "voice_assessment_sample_list",
        "voice_assessment_sample_selection",
    } <= indexes
    assert db.execute("SELECT * FROM voice_assessment_samples").fetchall() == before
    legacy = selector(dataset={"name": "archive", "version": "1"}, include_legacy=True)
    result = select_inputs(db, SCOPE, legacy, legacy, "independent", 5, CUTOFF)
    assert result["left"]["input"]["samples"][0]["sample_id"] == "legacy"
    assert result["left"]["unkeyed"] == 1


def test_common_limit_is_applied_after_intersection_and_deduplication(db):
    # Each side's newest individual result is deliberately unique. A per-side
    # LIMIT before matching would lose the shared tasks.
    row(db, "old", "key", created="2026-06-01T10:10:00+00:00")
    row(db, "a", "key", created="2026-06-01T10:30:00+00:00")
    row(db, "b", "key", created="2026-06-01T10:30:00+00:00")
    row(db, "other-key-left", "older-shared", created="2026-06-01T09:00:00+00:00")
    row(db, "left-only", "left-only")
    row(db, "right", "key", version="v2", created="2026-06-01T10:40:00+00:00")
    row(
        db,
        "other-key-right",
        "older-shared",
        version="v2",
        created="2026-06-01T09:00:00+00:00",
    )
    row(db, "right-only", "right-only", version="v2")

    result = select_inputs(db, SCOPE, selector(), selector("v2"), "common", 1, CUTOFF)

    assert result["shared_available"] == 2
    assert result["left"] == {
        "available": 3,
        "selected": 1,
        "unkeyed": 0,
        "reason": None,
        "input": {
            "scenario": "service",
            "samples": [{"case_id": "key", "sample_id": "a"}],
        },
    }
    assert result["right"]["available"] == 3
    assert result["right"]["input"]["samples"] == [
        {"case_id": "key", "sample_id": "right"}
    ]


def test_selectors_respect_scope_exact_dataset_and_utc_window(db):
    row(db, "keep", "shared", created="2026-06-01T10:00:00+00:00")
    for wrong, kwargs in (
        ("old", {"created": "2026-06-01T09:59:59.999999+00:00"}),
        ("future", {"created": "2026-06-01T12:00:00.000001+00:00"}),
        ("other-contract", {"scope": ("jc", "booking", 2)}),
        ("other-tenant", {"scope": ("other", "booking", 1)}),
        ("other-project", {"scope": ("jc", "other", 1)}),
        ("other-locale", {"locale": "en-US"}),
        ("other-scenario", {"scenario": "coaching"}),
        ("other-dataset", {"dataset": DATASET | {"name": "R2"}}),
        ("other-version", {"dataset": DATASET | {"version": "future"}}),
        ("other-namespace", {"dataset": DATASET | {"case_namespace": "other"}}),
        ("unkeyed", {"case": None}),
    ):
        row(db, wrong, **({"case": "skipped"} | kwargs))
    row(db, "right", "shared", version="v2", dataset=DATASET | {"name": "R2"})

    result = select_inputs(
        db,
        SCOPE,
        selector(locale="zh-CN", window_hours=2),
        selector("v2", locale="zh-CN", dataset=DATASET | {"name": "R2"}),
        "common",
        5,
        "2026-06-01T20:00:00+08:00",
    )

    assert result["shared_available"] == 1
    assert result["left"]["available"] == 1
    assert result["left"]["input"]["samples"][0]["sample_id"] == "keep"
    assert result["right"]["input"]["samples"][0]["sample_id"] == "right"


def test_empty_overlap_and_legacy_independent_keys(db):
    dataset = {"name": "R1", "version": "past"}
    row(db, "l" * 120, None)
    row(db, "left", "case-L", dataset=dataset)
    row(db, "right", "case-R", dataset=dataset, version="v2")

    common = select_inputs(
        db,
        SCOPE,
        selector(dataset=dataset),
        selector("v2", dataset=dataset),
        "common",
        5,
        CUTOFF,
    )
    assert common["shared_available"] == 0
    assert all(common[side]["available"] == 1 for side in ("left", "right"))
    assert all(
        common[side]["selected"] == 0 and common[side]["reason"]
        for side in ("left", "right")
    )

    legacy = selector(dataset=dataset, include_legacy=True)
    independent = select_inputs(db, SCOPE, legacy, legacy, "independent", 5, CUTOFF)
    assert independent["shared_available"] is None
    keys = []
    for side in ("left", "right"):
        assert independent[side]["unkeyed"] == 1
        assert independent[side]["selected"] == 2
        key = next(
            item["case_id"]
            for item in independent[side]["input"]["samples"]
            if item["sample_id"] == "l" * 120
        )
        assert len(key) <= 120 and key.startswith("legacy:")
        keys.append(key)
    assert keys[0] != keys[1]


def test_latest_run_is_as_of_scoped_and_does_not_include_generated_runs(db):
    saved(db, "old", created="2026-06-01T10:00:00+00:00")
    saved(db, "z-tie", created="2026-06-01T11:00:00+00:00")
    saved(db, "a-tie", created="2026-06-01T11:00:00+00:00")
    saved(db, "later", created="2026-06-01T12:00:00.000001+00:00")
    saved(db, "generated", workflow=True)
    saved(db, "wrong-plan", plan="other-plan")
    saved(db, "other-contract", scope=("jc", "booking", 2))
    saved(db, "other-tenant", scope=("other", "booking", 1))
    saved(db, "other-project", scope=("jc", "other", 1))
    saved(db, "wrong-model", version="v2")
    saved(db, "no-namespace", dataset={"name": "R1", "version": "2026-Q2"})

    result = select_inputs(
        db, SCOPE, latest(), latest("missing"), "independent", 5, CUTOFF
    )
    assert result["left"] == {
        "available": 3,
        "selected": 1,
        "unkeyed": 0,
        "reason": None,
        "run_id": "a-tie",
    }
    assert result["right"]["selected"] == 0
    assert "run_id" not in result["right"]
    assert result["right"]["reason"]


def test_common_and_timestamp_validation(db):
    plain = {"name": "legacy", "version": "1"}
    with pytest.raises(ValueError, match="任务命名空间"):
        validate_selection(
            selector(),
            selector(dataset=DATASET | {"case_namespace": "other"}),
            "common",
        )
    with pytest.raises(ValueError, match="两侧场景相同"):
        validate_selection(selector(), selector(scenario="qa"), "common")
    with pytest.raises(ValueError, match="内部选数"):
        validate_selection(selector(), latest(), "common")
    with pytest.raises(ValueError, match="历史未编目"):
        validate_selection(
            selector(dataset=plain, include_legacy=True),
            selector(dataset=plain),
            "common",
        )
    with pytest.raises(ValueError, match="历史未编目"):
        validate_selection(selector(include_legacy=True), selector(), "independent")
    with pytest.raises(ValueError, match="时区"):
        select_inputs(
            db, SCOPE, selector(), selector(), "independent", 1, "2026-06-01T12:00:00"
        )
    with pytest.raises(ValueError, match="1 至 500"):
        select_inputs(db, SCOPE, selector(), selector(), "independent", 501, CUTOFF)
    with pytest.raises(ValidationError):
        TypeAdapter(SourceSelector).validate_python({"kind": "other"})


def test_sample_metadata_is_opt_in_and_case_id_is_reserved():
    app = fresh_app()
    try:
        with client_for(app) as client:
            url = path(ok(client.post(PROJECTS, json=body()))) + "/assessments/samples"
            legacy = sample()
            old = ok(client.post(url, json=legacy))
            assert "collection" not in old
            assert ok(client.post(url, json=legacy | {"collection": None})) == old

            collection = {"dataset": DATASET, "case_id": "task:01"}
            data = legacy | {"id": "keyed-sample", "collection": collection}
            assert ok(client.post(url, json=data))["collection"] == collection
            detail = ok(client.get(f"{url}/keyed-sample"))
            assert detail["sample"]["collection"] == collection
            assert (
                client.post(
                    url, json=data | {"collection": collection | {"case_id": "task:02"}}
                ).status_code
                == 409
            )
            bad = data | {
                "id": "reserved-sample",
                "collection": collection | {"case_id": "legacy:left:01"},
            }
            assert client.post(url, json=bad).status_code == 422
    finally:
        app.state.tmpdir.cleanup()
