"""Automatic selection, fixed scoring cutoffs and atomic assessment reports."""

from copy import deepcopy

import pytest

from fdg import voice_assessment_flow_jobs as jobs
from fdg.core import digest, dump
from tests.support import client_for, fresh_app
from tests.test_voice_assessments import annotate, sample
from tests.test_voice_contract import PROJECTS, body, goal, path
from tests.test_voice_cycles import ok

SUCCESS = "service.task_success@1"
RECOVERY = "service.interruption_recovery@1"
LEFT = {"name": "内部基线", "version": "1", "case_namespace": "booking-v1"}
RIGHT = {"name": "内部候选", "version": "2", "case_namespace": "booking-v1"}


@pytest.fixture
def workflow_app():
    app = fresh_app()
    try:
        with client_for(app) as client:
            contract = path(ok(client.post(PROJECTS, json=body())))
            yield app, client, contract + "/assessments"
    finally:
        app.state.tmpdir.cleanup()


def plan(client, url, *, adapter="inhouse@1", plan_id="p-inhouse", metrics=(SUCCESS,)):
    return ok(
        client.post(
            url + "/evaluations/plans",
            json={
                "id": plan_id,
                "name": plan_id,
                "adapter": adapter,
                "metric_ids": list(metrics),
                "thresholds": {SUCCESS: {"op": "gte", "value": 80}}
                if SUCCESS in metrics
                else {},
            },
        )
    )


def source(dataset, version, plan_id="p-inhouse"):
    return {
        "kind": "samples",
        "plan_id": plan_id,
        "scenario": "service",
        "dataset": dataset,
        "model": {"name": "demo-agent", "version": version},
        "locale": "zh-CN",
    }


def workflow(*, id="eval-wf", left=None, right=None, policy="common", **extra):
    return {
        "id": id,
        "name": "预约回归",
        "policy": policy,
        "limit": 50,
        "left": left or source(LEFT, "v1"),
        "right": right or source(RIGHT, "v2"),
        **extra,
    }


def add(client, url, sample_id, dataset, version, case, *, success=True, **overrides):
    return ok(
        client.post(
            url + "/samples",
            json=sample(
                id=sample_id,
                scenario="service",
                model="demo-agent",
                version=version,
                collection={"dataset": dataset, "case_id": case},
                evidence={
                    "expected_final_state": "BOOKED",
                    "observed_final_state": "BOOKED" if success else "PENDING",
                    "outcome_reference": "private-" + sample_id,
                },
                **overrides,
            ),
        )
    )


def run_to_end(app, client, endpoint):
    for _ in range(7):
        result = ok(client.get(endpoint))
        if result["status"] in {"waiting", "completed", "failed"}:
            return result
        jobs.run_once(app.state.connect)
    pytest.fail("automatic evaluation did not reach a terminal state")


def test_joint_extraction_pins_models_task_set_and_review_revisions(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url, metrics=(SUCCESS, RECOVERY))
    add(client, url, "a-shared", LEFT, "v1", "shared")
    add(client, url, "a-only", LEFT, "v1", "left-only", success=False)
    add(client, url, "b-shared", RIGHT, "v2", "shared", success=False)
    add(client, url, "b-only", RIGHT, "v2", "right-only")
    add(client, url, "wrong-language", RIGHT, "v2", "left-only", locale="en")
    add(client, url, "wrong-model", RIGHT, "v9", "left-only")
    annot = url + "/samples/a-shared/annotations"
    ok(client.post(annot, json=annotate(ratings={"interruption_recovery": 4})))
    before = ok(client.get(url + "/report?scenario=service"))
    configuration = workflow()
    saved = ok(client.post(ep, json=configuration))
    assert ok(client.post(ep, json=configuration)) == saved
    assert client.post(ep, json=configuration | {"name": "changed"}).status_code == 409
    purpose = ep + "/eval-wf"
    preview = ok(client.get(purpose + "/preview"))
    for side in ("left", "right"):
        assert preview["selection"][side]["available"] == 2
        assert preview["selection"][side]["selected"] == 1
    assert preview["selection"]["shared_available"] == 1
    assert "a-shared" not in str(preview)
    queued = ok(client.post(purpose + "/runs", json={"id": "r1"}))
    assert queued["status"] == "queued"
    assert ok(client.post(purpose + "/runs", json={"id": "r1"})) == queued

    # New evidence and new reviews arrive while a run waits in the queue.
    add(client, url, "late-a", LEFT, "v1", "later")
    add(client, url, "late-b", RIGHT, "v2", "later")
    ok(
        client.post(
            annot, json=annotate(previous=1, ratings={"interruption_recovery": 1})
        )
    )
    live = ok(client.get(url + "/report?scenario=service"))
    assert live != before
    detail = run_to_end(app, client, purpose + "/runs/r1")
    assert detail["status"] == "completed", detail
    assert detail["selection"]["shared_available"] == 1
    assert [stage["id"] for stage in detail["steps"]] == [
        "select",
        "evaluate",
        "compare",
        "report",
    ]
    assert all(stage["status"] == "completed" for stage in detail["steps"])
    result = detail["comparison"]
    metrics = {row["id"]: row for row in result["rows"]}
    assert metrics[RECOVERY]["left"]["value"] == 4
    assert metrics[RECOVERY]["right"]["value"] is None
    paired = metrics[SUCCESS]
    assert (paired["matched"], paired["left"]["value"], paired["right"]["value"]) == (
        1,
        100,
        0,
    )
    assert paired["paired_delta"] == -100 and paired["right"]["gate"] == "failed"
    assert "private-" not in str(detail)
    assert ok(client.get(url + "/report?scenario=service")) == live
    assert ok(client.post(purpose + "/runs", json={"id": "r1"})) == detail
    assert len(ok(client.get(url + "/evaluations/runs"))["items"]) == 2
    pair = ok(
        client.get(
            url + "/evaluations/compare/cases",
            params={
                "left": detail["left_run_id"],
                "right": detail["right_run_id"],
                "metric": SUCCESS,
            },
        )
    )
    assert [item["case_id"] for item in pair["items"]] == ["shared"]


