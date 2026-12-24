"""Project-scoped imports, review revisions and reporting through the voice API."""

import json
import wave
from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO

import pytest
from fastapi.testclient import TestClient

from fdg.core import digest, dump
from tests.support import client_for, fresh_app
from tests.test_voice_contract import PROJECTS, body, goal, path
from tests.test_voice_cycles import ok


@pytest.fixture
def assessment():
    app = fresh_app()
    try:
        client = client_for(app)
        contract = ok(client.post(PROJECTS, json=body()))
        yield app, client, path(contract)
    finally:
        app.state.tmpdir.cleanup()


def sample(**overrides):
    return {
        "id": "tts-validation-01",
        "scenario": "tts",
        "title": "预约确认语音",
        "model": "synthesis-a",
        "version": "2026.04",
        "locale": "zh-CN",
        "evidence": {"reference_text": "预约成功", "transcript": "预约成工"},
        **overrides,
    }


def annotate(previous=0, *, ratings=None, tags=None, note=""):
    return {
        "previous": previous,
        "ratings": ratings if ratings is not None else {"naturalness": 4},
        "tags": tags if tags is not None else [],
        "note": note,
    }


def waveform():
    buffer = BytesIO()
    with wave.open(buffer, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(8000)
        wav.writeframes(bytes(8000 * 2))
    return buffer.getvalue()


def test_imports_are_scoped_by_contract_version_and_member(assessment):
    app, client, contract = assessment
    url = contract + "/assessments"
    data = sample()
    samples = url + "/samples"
    detail = samples + "/" + data["id"]
    menu = ok(client.get(url + "/catalog"))["scenarios"]
    assert {"tts", "service", "qa", "coaching"} <= menu.keys()
    assert "naturalness" in menu["tts"]["ratings"]
    assert "human_likeness" in menu["tts"]["ratings"]

    saved = ok(client.post(samples, json=data))
    assert saved["id"] == data["id"] and saved["evidence"] == data["evidence"]
    assert saved["rubric_version"] == menu["tts"]["version"]
    assert ok(client.post(samples, json=data)) == saved
    assert (
        client.post(samples, json=data | {"title": "替换已有样本"}).status_code == 409
    )
    assert client.post(samples, json=data | {"scenario": "wrong"}).status_code == 422
    assert (
        client.post(
            samples, json=data | {"evidence": {"first_audio_ms": True}}
        ).status_code
        == 422
    )
    assert (
        client.post(samples, headers={"X-CSRF-Token": "bad"}, json=data).status_code
        == 403
    )
    assert ok(client.get(samples, params={"scenario": "tts", "limit": 1}))["total"] == 1
    assert ok(client.get(samples, params={"scenario": "qa"}))["items"] == []

    with (
        TestClient(app) as anonymous,
        client_for(app, "admin") as admin,
        client_for(app, "expert1") as expert,
        client_for(app, tenant="hl") as foreign,
    ):
        for denied, status in [
            (anonymous, 401),
            (admin, 403),
            (expert, 403),
            (foreign, 404),
        ]:
            for route in [
                url + "/catalog",
                samples + "?scenario=tts&pending=true",
                detail,
                detail + "/audio",
                url + "/report?scenario=tts",
            ]:
                response = denied.get(route)
                assert response.status_code == status
                assert data["title"] not in response.text
            assert denied.post(samples, json=data).status_code == status

    versions = contract.rsplit("/", 1)[0]
    revised = ok(
        client.post(versions, json=body(previous=1, operation="assessments-v2"))
    )
    second = path(revised) + "/assessments/samples"
    assert client.get(second + "/" + data["id"]).status_code == 404
    replacement = ok(client.post(second, json=data | {"title": "第二版语音"}))
    assert replacement["title"] != ok(client.get(detail))["sample"]["title"]
    assert client.get(versions + "/900/assessments/catalog").status_code == 404


def test_authorized_wav_and_timestamp_anchors(assessment):
    _, client, contract = assessment
    url = contract + "/assessments/samples"
    data = sample(audio_b64=b64encode(waveform()).decode())
    assert client.post(url, json=data).status_code == 403
    authorized = data | {"audio_authorized": True}
    assert (
        client.post(url, json=authorized | {"audio_b64": "broken"}).status_code == 422
    )
    assert client.post(url, json=authorized | {"duration_ms": 2000}).status_code == 422
    stored = ok(client.post(url, json=authorized))
    assert stored["audio_available"] and stored["duration_ms"] == 1000
    assert "audio_b64" not in stored
    audio = client.get(url + "/" + data["id"] + "/audio")
    assert audio.status_code == 200
    assert audio.headers["content-type"] == "audio/wav"
    assert audio.headers["cache-control"] == "no-store"
    assert audio.content == waveform()

    edit = url + "/" + data["id"] + "/annotations"
    for patch in [
        {"ratings": {"naturalness": True}},
        {"ratings": {"naturalness": 6}},
        {"ratings": {"not_a_dimension": 3}},
        {"ratings": {}, "tags": []},
        {"tags": [{"key": "unknown", "start_ms": 1, "end_ms": 10}]},
        {"tags": [{"key": "mispronunciation", "start_ms": 1}]},
        {"tags": [{"key": "mispronunciation", "start_ms": 900, "end_ms": 1001}]},
        {"tags": [{"key": "mispronunciation", "start_ms": 50, "end_ms": 20}]},
    ]:
        assert client.post(edit, json=annotate() | patch).status_code == 422
    payload = annotate(
        tags=[{"key": "mispronunciation", "start_ms": 200, "end_ms": 350}]
    )
    reviewed = ok(client.post(edit, json=payload))
    assert reviewed["annotation"]["revision"] == 1
    assert reviewed["annotation"]["tags"][0]["end_ms"] == 350
    assert reviewed["sample"]["review_count"] == 1
    assert ok(client.post(edit, json=payload))["annotation"] == reviewed["annotation"]
    assert client.post(edit, json=payload | {"note": "另一条标注"}).status_code == 409


def test_latest_annotations_keep_reviewer_and_sample_denominators(assessment):
    app, client, contract = assessment
    url = contract + "/assessments"
    endpoint = url + "/report?scenario=tts"
    empty = ok(client.get(endpoint))
    assert empty["total"] == 0
    assert empty["metrics"]["tts.cer@1"]["value"] is None
    assert empty["groups"] == []

    data = sample()
    ok(client.post(url + "/samples", json=data))
    second = sample(id="tts-validation-02", version="2026.05", evidence={})
    ok(client.post(url + "/samples", json=second))
    detail = url + "/samples/" + data["id"]
    edit = detail + "/annotations"
    first = ok(client.post(edit, json=annotate(ratings={"naturalness": 2})))
    assert first["annotation"]["revision"] == 1
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO users(id,username,name,password_hash)
               SELECT 'fde2','fde2','第二位评审员',password_hash FROM users WHERE id='fde'"""
        )
        db.execute("INSERT INTO memberships VALUES('jc','fde2','fde')")
    with client_for(app, "fde2") as reviewer:
        assert ok(reviewer.get(detail))["annotation"] is None
        # A peer's score contributes to the count but does not clear my queue.
        pending = url + "/samples?scenario=tts&pending=true"
        tasks = ok(reviewer.get(pending))
        assert tasks["total"] == 2
        peer = next(item for item in tasks["items"] if item["id"] == data["id"])
        assert peer["review_count"] == 1 and peer["my_revision"] is None
        other = ok(reviewer.post(edit, json=annotate(ratings={"naturalness": 5})))
        assert other["annotation"]["revision"] == 1
        remaining = ok(reviewer.get(pending))
        assert remaining["total"] == 1 and remaining == ok(client.get(pending))
        assert ok(client.get(detail))["annotation"]["ratings"] == {"naturalness": 2}
    with client_for(app) as same_reviewer, ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(who.post, edit, json=annotate(1, note=note))
            for who, note in [(client, "复核 A"), (same_reviewer, "复核 B")]
        ]
        assert sorted(future.result().status_code for future in futures) == [200, 409]
    current = ok(client.get(detail))
    assert current["annotation"]["revision"] == 2
    assert current["sample"]["review_count"] == 2
    assert ok(client.get(detail, params={"revision": 1}))["annotation"]["ratings"] == {
        "naturalness": 2
    }
    report = ok(client.get(endpoint))
    assert (report["total"], report["annotated"], report["reviewers"]) == (2, 1, 2)
    ratings = report["metrics"]["tts.naturalness@1"]
    assert ratings["value"] == pytest.approx(4.5)
    assert (ratings["known"], ratings["missing"]) == (1, 1)
    cer = report["metrics"]["tts.cer@1"]
    assert cer["value"] == pytest.approx(25)
    assert (cer["numerator"], cer["denominator"], cer["known"], cer["missing"]) == (
        1,
        4,
        1,
        1,
    )
    assert {(g["version"], g["total"]) for g in report["groups"]} == {
        ("2026.04", 1),
        ("2026.05", 1),
    }


def test_agent_templates_score_observations_and_keep_turn_anchors(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    turns = [
        {"role": "user", "text": "我想查询预约。"},
        {"role": "assistant", "text": "预约已确认。"},
    ]
    tool = {"name": "lookup_booking", "arguments": {"id": "B1"}}
    cases = [
        (
            "service",
            {
                "receipt_id": "B1",
                "resolved": True,
                "expected_escalation": True,
                "escalated": False,
                "expected_tool_calls": [tool],
                "tool_calls": [tool | {"success": True}],
            },
            "groundedness",
            "wrong_escalation",
            {
                "resolution": 100,
                "escalation": 0,
                "tool_match": 100,
                "tool_success": 100,
            },
        ),
        (
            "qa",
            {
                "expected_violations": ["identity-check", "notice"],
                "detected_violations": ["notice"],
                "critical_violations": ["identity-check"],
            },
            "evidence_quality",
            "false_negative",
            {"precision": 100, "recall": 50, "f1": 200 / 3, "critical_miss": 100},
        ),
        (
            "coaching",
            {
                "expected_objectives": ["confirm-intent", "clarify-options"],
                "covered_objectives": ["confirm-intent"],
            },
            "feedback_specificity",
            "missed_objective",
            {"objective_coverage": 50},
        ),
    ]
    for scenario, evidence, rating, tag, values in cases:
        saved = ok(
            client.post(
                url + "/samples",
                json=sample(
                    id=scenario + "-validation-01",
                    scenario=scenario,
                    evidence={"turns": turns, **evidence},
                ),
            )
        )
        edit = url + "/samples/" + saved["id"] + "/annotations"
        payload = annotate(ratings={rating: 3}, tags=[{"key": tag, "turn": 3}])
        assert client.post(edit, json=payload).status_code == 422
        payload["tags"][0]["turn"] = 2
        result = ok(client.post(edit, json=payload))
        assert result["annotation"]["tags"][0]["turn"] == 2
        result = ok(client.get(url + "/report", params={"scenario": scenario}))
        assert result["total"] == 1 and result["annotated"] == 1
        assert result["metrics"][f"{scenario}.{rating}@1"]["value"] == 3
        for metric, value in values.items():
            assert result["metrics"][f"{scenario}.{metric}@1"][
                "value"
            ] == pytest.approx(value)


def test_conversation_only_tenant_cannot_import_internal_agent_evidence(assessment):
    app, _, _ = assessment
    with client_for(app, tenant="hl") as client:
        doc = ok(
            client.post(PROJECTS, json=body(north_star=goal("response_p95_ms", 1500)))
        )
        url = path(doc) + "/assessments"
        catalog = ok(client.get(url + "/catalog"))
        assert catalog["benchmarks"] == {}
        benchmarks = url + "/benchmarks/tau-voice"
        assert client.get(benchmarks).status_code == 403
        assert (
            client.post(benchmarks, json={"id": "run", "name": "demo"}).status_code
            == 403
        )
        menu = catalog["scenarios"]["service"]["evidence"]
        restricted = {"receipt_id", "resolved", "expected_tool_calls", "tool_calls"}
        restricted.update(
            {"outcome_reference", "expected_final_state", "observed_final_state"}
        )
        assert not restricted.intersection(menu)
        for evidence in [
            {"receipt_id": "internal", "resolved": True},
            {"outcome_reference": "receipt-001"},
            {"expected_tool_calls": [], "tool_calls": []},
        ]:
            denied = client.post(
                url + "/samples", json=sample(scenario="service", evidence=evidence)
            )
            assert denied.status_code == 403
        valid = sample(
            scenario="service",
            evidence={"expected_escalation": True, "escalated": True},
        )
        ok(client.post(url + "/samples", json=valid))
        report = ok(client.get(url + "/report", params={"scenario": "service"}))
        assert report["total"] == 1
        assert report["metrics"]["service.escalation@1"]["value"] == 100
        assert "service.resolution@1" not in report["metrics"]
        assert "service.task_success@1" not in report["metrics"]
        assert "service.interrupted_task_success@1" not in report["metrics"]
        assert "service.tool_match@1" not in report["metrics"]


def test_interruption_annotations_feed_report_without_distributing_source_content(
    assessment,
):
    _, client, contract = assessment
    base = contract + "/assessments"
    turns = [
        {"role": "assistant", "text": "私有对话原文 A", "start_ms": 100, "end_ms": 800},
        {"role": "customer", "text": "私有对话原文 B", "start_ms": 500, "end_ms": 900},
    ]
    data = sample(
        id="private-record-01",
        scenario="service",
        title="私有样本标题",
        duration_ms=1000,
        evidence={
            "turns": turns,
            "turn_timing_complete": True,
            "predicted_interruption_intents": [{"turn": 2, "intent": "correction"}],
        },
    )
    assert (
        client.post(base + "/samples", json=data | {"duration_ms": 899}).status_code
        == 422
    )
    saved = ok(client.post(base + "/samples", json=data))
    detail_url = base + "/samples/" + saved["id"]
    detail = ok(client.get(detail_url))
    assert [
        (item["turn"], item["related_turn"]) for item in detail["interruptions"]
    ] == [(2, 1)]
    metric_id = "service.reviewed_interruption_intent_accuracy@1"
    assert detail["metrics"][metric_id]["value"] is None

    edit_url = detail_url + "/annotations"
    tag = {
        "key": "interruption_intent_correction",
        "turn": 2,
        "related_turn": 1,
        "note": "私有评审说明",
    }
    for invalid in (
        tag | {"turn": None},
        tag | {"related_turn": 2},
        tag | {"related_turn": 3},
    ):
        assert (
            client.post(edit_url, json=annotate(ratings={}, tags=[invalid])).status_code
            == 422
        )
    conflict = tag | {"key": "interruption_intent_clarification"}
    duplicated = annotate(ratings={}, tags=[tag, conflict])
    assert client.post(edit_url, json=duplicated).status_code == 422
    reviewed = ok(client.post(edit_url, json=annotate(ratings={}, tags=[tag])))
    assert reviewed["annotation"]["tags"] == [tag]
    assert reviewed["metrics"][metric_id]["value"] == 100

    report_response = client.get(base + "/report", params={"scenario": "service"})
    report = ok(report_response)
    assert report["metrics"][metric_id]["denominator"] == 1
    assert report["metrics"][metric_id]["value"] == 100
    for private in (
        "私有对话原文",
        "私有样本标题",
        "私有评审说明",
        "private-record-01",
    ):
        assert private not in report_response.text
    assert report["tags"]["interruption_intent_correction"] == 1


def test_legacy_untimed_dialogue_remains_valid_and_timing_is_unknown(assessment):
    _, client, contract = assessment
    base = contract + "/assessments"
    data = sample(
        scenario="qa",
        evidence={
            "turns": [{"role": "agent", "text": "您的预约已确认。"}],
            "expected_violations": [],
            "detected_violations": [],
        },
    )
    saved = ok(client.post(base + "/samples", json=data))
    result = ok(client.get(base + "/samples/" + saved["id"]))
    assert result["interruptions"] is None
    assert result["metrics"]["qa.exact@1"]["value"] == 100
    assert result["metrics"]["qa.agent_interruption_rate@1"]["status"] == "missing"


@pytest.mark.parametrize("scenario", ["service", "qa", "coaching"])
def test_task_outcomes_require_receipt_and_count_only_interrupted_tasks(
    assessment, scenario
):
    _, client, contract = assessment
    base = contract + "/assessments"
    outcome = {
        "task_goal": "改签航班",
        "expected_final_state": "REBOOKED",
        "observed_final_state": "REBOOKED",
        "turns": [
            {"role": "assistant", "text": "确认中。", "start_ms": 0, "end_ms": 500},
            {"role": "user", "text": "改到明天。", "start_ms": 200, "end_ms": 800},
        ],
        "turn_timing_complete": True,
    }
    for invalid in ({"outcome_reference": "暂无"}, {"expected_final_state": " "}):
        assert (
            client.post(
                base + "/samples",
                json=sample(scenario=scenario, evidence=outcome | invalid),
            ).status_code
            == 422
        )
    for i, override in enumerate(
        (
            {"outcome_reference": "receipt-01", "task_elapsed_ms": 4000},
            {
                "outcome_reference": "receipt-02",
                "task_elapsed_ms": 7000,
                "observed_final_state": "PENDING",
            },
            {"outcome_reference": "receipt-03", "turns": outcome["turns"][:1]},
            {},
            {"outcome_reference": "receipt-04", "turn_timing_complete": False},
        )
    ):
        ok(
            client.post(
                base + "/samples",
                json=sample(
                    id=f"sample-{i}", scenario=scenario, evidence=outcome | override
                ),
            )
        )
    metrics = ok(client.get(base + "/report", params={"scenario": scenario}))["metrics"]
    success = metrics[f"{scenario}.task_success@1"]
    assert (success["value"], success["denominator"], success["missing"]) == (75, 4, 1)
    interrupted = metrics[f"{scenario}.interrupted_task_success@1"]
    assert (interrupted["value"], interrupted["denominator"]) == (50, 2)
    assert (interrupted["undefined"], interrupted["missing"]) == (1, 2)
    elapsed = metrics[f"{scenario}.task_elapsed_ms@1"]
    assert (elapsed["p50"], elapsed["p95"], elapsed["known"]) == (4000, 7000, 2)


def tau_run():
    trial = {"id": "private-session", "task_id": "private-task", "trial": 0}
    cell = {
        "info": {
            "environment_info": {"domain_name": "retail"},
            "language": "en",
            "num_trials": 1,
            "audio_native_config": {
                "model": "private-model",
                "tick_duration_seconds": 0.125,
            },
        },
        "tasks": [{"id": trial["task_id"], "goal": "private-goal"}],
        "simulation_index": [trial | {"reward": 1, "termination_reason": "user_stop"}],
    }
    ticks = [
        {
            "tick_id": i,
            "user_chunk": {
                "contains_speech": state == "U",
                "transcript": "private-text",
            },
            "agent_chunk": {"contains_speech": state == "A"},
        }
        for i, state in enumerate("U..A")
    ]
    return {
        "id": "run-1",
        "name": "双工基准回归",
        "results": [cell],
        "trajectories": [trial | {"ticks": ticks}],
    }


def test_tau_voice_is_scoped_immutable_and_persists_aggregates_only(assessment):
    app, client, contract = assessment
    base = contract + "/assessments"
    assert "tau-voice" in ok(client.get(base + "/catalog"))["benchmarks"]
    url = base + "/benchmarks/tau-voice"
    original = ok(client.get(base + "/report?scenario=service"))
    data = tau_run()
    assert client.get(url + "/run-1").status_code == 404
    assert (
        client.post(url, json=data, headers={"X-CSRF-Token": "bad"}).status_code == 403
    )
    response = client.post(url, json=data)
    saved = ok(response)
    assert "private-" not in response.text
    report = saved["report"]
    assert report["task"]["score"] == 1
    assert report["interaction"]["response_latency_mean"] == 0.25
    assert report["tick_duration_seconds"] == 0.125
    assert report["submitted_trajectories"] == 1
    assert ok(client.post(url, json=data)) == saved
    assert client.post(url, json=data | {"name": "覆盖"}).status_code == 409
    assert ok(client.get(url + "/run-1")) == saved
    assert ok(client.get(url))["items"] == [
        {k: saved[k] for k in ("id", "name", "created_at")}
    ]
    assert ok(client.get(base + "/report?scenario=service")) == original
    with app.state.connect() as db:
        assert "private-" not in str(
            tuple(db.execute("SELECT * FROM voice_assessment_benchmarks").fetchone())
        )
        assert all(
            "private-" not in str(tuple(row))
            for row in db.execute("SELECT * FROM events")
        )
    with client_for(app, "expert1") as expert, client_for(app, tenant="hl") as foreign:
        for other, status in ((expert, 403), (foreign, 404)):
            assert other.get(url).status_code == status
            assert other.get(url + "/run-1").status_code == status
            assert other.post(url, json=data).status_code == status
    revised = ok(
        client.post(
            contract.rsplit("/", 1)[0], json=body(previous=1, operation="benchmarks-v2")
        )
    )
    second = path(revised) + "/assessments/benchmarks/tau-voice"
    assert ok(client.get(second))["items"] == []
    assert client.get(second + "/run-1").status_code == 404
    assert (
        ok(client.post(second, json=data | {"results": []}))["report"][
            "tick_duration_seconds"
        ]
        == 0.2
    )


def test_tau_voice_rejects_mismatched_and_invalid_files_without_creating_history(
    assessment,
):
    _, client, contract = assessment
    url = contract + "/assessments/benchmarks/tau-voice"
    data = tau_run()
    item = data["trajectories"][0]
    for patch in (
        {"id": "other"},
        {"id": []},
        {"trial": 1},
        {"trial": False},
        {"task_id": "other"},
        {"ticks": []},
        {"ticks": [False]},
    ):
        assert (
            client.post(url, json=data | {"trajectories": [item | patch]}).status_code
            == 422
        )
    for patch in (
        {"trajectories": [item, item]},
        {"trajectories": [], "results": []},
        {"results": [{}]},
        {"results": [data["results"][0], data["results"][0]]},
    ):
        assert client.post(url, json=data | patch).status_code == 422
    data["results"][0]["info"]["audio_native_config"]["tick_duration_seconds"] = 0
    assert client.post(url, json=data).status_code == 422
    assert ok(client.get(url))["items"] == []


def test_sample_filters_and_my_revision_status(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    for n, model in enumerate(("alpha", "beta", "beta"), 1):
        ok(
            client.post(
                url + "/samples",
                json=sample(id=f"filter-{n:02}", model=model, title=f"样本{n}"),
            )
        )
    listed = ok(client.get(url + "/samples", params={"scenario": "tts"}))
    assert listed["total"] == 3
    assert all(item["my_revision"] is None for item in listed["items"])
    by_model = ok(
        client.get(url + "/samples", params={"scenario": "tts", "model": "beta"})
    )
    assert by_model["total"] == 2
    by_query = ok(
        client.get(url + "/samples", params={"scenario": "tts", "q": "filter-01"})
    )
    assert by_query["total"] == 1 and by_query["items"][0]["id"] == "filter-01"
    # LIKE wildcards in the query must be escaped, not interpreted.
    assert (
        ok(client.get(url + "/samples", params={"scenario": "tts", "q": "%"}))["total"]
        == 0
    )
    ok(
        client.post(
            url + "/samples/filter-01/annotations",
            json=annotate(ratings={"naturalness": 3}),
        )
    )
    mine = ok(client.get(url + "/samples", params={"scenario": "tts", "mine": True}))
    assert mine["total"] == 1 and mine["items"][0]["my_revision"] == 1
    assert mine["items"][0]["review_count"] == 1


def test_pending_annotation_filter_precedes_pagination_and_stays_in_scope(assessment):
    _, client, contract = assessment
    url = contract + "/assessments/samples"
    common = sample(id="reviewed", title="通知_测试")
    for item in [
        common | {"id": "first"},
        common | {"id": "second"},
        common,
        common | {"id": "other-model", "model": "other"},
        common | {"id": "other-title", "title": "通知A测试"},
        common | {"id": "other-scenario", "scenario": "service", "evidence": {}},
    ]:
        ok(client.post(url, json=item))
    edit = url + "/reviewed/annotations"
    ok(client.post(edit, json=annotate()))
    ok(client.post(edit, json=annotate(1, note="复核")))

    filters = {"scenario": "tts", "model": common["model"], "q": "通知_"}
    all_rows = ok(client.get(url, params=filters))
    assert all_rows["total"] == 3
    assert ok(client.get(url, params=filters | {"pending": False})) == all_rows
    mine = ok(client.get(url, params=filters | {"mine": True}))
    assert mine["total"] == 1 and mine["items"][0]["my_revision"] == 2
    pending = filters | {"pending": True}
    assert client.get(url, params=pending | {"mine": True}).status_code == 422
    remaining = [row for row in all_rows["items"] if row["id"] != "reviewed"]
    for offset in range(3):
        params = pending | {"limit": 1, "offset": offset}
        assert ok(client.get(url, params=params)) == {
            "total": 2,
            "items": remaining[offset : offset + 1],
        }

    # The same local ID in a new contract or project is independently pending.
    revised = ok(
        client.post(
            contract.rsplit("/", 1)[0], json=body(previous=1, operation="pending-v2")
        )
    )
    other = ok(
        client.post(
            PROJECTS, json=body(contract_no="FDG-02", operation="pending-other")
        )
    )
    for scope in [revised, other]:
        scoped = path(scope) + "/assessments/samples"
        saved = ok(client.post(scoped, json=common))
        assert ok(client.get(scoped, params=pending)) == {
            "total": 1,
            "items": [saved | {"my_revision": None}],
        }


def test_sample_creation_dates_are_inclusive_utc_days(assessment, monkeypatch):
    _, client, contract = assessment
    url = contract + "/assessments/samples"
    rows = [
        ("before", "2024-02-28T23:59:59.999999+00:00"),
        ("first", "2024-02-29T00:00:00+00:00"),
        ("reviewed", "2024-02-29T12:00:00+00:00"),
        ("last", "2024-02-29T23:59:59.999999+00:00"),
        ("after", "2024-03-01T00:00:00+00:00"),
        ("year-end", "2024-12-31T23:59:59.999999+00:00"),
        ("new-year", "2025-01-01T00:00:00+00:00"),
    ]
    with monkeypatch.context() as clock:
        times = iter(stamp for _, stamp in rows)
        clock.setattr("fdg.voice_assessments.now", lambda: next(times))
        for key, _ in rows:
            ok(client.post(url, json=sample(id=key)))
    ok(client.post(url + "/reviewed/annotations", json=annotate()))

    def check(total, ids, **filters):
        result = ok(client.get(url, params={"scenario": "tts", **filters}))
        assert result["total"] == total
        assert [row["id"] for row in result["items"]] == ids

    leap = {"created_from": "2024-02-29", "created_to": "2024-02-29"}
    check(3, ["last", "reviewed", "first"], **leap)
    check(4, ["last", "reviewed", "first", "before"], created_to="2024-02-29")
    check(3, ["new-year", "year-end", "after"], created_from="2024-03-01")
    check(2, ["year-end", "after"], created_from="2024-03-01", created_to="2024-12-31")
    check(0, [], created_from="9999-12-31", created_to="9999-12-31")
    check(len(rows), [key for key, _ in reversed(rows)])
    filters = {**leap, "model": "synthesis-a", "q": "预约"}
    check(1, ["reviewed"], mine=True, **filters)
    check(2, ["first"], pending=True, limit=1, offset=1, **filters)
    check(2, [], pending=True, limit=1, offset=2, **filters)
    check(0, [], pending=True, **(filters | {"model": "different"}))
    check(0, [], pending=True, **(filters | {"q": "different"}))


def test_sample_creation_dates_reject_non_calendar_days_and_reversed_bounds(assessment):
    _, client, contract = assessment
    url = contract + "/assessments/samples"
    for field in ("created_from", "created_to"):
        for invalid in (
            "",
            "2023-02-29",
            "2024-02-30",
            "20240229",
            "2024-W09-4",
            "2024-02-29T00:00:00Z",
        ):
            assert (
                client.get(url, params={"scenario": "tts", field: invalid}).status_code
                == 422
            )
    reversed_days = {
        "scenario": "tts",
        "created_from": "2025-01-01",
        "created_to": "2024-12-31",
    }
    assert client.get(url, params=reversed_days).status_code == 422


def test_batch_import_is_atomic_idempotent_and_reports_item_errors(assessment):
    app, client, contract = assessment
    url = contract + "/assessments"
    batch = {
        "operation": "assess-batch-001",
        "samples": [
            sample(id="batch-01"),
            sample(
                id="batch-02", evidence={"reference_text": "乙", "transcript": "乙"}
            ),
        ],
    }
    saved = ok(client.post(url + "/samples/batch", json=batch))
    assert saved["total"] == 2 and saved["created"] == 2
    assert ok(client.post(url + "/samples/batch", json=batch)) == saved
    project_id, _, version = contract.rsplit("/", 3)[-3:]
    legacy_payload = {
        **batch,
        "samples": [
            {
                **row,
                "duration_ms": None,
                "audio_b64": None,
                "audio_authorized": False,
                "source_call_id": None,
            }
            for row in batch["samples"]
        ],
    }
    with app.state.connect() as db:
        receipt = db.execute(
            "SELECT payload FROM agent_ops WHERE tenant='jc' AND op=?",
            (batch["operation"],),
        ).fetchone()
    assert receipt["payload"] == digest(
        dump([project_id, int(version), legacy_payload])
    )
    assert (
        client.post(
            url + "/samples/batch", json={**batch, "samples": batch["samples"][:1]}
        ).status_code
        == 409
    )
    bad = {
        "operation": "assess-batch-002",
        "samples": [
            sample(id="batch-03"),
            sample(id="batch-04", evidence={"first_audio_ms": True}),
        ],
    }
    rejected = client.post(url + "/samples/batch", json=bad)
    assert rejected.status_code == 422
    errors = rejected.json()["detail"]["errors"]
    assert errors == [
        {"index": 1, "id": "batch-04", "detail": "首段音频延迟（ms）的类型或范围有误。"}
    ]
    assert ok(client.get(url + "/samples", params={"scenario": "tts"}))["total"] == 2
    assert (
        client.post(
            url + "/samples/batch",
            json={
                "operation": "assess-batch-003",
                "samples": [sample(id="dup"), sample(id="dup")],
            },
        ).status_code
        == 422
    )
    # A batch may carry at most one audio attachment.
    two_audio = {
        "operation": "assess-batch-004",
        "samples": [
            sample(
                id="a1", audio_b64=b64encode(waveform()).decode(), audio_authorized=True
            ),
            sample(
                id="a2", audio_b64=b64encode(waveform()).decode(), audio_authorized=True
            ),
        ],
    }
    assert client.post(url + "/samples/batch", json=two_audio).status_code == 422
    collection = {
        "dataset": {"name": "regression", "version": "1"},
        "case_id": "case-01",
    }
    archived = {
        "operation": "assess-batch-005",
        "samples": [sample(id="archived-01", collection=collection)],
    }
    archived_result = ok(client.post(url + "/samples/batch", json=archived))
    assert archived_result["items"][0]["sample"]["collection"] == collection
    assert ok(client.post(url + "/samples/batch", json=archived)) == archived_result
    archived["samples"][0]["collection"]["case_id"] = "case-02"
    assert client.post(url + "/samples/batch", json=archived).status_code == 409


def test_compare_reports_overlap_and_keeps_exclusive_samples_separate(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    ok(
        client.post(
            url + "/samples",
            json=sample(
                id="cmp-left",
                model="A",
                evidence={"reference_text": "预约成功", "transcript": "预约成功"},
            ),
        )
    )
    ok(
        client.post(
            url + "/samples",
            json=sample(
                id="cmp-right",
                model="B",
                evidence={"reference_text": "预约成功", "transcript": "预约成工"},
            ),
        )
    )
    ok(
        client.post(
            url + "/samples",
            json=sample(id="cmp-left-only", model="A", version="2026.05"),
        )
    )
    result = ok(
        client.get(
            url + "/compare",
            params={
                "scenario": "tts",
                "left_model": "A",
                "left_version": "2026.04",
                "right_model": "B",
                "right_version": "2026.04",
            },
        )
    )
    assert result["left"]["total"] == 1 and result["right"]["total"] == 1
    assert result["left"]["metrics"]["tts.cer@1"]["value"] == 0
    assert result["right"]["metrics"]["tts.cer@1"]["value"] == 25
    assert result["overlap"]["common"] == 0
    assert "tts.cer@1" not in result["paired"]
    assert result["overlap"]["only_left"] == ["cmp-left"]
    assert result["overlap"]["only_right"] == ["cmp-right"]
    assert "reference_text" not in json.dumps(result, ensure_ascii=False)
    # The same input imported for both models pairs via input_key.
    ok(
        client.post(
            url + "/samples",
            json=sample(id="cmp-shared-a", model="A", evidence={"input_key": "case-7"}),
        )
    )
    ok(
        client.post(
            url + "/samples",
            json=sample(id="cmp-shared-b", model="B", evidence={"input_key": "case-7"}),
        )
    )
    result = ok(
        client.get(
            url + "/compare",
            params={
                "scenario": "tts",
                "left_model": "A",
                "left_version": "2026.04",
                "right_model": "B",
                "right_version": "2026.04",
            },
        )
    )
    assert result["overlap"]["common"] == 1
    assert result["overlap"]["common_keys"] == ["case-7"]
    assert result["left"]["total"] == 2 and result["right"]["total"] == 2


def test_compare_pairs_only_unique_same_locale_inputs_known_on_both_sides(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    items = []

    def add(model, key, text, locale="zh-CN"):
        evidence = {"input_key": key, "reference_text": "甲乙"}
        if text is not None:
            evidence["transcript"] = text
        items.append(
            sample(
                id=f"cmp-{len(items)}", model=model, locale=locale, evidence=evidence
            )
        )

    add("A", "matched", "甲乙")
    add("B", "matched", "甲")
    add("A", "missing", "丙丁")
    add("B", "missing", None)
    add("A", "other", "丙丁")
    add("B", "other", "甲乙", "en")
    add("A", "repeated", "甲乙")
    add("A", "repeated", "丙丁")
    add("B", "repeated", "甲乙")
    add("B", "only-b", "甲乙")
    ok(
        client.post(
            url + "/samples/batch", json={"operation": "cmp-batch", "samples": items}
        )
    )
    params = {
        "scenario": "tts",
        "left_model": "A",
        "left_version": "2026.04",
        "right_model": "B",
        "right_version": "2026.04",
    }
    for locale in ("zh-CN", ""):
        result = ok(client.get(url + "/compare", params={**params, "locale": locale}))
        paired = result["paired"]["tts.cer@1"]
        assert paired == {"left": 0, "right": 50, "count": 1}
        assert result["right"]["total"] == (4 if locale else 5)


def test_imports_redact_contact_details_and_annotations_mask_notes(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    saved = ok(
        client.post(
            url + "/samples",
            json=sample(
                id="pii-01",
                title="联系 13812345678 确认",
                evidence={
                    "reference_text": "请致电13812345678或发邮件到 a.b@example.com 确认。",
                    "transcript": "请致电13812345678确认。",
                },
            ),
        )
    )
    assert "13812345678" not in json.dumps(saved, ensure_ascii=False)
    assert "a.b@example.com" not in json.dumps(saved, ensure_ascii=False)
    assert "[号码已隐藏]" in saved["title"]
    detail = ok(client.get(url + "/samples/pii-01"))
    assert "13812345678" not in json.dumps(detail, ensure_ascii=False)
    reviewed = ok(
        client.post(
            url + "/samples/pii-01/annotations",
            json=annotate(
                note="复核联系 13912345678",
                tags=[{"key": "mispronunciation", "note": "邮箱 c@d.com 读错"}],
            ),
        )
    )
    assert "13912345678" not in json.dumps(reviewed, ensure_ascii=False)
    assert "c@d.com" not in json.dumps(reviewed, ensure_ascii=False)


def test_annotation_conflict_returns_latest_and_replays_any_distance(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    ok(client.post(url + "/samples", json=sample(id="rev-01")))
    edit = url + "/samples/rev-01/annotations"
    ok(client.post(edit, json=annotate(ratings={"naturalness": 2})))
    ok(client.post(edit, json=annotate(1, ratings={"naturalness": 3})))
    ok(client.post(edit, json=annotate(2, ratings={"naturalness": 4})))
    # Replaying the exact content of revision 2 from previous=1 succeeds even
    # though the latest revision is 3 (multi-version idempotent replay).
    replay = ok(client.post(edit, json=annotate(1, ratings={"naturalness": 3})))
    assert replay["annotation"]["revision"] == 3
    # A genuinely new content based on a stale revision returns the latest.
    conflict = client.post(edit, json=annotate(1, ratings={"naturalness": 5}))
    assert conflict.status_code == 409
    detail = conflict.json()["detail"]
    assert detail["latest_revision"] == 3
    assert detail["latest"]["ratings"] == {"naturalness": 4}


def test_report_carries_manifest_and_rubric_pins(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    ok(client.post(url + "/samples", json=sample(id="man-01")))
    ok(client.post(url + "/samples", json=sample(id="man-02", version="2026.05")))
    aggregate = ok(client.get(url + "/report", params={"scenario": "tts"}))
    assert "samples" not in aggregate and "generated_at" not in aggregate
    report = ok(
        client.get(
            url + "/report", params={"scenario": "tts", "include_manifest": True}
        )
    )
    assert {key: report[key] for key in aggregate} == aggregate
    assert report["generated_at"]
    assert {row["id"] for row in report["samples"]} == {"man-01", "man-02"}
    assert report["rubric_versions"] == [1]
    assert all(row["rubric_version"] == 1 for row in report["samples"])
    assert "reference_text" not in json.dumps(report, ensure_ascii=False)


def test_set_valued_evidence_rejects_duplicates(assessment):
    _, client, contract = assessment
    url = contract + "/assessments"
    assert (
        client.post(
            url + "/samples",
            json=sample(
                id="dup-01",
                scenario="qa",
                evidence={"expected_violations": ["a", "a"], "detected_violations": []},
            ),
        ).status_code
        == 422
    )


def test_samples_do_not_block_contract_removal_like_other_voice_tables(assessment):
    """Contract ownership is a logical column, matching voice_calls/voice_labels.

    A foreign key on voice_contracts would make assessment evidence veto a
    contract deletion; the existing voice tables deliberately avoid that.
    """
    app, client, contract_path = assessment
    url = contract_path + "/assessments"
    # /api/voice/projects/{project_id}/contracts/{version}
    project_id = contract_path.split("/")[4]
    ok(client.post(url + "/samples", json=sample(id="fk-01")))
    with app.state.connect(write=True) as db:
        db.execute(
            "DELETE FROM voice_contracts WHERE tenant='jc' AND project_id=?",
            (project_id,),
        )
    # The contract is gone, so its scope check rejects every assessment route.
    assert client.get(url + "/catalog").status_code == 404
    assert client.get(url + "/report", params={"scenario": "tts"}).status_code == 404
    with app.state.connect() as db:
        fk = db.execute("PRAGMA foreign_key_list(voice_assessment_samples)").fetchall()
        assert [row["table"] for row in fk] == []
        # Annotations still reference their own sample within the same family.
        assert (
            db.execute(
                "SELECT count(*) FROM voice_assessment_samples WHERE tenant='jc'"
            ).fetchone()[0]
            == 1
        )


def test_sample_from_call_recording_inherits_holdout_revocation(assessment):
    """Audio copied from a call keeps the call's visibility, unlike plain uploads."""
    from tests.test_voice_calls import encoded, payload
    from tests.test_voice_calls import recording as pcm
    from tests.test_voice_cycles import project

    app, client, contract_path = assessment
    url = contract_path + "/assessments"
    # A real call with an authorized recording in the same tenant.
    demo = project(client)
    call = ok(
        client.post(
            "/api/voice/calls",
            json=payload(
                demo,
                audio_wav=encoded(pcm()),
                audio_authorized=True,
                external_id="source-for-assessment",
            ),
        )
    )
    assert call["audio_available"]
    body = sample(id="from-call-01") | {"source_call_id": call["id"]}
    # Authorization must be explicit, and the two audio sources are exclusive.
    assert client.post(url + "/samples", json=body).status_code == 422
    both = body | {"audio_authorized": True, "audio_b64": encoded(pcm())}
    assert client.post(url + "/samples", json=both).status_code == 422
    source = body | {"audio_authorized": True}
    for additional in (source, sample(audio_b64=encoded(pcm()), audio_authorized=True)):
        batch = {
            "operation": "audio-at-most-one",
            "samples": [source, additional | {"id": "a2"}],
        }
        assert client.post(url + "/samples/batch", json=batch).status_code == 422
    saved = ok(client.post(url + "/samples", json=source))
    assert saved["audio_available"] and saved["duration_ms"] == 6000
    # The provenance stays visible to the FDE for audit; authorization is
    # enforced when the audio is read, not by hiding the reference.
    assert saved["source_call_id"] == call["id"]
    audio_url = url + "/samples/from-call-01/audio"
    assert client.get(audio_url).content == pcm()
    # Other tenants and roles are refused exactly like the call's own audio.
    assert client_for(app, "fde", "hl").get(audio_url).status_code == 404
    assert client_for(app, "expert1").get(audio_url).status_code == 403
    # The call's family enters holdout: the copied audio is revoked with it.
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO samples SELECT tenant,'shadow',title,turns,score,uncertainty,tags,chat,outputs,trace,
          json_set(meta,'$.holdout',1),revision,created_at FROM samples WHERE tenant='jc' AND id=?""",
            (call["sample_id"],),
        )
    assert client.get("/api/voice/calls/" + call["id"] + "/audio").status_code == 404
    assert client.get(audio_url).status_code == 404
    # The sample record itself still exists; only the inherited audio is gone.
    detail = ok(client.get(url + "/samples/from-call-01"))["sample"]
    assert detail["audio_available"] and detail["source_call_id"] == call["id"]
