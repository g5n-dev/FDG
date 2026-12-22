"""Contract isolation, frozen inputs and real in-house and external comparisons."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from threading import Event

import pytest

from fdg import assessment_ops, assessment_runs
from fdg.core import digest
from tests.support import client_for, fresh_app
from tests.test_voice_assessments import annotate, sample, tau_run
from tests.test_voice_contract import PROJECTS, body, goal, path
from tests.test_voice_cycles import ok


@pytest.fixture
def workbench():
    app = fresh_app()
    try:
        with client_for(app) as client:
            contract = path(ok(client.post(PROJECTS, json=body())))
            yield app, client, contract + "/assessments"
    finally:
        app.state.tmpdir.cleanup()


MOS = "tts.human_likeness@1"
SUCCESS = "external.task_success@1"


def configuration(*ids, adapter="inhouse@1", **fields):
    return {
        "id": "test-plan",
        "name": "基线验收",
        "adapter": adapter,
        "metric_ids": list(ids),
        **fields,
    }


def request(
    run_id, *, plan="test-plan", version="2026.04", dataset="sample-set", **fields
):
    return {
        "id": run_id,
        "name": run_id,
        "plan_id": plan,
        "dataset": {
            "name": dataset,
            "version": "pinned-1",
            "case_namespace": "booking-v1",
        },
        "model": {"name": "synthesis-a", "version": version},
        **fields,
    }


def add_mos(client, root, key, version, score):
    doc = sample(id=key, version=version)
    ok(client.post(root + "/samples", json=doc))
    ok(
        client.post(
            root + "/samples/" + key + "/annotations",
            json=annotate(ratings={"human_likeness": score}),
        )
    )


def native_samples(*cases):
    return {
        "scenario": "tts",
        "samples": [{"case_id": key, "sample_id": value} for key, value in cases],
    }


def test_frozen_batched_annotation_scores_and_cross_dataset_pairing(workbench):
    app, client, root = workbench
    url = root + "/evaluations"
    catalog = ok(client.get(url + "/catalog"))["adapters"]
    assert {row["id"] for row in catalog} >= {"inhouse@1", "tau-voice@1", "external@1"}
    plan_doc = configuration(
        MOS, "tts.cer@1", thresholds={MOS: {"op": "gte", "value": 4}}
    )
    plan = ok(client.post(url + "/plans", json=plan_doc))
    assert {row["layer"] for row in plan["definitions"]} == {"component"}
    for sample_id, version, score in (
        ("a1", "2026.04", 5),
        ("a2", "2026.04", 1),
        ("b1", "2026.05", 1),
        ("b2", "2026.05", 5),
    ):
        add_mos(client, root, sample_id, version, score)
    before = ok(client.get(root + "/report", params={"scenario": "tts"}))
    legacy_catalog = ok(client.get(root + "/catalog"))
    a = request(
        "baseline", input=native_samples(("shared", "a1"), ("baseline-only", "a2"))
    )
    b = request(
        "candidate",
        version="2026.05",
        dataset="alternate-dataset",
        input=native_samples(("shared", "b1"), ("candidate-only", "b2")),
    )
    saved = ok(client.post(url + "/runs", json=a))
    assert saved["metrics"][MOS]["value"] == 3
    assert saved["metrics"][MOS]["gate"] == "failed"
    assert (saved["metrics"][MOS]["denominator"], saved["metrics"][MOS]["known"]) == (
        2,
        2,
    )
    assert saved["source"]["kind"] == "samples"
    assert "annotation_revisions" not in saved and "cases" not in saved
    assert saved == ok(client.get(url + "/runs/baseline"))
    ok(client.post(url + "/runs", json=b))
    result = ok(
        client.get(url + "/compare", params={"left": "baseline", "right": "candidate"})
    )
    row = next(row for row in result["rows"] if row["id"] == MOS)
    assert row["status"] == "paired"
    assert (row["delta"], row["paired_delta"], row["matched"]) == (0, -4, 1)
    assert (row["paired_left"], row["paired_right"]) == (5, 1)
    assert "shared" not in str(result) and "annotation_revisions" not in str(result)
    assert ok(client.get(root + "/report", params={"scenario": "tts"})) == before
    assert ok(client.get(root + "/catalog")) == legacy_catalog

    no_namespace = b | {
        "id": "unpaired",
        "dataset": {"name": "alternate", "version": "v1"},
    }
    ok(client.post(url + "/runs", json=no_namespace))
    result = ok(client.get(url + "/compare?left=baseline&right=unpaired"))
    assert all(
        item["matched"] == 0 and item["status"] == "same_metric"
        for item in result["rows"]
    )
    page = ok(client.get(url + "/runs?limit=1"))
    assert len(page["items"]) == 1 and page["next_offset"] == 1
    assert "metrics" not in page["items"][0]

    ok(
        client.post(
            root + "/samples/a1/annotations",
            json=annotate(
                previous=1,
                ratings={"human_likeness": 1},
            ),
        )
    )
    assert ok(client.post(url + "/runs", json=a)) == saved
    rescored = ok(client.post(url + "/runs", json=a | {"id": "rescore"}))
    assert rescored["metrics"][MOS]["value"] == 1
    assert rescored["source"]["fingerprint"] != saved["source"]["fingerprint"]
    assert client.post(url + "/runs", json=a | {"name": "overwrite"}).status_code == 409
    assert ok(client.post(url + "/plans", json=plan_doc)) == plan
    assert (
        client.post(url + "/plans", json=plan_doc | {"name": "overwrite"}).status_code
        == 409
    )
    with app.state.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM voice_assessment_runs").fetchone()[0] == 4
        )
        assert not db.execute("PRAGMA foreign_key_check").fetchall()


def test_existing_tau_and_third_party_share_history_with_distinct_methods(workbench):
    app, client, root = workbench
    url = root + "/evaluations"
    benchmark = tau_run()
    original = ok(client.post(root + "/benchmarks/tau-voice", json=benchmark))
    tau = "tau-voice.task_success@1"
    external = configuration(
        SUCCESS, adapter="external@1", method_profile="partner.rule-v1"
    )
    plan = configuration(tau, adapter="tau-voice@1", id="tau-plan")
    assert (
        client.post(
            url + "/plans", json=external | {"method_profile": None}
        ).status_code
        == 422
    )
    ok(client.post(url + "/plans", json=external))
    ok(client.post(url + "/plans", json=plan))

    imported = request(
        "external",
        input={
            "metrics": {
                SUCCESS: {"numerator": 7, "denominator": 8, "known": 8, "total": 10}
            },
        },
    )
    duplicate = imported | {
        "id": "bad",
        "input": imported["input"] | {"secret": "raw-agent-prompt"},
    }
    invalid = client.post(url + "/runs", json=duplicate)
    assert invalid.status_code == 422 and "raw-agent-prompt" not in invalid.text
    domain = ok(client.post(url + "/runs", json=imported))
    assert domain["metrics"][SUCCESS]["value"] == 87.5
    assert domain["metrics"][SUCCESS]["coverage"] == 80
    assert domain["method_profile"] == "partner.rule-v1"
    derived = ok(
        client.post(
            url + "/runs",
            json=request(
                "benchmark-projection",
                plan="tau-plan",
                input={"benchmark_id": benchmark["id"]},
            ),
        )
    )
    assert derived["metrics"][tau]["value"] == 100
    assert ok(client.get(root + "/benchmarks/tau-voice/" + benchmark["id"])) == original
    compared = ok(client.get(url + "/compare?left=external&right=benchmark-projection"))
    assert {row["status"] for row in compared["rows"]} == {"missing"}
    assert {row["delta"] for row in compared["rows"]} == {None}

    ok(
        client.post(
            url + "/plans",
            json=external | {"id": "changed-method", "method_profile": "other.v1"},
        )
    )
    ok(
        client.post(
            url + "/runs", json=imported | {"id": "other", "plan_id": "changed-method"}
        )
    )
    row = ok(client.get(url + "/compare?left=external&right=other"))["rows"][0]
    assert (row["status"], row["delta"], row["paired_delta"]) == (
        "incompatible",
        None,
        None,
    )
    with app.state.connect() as db:
        rows = list(db.execute("SELECT metadata,output FROM voice_assessment_runs"))
    assert all("simulation_index" not in row["output"] for row in rows)
    assert all("raw-agent-prompt" not in row["output"] for row in rows)


def test_reject_malformed_references_and_drift_while_preserving_saved_results(
    workbench, monkeypatch
):
    _, client, root = workbench
    url = root + "/evaluations"
    valid = configuration(MOS)
    for bad in (
        configuration(MOS, MOS),
        configuration(MOS, "service.task_success@1"),
        configuration("missing@1"),
        configuration(MOS, thresholds={"tts.cer@1": {"op": "lte", "value": 10}}),
        configuration(MOS, thresholds={MOS: {"op": "arbitrary", "value": 1}}),
    ):
        assert client.post(url + "/plans", json=bad).status_code == 422
    saved_plan = ok(client.post(url + "/plans", json=valid))
    assert client.get(url + "/compare?left=x&right=x").status_code == 422
    add_mos(client, root, "local", "2026.04", 4)
    run = request("baseline", input=native_samples(("test-case", "local")))
    for bad, expected in (
        (
            run | {"input": native_samples(("copy", "local"), ("duplicate", "local"))},
            422,
        ),
        (run | {"input": native_samples(("x", "unknown"))}, 404),
        (
            run
            | {
                "input": {
                    "scenario": "tts",
                    "samples": [{"case_id": "raw note", "sample_id": "local"}],
                }
            },
            422,
        ),
        (run | {"model": {"name": "unrelated", "version": "2026.04"}}, 422),
        (run | {"plan_id": "unknown"}, 404),
    ):
        assert client.post(url + "/runs", json=bad).status_code == expected
    stored = ok(client.post(url + "/runs", json=run))
    op = assessment_ops.OPERATORS[MOS]
    monkeypatch.setitem(assessment_ops.OPERATORS, MOS, replace(op, factor=2))
    assert client.post(url + "/runs", json=run | {"id": "new"}).status_code == 409
    assert ok(client.get(url + "/runs/baseline")) == stored
    assert ok(client.get(url + "/plans/test-plan")) == saved_plan
    assert ok(client.get(url + "/runs"))["items"][0]["id"] == "baseline"


def test_permissions_and_parallel_retry_are_contract_scoped(workbench):
    app, client, root = workbench
    url = root + "/evaluations"
    plan_doc = configuration(
        SUCCESS, adapter="external@1", method_profile="access-demo.v1"
    )
    ok(client.post(url + "/plans", json=plan_doc))
    run_doc = request(
        "visible-only-here",
        input={
            "metrics": {
                SUCCESS: {"numerator": 1, "denominator": 1, "known": 1, "total": 1}
            },
        },
    )
    assert (
        client.post(
            url + "/runs", json=run_doc, headers={"X-CSRF-Token": "bad"}
        ).status_code
        == 403
    )

    def submit(session):
        return ok(session.post(url + "/runs", json=run_doc))

    with client_for(app) as retry, ThreadPoolExecutor(2) as pool:
        first, second = pool.map(submit, (client, retry))
    assert first == second
    assert len(ok(client.get(url + "/runs"))["items"]) == 1
    for identity, tenant, expected in (("expert1", "jc", 403), ("fde", "hl", 404)):
        with client_for(app, identity, tenant) as other:
            assert other.get(url + "/catalog").status_code == expected
            assert other.get(url + "/runs/visible-only-here").status_code == expected
            assert other.post(url + "/runs", json=run_doc).status_code == expected
            if tenant == "hl":
                only = path(
                    ok(
                        other.post(
                            PROJECTS,
                            json=body(
                                north_star=goal("response_p95_ms", 1500),
                            ),
                        )
                    )
                )
                assert (
                    other.get(only + "/assessments/evaluations/catalog").status_code
                    == 403
                )
    url2 = (
        path(
            ok(
                client.post(
                    root.split("/assessments")[0].rsplit("/", 1)[0],
                    json=body(
                        previous=1,
                        operation="comparison-v2",
                    ),
                )
            )
        )
        + "/assessments/evaluations"
    )
    assert ok(client.get(url2 + "/runs"))["items"] == []
    assert client.get(url2 + "/plans/test-plan").status_code == 404
    assert client.get(url2 + "/runs/visible-only-here").status_code == 404


def test_compatible_native_and_external_receipt_scores_share_paired_tasks(workbench):
    _, client, root = workbench
    url = root + "/evaluations"
    metric = "service.task_success@1"
    ok(client.post(url + "/plans", json=configuration(metric)))
    ok(
        client.post(
            url + "/plans",
            json=configuration(
                metric,
                adapter="task-receipt@1",
                id="external-receipts",
            ),
        )
    )
    internal = {
        "expected_final_state": "DONE",
        "observed_final_state": "DONE",
        "outcome_reference": "private-internal-123",
    }
    ok(
        client.post(
            root + "/samples",
            json=sample(
                id="internal-task-1",
                scenario="service",
                evidence=internal,
            ),
        )
    )
    ok(
        client.post(
            url + "/runs",
            json=request(
                "inside",
                input={
                    "scenario": "service",
                    "samples": [
                        {"case_id": "shared-case", "sample_id": "internal-task-1"}
                    ],
                },
            ),
        )
    )
    input_data = {
        "scenario": "service",
        "cases": [
            {"case_id": "shared-case", **internal, "observed_final_state": "PENDING"},
            {"case_id": "unpaired-case", **internal},
            {"case_id": "no-evidence", "expected_final_state": "DONE"},
        ],
    }
    external_response = client.post(
        url + "/runs",
        json=request(
            "outside",
            plan="external-receipts",
            version="external-2026",
            dataset="external-cases",
            input=input_data,
        ),
    )
    external = ok(external_response)
    assert "private-internal-123" not in external_response.text
    assert external["metrics"][metric]["value"] == 50
    assert (
        external["metrics"][metric]["known"],
        external["metrics"][metric]["total"],
    ) == (2, 3)
    pair = {"left": "inside", "right": "outside"}
    row = ok(client.get(url + "/compare", params=pair))["rows"][0]
    assert (row["delta"], row["matched"], row["paired_delta"]) == (-50, 1, -100)
    assert "shared-case" not in str(row)
    params = pair | {"metric": metric, "limit": 1}
    detail = ok(client.get(url + "/compare/cases", params=params))
    assert detail == {
        "items": [
            {
                "case_id": "shared-case",
                "left_value": 100,
                "right_value": 0,
                "left_denominator": 1,
                "right_denominator": 1,
                "delta": -100,
            }
        ],
        "total": 1,
        "next_offset": None,
    }
    assert (
        ok(client.get(url + "/compare/cases", params=params | {"offset": 1}))["items"]
        == []
    )
    assert (
        ok(client.get(url + "/compare/cases", params=params | {"metric": "missing@1"}))[
            "items"
        ]
        == []
    )


def pause_score(monkeypatch):
    entered, resume = Event(), Event()
    calculate = assessment_runs.calculate

    def paused(*args):
        entered.set()
        assert resume.wait(15), "test did not release the scoring worker"
        return calculate(*args)

    monkeypatch.setattr(assessment_runs, "calculate", paused)
    return entered, resume


def test_scoring_releases_writer_and_freezes_reviews(workbench, monkeypatch):
    _, evaluator, root = workbench
    url = root + "/evaluations"
    ok(evaluator.post(url + "/plans", json=configuration(MOS)))
    add_mos(evaluator, root, "annotated", "2026.04", 4)
    data = request("calculation", input=native_samples(("stable", "annotated")))
    entered, resume = pause_score(monkeypatch)
    # Both requests share the TestClient portal and its app writer limiter.
    with ThreadPoolExecutor(2) as workers:
        run = workers.submit(evaluator.post, url + "/runs", json=data)
        try:
            assert entered.wait(5)
            pending_edit = workers.submit(
                evaluator.post,
                root + "/samples/annotated/annotations",
                json=annotate(previous=1, ratings={"human_likeness": 2}),
            )
            assert ok(pending_edit.result(timeout=5))["annotation"]["revision"] == 2
        finally:
            resume.set()
        saved = ok(run.result(timeout=5))
    assert saved["metrics"][MOS]["value"] == 4
    assert (
        ok(evaluator.get(root + "/report?scenario=tts"))["metrics"][MOS]["value"] == 2
    )


def test_scoring_rechecks_session_before_saving(workbench, monkeypatch):
    app, evaluator, root = workbench
    url = root + "/evaluations"
    ok(evaluator.post(url + "/plans", json=configuration(MOS)))
    add_mos(evaluator, root, "annotated", "2026.04", 4)
    data = request("revoked", input=native_samples(("stable", "annotated")))
    entered, resume = pause_score(monkeypatch)
    with ThreadPoolExecutor(1) as workers:
        run = workers.submit(evaluator.post, url + "/runs", json=data)
        try:
            assert entered.wait(5)
            session_key = digest(evaluator.cookies.get("fdg"))
            with app.state.connect(write=True) as db:
                db.execute("DELETE FROM sessions WHERE hash=?", (session_key,))
        finally:
            resume.set()
        assert run.result(timeout=5).status_code == 401
    with client_for(app) as observer:
        assert ok(observer.get(url + "/runs"))["items"] == []