def test_internal_selection_can_compare_latest_external_batch(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url)
    plan(client, url, adapter="task-receipt@1", plan_id="p-receipt")
    add(client, url, "local-one", LEFT, "v1", "same-task", success=False)
    remote = {"name": "外部数据", "version": "3", "case_namespace": "booking-v1"}
    model_doc = {"name": "partner-agent", "version": "2"}
    for key, state, model in (
        ("archived-earlier", "PENDING", model_doc),
        ("archived-latest", "BOOKED", model_doc),
        ("wrong-model", "PENDING", {"name": "partner-agent", "version": "8"}),
    ):
        ok(
            client.post(
                url + "/evaluations/runs",
                json={
                    "id": key,
                    "name": key,
                    "plan_id": "p-receipt",
                    "dataset": remote,
                    "model": model,
                    "input": {
                        "scenario": "service",
                        "cases": [
                            {
                                "case_id": "same-task",
                                "expected_final_state": "BOOKED",
                                "observed_final_state": state,
                                "outcome_reference": "receipt-external-1",
                            }
                        ],
                    },
                },
            )
        )
    right = {
        "kind": "latest_run",
        "plan_id": "p-receipt",
        "dataset": remote,
        "model": model_doc,
    }
    assert client.post(ep, json=workflow(right=right)).status_code == 422
    ok(client.post(ep, json=workflow(right=right, policy="independent")))
    purpose = ep + "/eval-wf/runs"
    ok(client.post(purpose, json={"id": "r1"}))
    detail = run_to_end(app, client, purpose + "/r1")
    assert detail["status"] == "completed", detail
    assert detail["right_run_id"] == "archived-latest"
    assert detail["comparison"]["rows"][0]["paired_delta"] == 100
    assert detail["selection"]["right"]["selected"] == 1
    assert len(ok(client.get(url + "/evaluations/runs"))["items"]) == 4


def test_unaligned_or_empty_selections_cannot_be_reported_as_success(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url)
    empty = workflow()
    mismatched = deepcopy(empty)
    mismatched["right"]["dataset"]["case_namespace"] = "separate-task-family"
    assert client.post(ep, json=mismatched).status_code == 422
    ok(client.post(ep, json=empty))
    endpoint = ep + "/eval-wf/runs"
    add(client, url, "left-missing", LEFT, "v1", "one")
    add(client, url, "right-missing", RIGHT, "v2", "two")
    ok(client.post(endpoint, json={"id": "no-overlap"}))
    skipped = run_to_end(app, client, endpoint + "/no-overlap")
    assert skipped["status"] == "waiting"
    assert skipped["selection"]["shared_available"] == 0
    assert skipped["steps"][0]["status"] == "waiting"
    assert "left_run_id" not in skipped and "comparison" not in skipped
    assert ok(client.get(url + "/evaluations/runs"))["items"] == []

    add(client, url, "second-left", LEFT, "v1", "two")
    ok(client.post(endpoint, json={"id": "new-data"}))
    assert run_to_end(app, client, endpoint + "/new-data")["status"] == "completed"
    assert ok(client.get(endpoint + "/no-overlap")) == skipped


