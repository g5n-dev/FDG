"""Project-scoped imports, review revisions and reporting through the voice API."""

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import wave

import pytest
from fastapi.testclient import TestClient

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
        other = ok(reviewer.post(edit, json=annotate(ratings={"naturalness": 5})))
        assert other["annotation"]["revision"] == 1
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
        menu = ok(client.get(url + "/catalog"))["scenarios"]["service"]["evidence"]
        restricted = {"receipt_id", "resolved", "expected_tool_calls", "tool_calls"}
        assert not restricted.intersection(menu)
        for evidence in [
            {"receipt_id": "internal", "resolved": True},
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
        assert "service.tool_match@1" not in report["metrics"]
