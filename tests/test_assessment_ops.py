"""Cover metric units, missing evidence, and independently aggregated samples."""

import pytest

from fdg.assessment_ops import (
    Measurement,
    OPERATORS,
    Operator,
    SCENARIOS,
    evaluate,
    interruption_events,
    operator_catalog,
    register,
    summarize,
    validate_evidence,
)


def sample(scenario, evidence, *, version="v1", locale="zh-CN", duration=None):
    return {
        "id": "test",
        "scenario": scenario,
        "model": "sample",
        "version": version,
        "locale": locale,
        "evidence": evidence,
        "duration_ms": duration,
    }


def row(sample, annotations=()):
    return {
        "sample": sample,
        "annotations": annotations,
        "metrics": evaluate(sample, list(annotations)),
    }


def test_tts_character_weighting_timing_and_missing_denominators():
    first = row(
        sample(
            "tts",
            {
                "reference_text": "甲",
                "transcript": "甲乙丙",
                "first_audio_ms": 200,
                "synthesis_ms": 300,
            },
            duration=1000,
        )
    )
    second = row(
        sample(
            "tts",
            {
                "reference_text": "甲乙丙丁",
                "transcript": "甲乙丙丁",
                "first_audio_ms": 300,
                "synthesis_ms": 1500,
            },
            version="v2",
            duration=2000,
        )
    )
    missing = row(sample("tts", {"reference_text": "甲"}))
    empty = row(sample("tts", {"reference_text": "！", "transcript": ""}))
    assert first["metrics"]["tts.cer@1"]["value"] == 200
    report = summarize([first, second, missing, empty])
    result = report["metrics"]["tts.cer@1"]
    assert result["value"] == 40
    assert (result["numerator"], result["denominator"]) == (2, 5)
    assert (
        result["known"],
        result["missing"],
        result["undefined"],
        result["errors"],
    ) == (2, 1, 1, 0)
    assert result["coverage"] == 50
    assert report["metrics"]["tts.rtf@1"]["value"] == pytest.approx(0.6)
    assert report["metrics"]["tts.first_audio@1"]["p95"] == 300
    assert [(group["version"], group["total"]) for group in report["groups"]] == [
        ("v1", 3),
        ("v2", 1),
    ]


def test_tts_word_rate_requires_appropriate_word_boundaries():
    raw = sample(
        "tts", {"reference_text": "我想退费", "transcript": "我要退费"}, locale="und"
    )
    assert evaluate(raw, [])["tts.wer@1"]["status"] == "missing"
    raw["evidence"].update(
        reference_words=["我", "想", "退费"], transcript_words=["我", "要", "退费"]
    )
    assert evaluate(raw, [])["tts.wer@1"]["value"] == pytest.approx(100 / 3)
    english = sample(
        "tts",
        {"reference_text": "Hello, customer!", "transcript": "hello customer"},
        locale="en",
    )
    assert evaluate(english, [])["tts.wer@1"]["value"] == 0


def test_tts_human_ratings_use_one_value_per_review_and_tags_use_sample_counts():
    report = summarize(
        [
            row(
                sample("tts", {}),
                [
                    {
                        "reviewer": "reviewer-a",
                        "ratings": {"naturalness": 3},
                        "tags": [{"key": "pause"}, {"key": "pause"}],
                    },
                    {
                        "reviewer": "reviewer-b",
                        "ratings": {"naturalness": 5, "human_likeness": 2},
                        "tags": [{"key": "pause"}],
                    },
                ],
            ),
            row(
                sample("tts", {}),
                [
                    {
                        "reviewer": "reviewer-a",
                        "ratings": {"naturalness": 4},
                        "tags": [],
                    },
                ],
            ),
        ]
    )
    assert report["total"] == report["annotated"] == report["reviewers"] == 2
    assert report["tags"]["pause"] == 1
    naturalness = report["metrics"]["tts.naturalness@1"]
    assert (naturalness["value"], naturalness["denominator"], naturalness["known"]) == (
        4,
        3,
        2,
    )
    assert naturalness["distribution"] == {3: 1, 4: 1, 5: 1}
    assert report["metrics"]["tts.human_likeness@1"]["value"] == 2


def test_quality_micro_averages_keep_explicit_no_findings_and_missing_distinct():
    inputs = [
        {
            "expected_violations": ["missed", "found", "found"],
            "detected_violations": ["found", "wrong"],
            "critical_violations": ["missed"],
        },
        {"expected_violations": ["ok"], "detected_violations": ["ok"]},
        {"expected_violations": [], "detected_violations": []},
        {"expected_violations": ["unknown"]},
    ]
    report = summarize([row(sample("qa", evidence)) for evidence in inputs])["metrics"]
    assert report["qa.precision@1"]["value"] == pytest.approx(200 / 3)
    assert report["qa.recall@1"]["value"] == pytest.approx(200 / 3)
    assert report["qa.f1@1"]["value"] == pytest.approx(200 / 3)
    assert (report["qa.f1@1"]["undefined"], report["qa.f1@1"]["missing"]) == (1, 1)
    assert report["qa.exact@1"]["value"] == pytest.approx(200 / 3)
    assert report["qa.critical_miss@1"]["value"] == 100