def test_failed_second_projection_rolls_back_first_run(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url)
    add(client, url, "a-shared", LEFT, "v1", "shared")
    add(client, url, "b-shared", RIGHT, "v2", "shared", success=False)
    ok(client.post(ep, json=workflow()))
    _, project, _, version, *_ = url.removeprefix("/api/voice/").split("/")
    candidate = (
        "wf-"
        + digest(dump(["jc", project, int(version), "eval-wf", "r1", "right"]))[:32]
    )
    ok(
        client.post(
            url + "/evaluations/runs",
            json={
                "id": candidate,
                "name": "预设冲突",
                "plan_id": "p-inhouse",
                "dataset": RIGHT,
                "model": {"name": "demo-agent", "version": "v2"},
                "input": {
                    "scenario": "service",
                    "samples": [{"case_id": "shared", "sample_id": "b-shared"}],
                },
            },
        )
    )
    purpose = ep + "/eval-wf/runs"
    ok(client.post(purpose, json={"id": "r1"}))
    failed = run_to_end(app, client, purpose + "/r1")
    assert failed["status"] == "failed", failed
    assert [
        row["id"] for row in ok(client.get(url + "/evaluations/runs"))["items"]
    ] == [candidate]


def test_workflow_scope_and_required_plan_are_checked(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url)
    ok(client.post(ep, json=workflow()))
    selected = ep + "/eval-wf"
    ok(client.post(selected + "/runs", json={"id": "r1"}))
    assert (
        client.post(
            selected + "/runs", json={"id": "r2"}, headers={"X-CSRF-Token": "bad"}
        ).status_code
        == 403
    )
    for identity, tenant, status in (("expert1", "jc", 403), ("fde", "hl", 404)):
        with client_for(app, identity, tenant) as other:
            assert other.get(ep).status_code == status
            assert other.get(selected + "/preview").status_code == status
            assert other.get(selected + "/runs/r1").status_code == status
            assert (
                other.post(selected + "/runs", json={"id": "r2"}).status_code == status
            )
            if tenant == "hl":
                project = ok(
                    other.post(
                        PROJECTS,
                        json=body(
                            north_star=goal("response_p95_ms", 1500),
                        ),
                    )
                )
                assert (
                    other.get(
                        path(project) + "/assessments/evaluations/workflows"
                    ).status_code
                    == 403
                )
    second = client.post(
        url.split("/assessments")[0].rsplit("/", 1)[0],
        json=body(
            previous=1,
            operation="workflow-v2",
        ),
    )
    alternate = path(ok(second)) + "/assessments/evaluations/workflows"
    assert ok(client.get(alternate))["items"] == []
    assert client.get(alternate + "/eval-wf/runs/r1").status_code == 404


def test_unindexed_samples_cannot_pair_with_archived_external_keys(workflow_app):
    app, client, url = workflow_app
    ep = url + "/evaluations/workflows"
    plan(client, url)
    plan(client, url, adapter="task-receipt@1", plan_id="p-receipt")
    unindexed_dataset = {"name": "历史改约", "version": "1"}
    authored = ok(
        client.post(
            url + "/samples",
            json=sample(
                id="old-case",
                scenario="service",
                model="demo-agent",
                version="v1",
                evidence={
                    "expected_final_state": "DONE",
                    "observed_final_state": "DONE",
                    "outcome_reference": "receipt-old-case",
                },
            ),
        )
    )
    assert "collection" not in authored
    external_model = {"name": "outside-agent", "version": "v2"}
    ok(
        client.post(
            url + "/evaluations/runs",
            json={
                "id": "outside",
                "name": "外部",
                "plan_id": "p-receipt",
                "dataset": unindexed_dataset,
                "model": external_model,
                "input": {
                    "scenario": "service",
                    "cases": [
                        {
                            "case_id": "legacy:left:" + digest("old-case"),
                            "expected_final_state": "DONE",
                            "observed_final_state": "PENDING",
                            "outcome_reference": "receipt-outside-case",
                        }
                    ],
                },
            },
        )
    )
    left = source(unindexed_dataset, "v1") | {"include_legacy": True}
    right = {
        "kind": "latest_run",
        "dataset": unindexed_dataset,
        "model": external_model,
        "plan_id": "p-receipt",
    }
    ok(client.post(ep, json=workflow(left=left, right=right, policy="independent")))
    purpose = ep + "/eval-wf/runs"
    ok(client.post(purpose, json={"id": "r1"}))
    report = run_to_end(app, client, purpose + "/r1")
    assert report["status"] == "completed", report
    row = report["comparison"]["rows"][0]
    assert report["selection"]["left"]["unkeyed"] == 1
    assert row["matched"] == 0 and row["paired_delta"] is None
    assert (row["left"]["value"], row["right"]["value"], row["delta"]) == (100, 0, -100)