def test_service_requires_receipts_checks_arguments_and_hides_restricted_operators():
    evidence = {
        "resolved": True,
        "expected_escalation": False,
        "escalated": False,
        "expected_tool_calls": [{"name": "booking.lookup", "arguments": {"id": 1}}],
        "tool_calls": [
            {"name": "booking.lookup", "arguments": {"id": True}, "success": True}
        ],
    }
    task = sample("service", evidence)
    validate_evidence("service", evidence)
    metrics = evaluate(task, [])
    assert metrics["service.resolution@1"]["status"] == "missing"
    assert metrics["service.escalation@1"]["value"] == 100
    assert metrics["service.tool_match@1"]["value"] == 0
    assert metrics["service.tool_success@1"]["value"] == 100
    task["evidence"]["receipt_id"] = "txn-101"
    assert evaluate(task, [])["service.resolution@1"]["value"] == 100
    for visible in (
        evaluate(task, [], include_restricted=False),
        operator_catalog(include_restricted=False),
        summarize([row(task)], include_restricted=False)["metrics"],
    ):
        assert "service.resolution@1" not in visible
        assert "service.tool_match@1" not in visible
        assert "service.escalation@1" in visible


@pytest.mark.parametrize(
    ("scenario", "evidence"),
    [
        ("service", {"receipt_id": "未知"}),
        ("service", {"resolved": "yes"}),
        ("service", {"turns": [{"role": ["assistant"], "text": "x"}]}),
        (
            "service",
            {"tool_calls": [{"name": "test", "arguments": {"x": float("nan")}}]},
        ),
        ("tts", {"first_audio_ms": 100, "synthesis_ms": 50}),
        ("tts", {"transcript": "\ud800"}),
        ("qa", {"expected_violations": [], "critical_violations": ["not-expected"]}),
    ],
)
def test_evidence_rejects_invalid_shapes(scenario, evidence):
    with pytest.raises(ValueError):
        validate_evidence(scenario, evidence)


def test_registered_operators_compose_with_empty_reports_and_fail_independently(
    monkeypatch,
):
    monkeypatch.setitem(
        SCENARIOS["coaching"], "evidence", SCENARIOS["coaching"]["evidence"].copy()
    )

    def score(sample, annotations):
        if not sample["evidence"]:
            raise RuntimeError("failure")
        return Measurement(4, 5)

    operator = Operator(
        "coaching.test@1", "coaching", "Test", "Test metric", "%", score, factor=100
    )
    field = {
        "kind": "number",
        "label": "Model score",
        "description": "Versioned imported score",
        "minimum": 1,
        "maximum": 5,
    }
    try:
        register(operator, evidence_fields={"model_score_v1": field})
        with pytest.raises(ValueError):
            register(operator)
        validate_evidence("coaching", {"model_score_v1": 4})
        with pytest.raises(ValueError):
            validate_evidence("coaching", {"model_score_v1": 0})
        assert SCENARIOS["coaching"]["evidence"]["model_score_v1"] == field
        assert summarize([], "coaching")["metrics"][operator.id]["total"] == 0
        rows = [
            row(
                sample(
                    "coaching",
                    {"expected_objectives": ["a", "b"], "covered_objectives": ["a"]},
                )
            ),
            row(sample("coaching", {})),
        ]
        result = summarize(rows)["metrics"]
        assert result[operator.id]["value"] == 80
        assert (result[operator.id]["known"], result[operator.id]["errors"]) == (1, 1)
        assert result["coaching.objective_coverage@1"]["value"] == 50
    finally:
        OPERATORS.pop(operator.id, None)


def test_complete_speech_timeline_distinguishes_interruption_directions_and_overlap():
    task = sample(
        "service",
        {
            "turn_timing_complete": True,
            "turns": [
                {"role": "customer", "text": "开始", "start_ms": 0, "end_ms": 100},
                {"role": "assistant", "text": "回答", "start_ms": 50, "end_ms": 200},
                {"role": "user", "text": "纠正", "start_ms": 180, "end_ms": 225},
                {"role": "user", "text": "继续", "start_ms": 300, "end_ms": 400},
                {"role": "agent", "text": "同步", "start_ms": 300, "end_ms": 500},
                {"role": "user", "text": "确认", "start_ms": 500, "end_ms": 520},
                {"role": "tool", "text": "工具响应"},
            ],
        },
    )
    validate_evidence("service", task["evidence"])
    assert interruption_events(task) == [
        {
            "kind": "agent_interruption",
            "turn": 2,
            "related_turn": 1,
            "start_ms": 50,
            "end_ms": 100,
            "stop_delay_ms": None,
        },
        {
            "kind": "user_barge_in",
            "turn": 3,
            "related_turn": 2,
            "start_ms": 180,
            "end_ms": 200,
            "stop_delay_ms": 20,
        },
        {
            "kind": "speech_overlap",
            "turn": 4,
            "related_turn": 5,
            "start_ms": 300,
            "end_ms": 400,
            "stop_delay_ms": None,
        },
    ]
    metrics = evaluate(task, [])
    assert metrics["service.agent_interruption_rate@1"]["value"] == 50
    assert metrics["service.user_barge_in_rate@1"]["value"] == 25
    assert metrics["service.speech_overlap_ms@1"]["value"] == 170
    assert metrics["service.barge_in_stop_ms@1"]["value"] == 20
    assert metrics["service.interruption_intent_accuracy@1"]["status"] == "missing"


def test_legacy_text_only_turns_have_unknown_timing_while_complete_silence_is_observed():
    partial = sample("coaching", {"turns": [{"role": "user", "text": "继续"}]})
    silent = sample("coaching", {"turns": [], "turn_timing_complete": True})
    assert interruption_events(partial) is None
    assert interruption_events(silent) == []
    for item in (partial, silent):
        validate_evidence("coaching", item["evidence"])
    report = summarize([row(partial), row(silent)])["metrics"]
    assert report["coaching.user_barge_in_rate@1"]["undefined"] == 1
    assert report["coaching.user_barge_in_rate@1"]["missing"] == 1
    assert report["coaching.speech_overlap_ms@1"]["value"] == 0
    assert report["coaching.speech_overlap_ms@1"]["coverage"] == 50


def test_interruption_intents_use_separate_explicit_and_reviewed_references():
    task = sample(
        "qa",
        {
            "turns": [
                {"role": "user", "text": word}
                for word in ("纠正", "澄清", "我说", "等等")
            ],
            "reference_interruption_intents": [
                {"turn": 1, "intent": "correction"},
                {"turn": 2, "intent": "clarification"},
            ],
            "predicted_interruption_intents": [
                {"turn": 1, "intent": "correction"},
                {"turn": 2, "intent": "backchannel"},
                {"turn": 3, "intent": "take_floor"},
            ],
        },
    )
    first_review = {
        "reviewer": "a",
        "ratings": {},
        "tags": [
            {"key": "interruption_intent_correction", "turn": 1},
            {"key": "interruption_intent_clarification", "turn": 2},
            {"key": "interruption_intent_take_floor", "turn": 3},
            {"key": "interruption_intent_correction", "turn": 4},
        ],
    }
    second_review = {
        "reviewer": "b",
        "ratings": {},
        "tags": [
            {"key": "interruption_intent_correction", "turn": 1},
            {"key": "interruption_intent_backchannel", "turn": 2},
        ],
    }
    validate_evidence("qa", task["evidence"])
    metrics = evaluate(task, [first_review, second_review])
    assert metrics["qa.interruption_intent_accuracy@1"]["value"] == 50
    assert metrics["qa.interruption_intent_f1@1"]["value"] == 40
    reviewed = metrics["qa.reviewed_interruption_intent_accuracy@1"]
    assert (reviewed["numerator"], reviewed["denominator"]) == (2, 3)
    assert metrics["qa.interruption_intent_disagreement@1"]["value"] == 50
    assert metrics["qa.speech_overlap_ms@1"]["status"] == "missing"


@pytest.mark.parametrize(
    "evidence",
    [
        {"turn_timing_complete": True, "turns": [{"role": "user", "text": "x"}]},
        {"turns": [{"role": "user", "text": "x", "start_ms": 5}]},
        {
            "turn_timing_complete": True,
            "turns": [
                {"role": "user", "text": "x", "start_ms": 0, "end_ms": 2},
                {"role": "customer", "text": "y", "start_ms": 1, "end_ms": 3},
            ],
        },
        {
            "turns": [{"role": "tool", "text": "x"}],
            "predicted_interruption_intents": [{"turn": 1, "intent": "correction"}],
        },
        {
            "turns": [{"role": "user", "text": "x"}],
            "reference_interruption_intents": [
                {"turn": 1, "intent": "correction"},
                {"turn": 1, "intent": "clarification"},
            ],
        },
    ],
)
def test_interruption_evidence_requires_sound_timing_and_unique_dialogue_turn_anchors(
    evidence,
):
    with pytest.raises(ValueError):
        validate_evidence("service", evidence)
