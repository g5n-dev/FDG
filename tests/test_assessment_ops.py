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
            "expected_violations": ["missed", "found"],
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


def test_industry_tts_operators_cover_slo_signal_and_model_scores():
    rich = row(
        sample(
            "tts",
            {
                "first_audio_ms": 250,
                "synthesis_ms": 900,
                "reference_pinyin": ["bao1", "guo3", "yi3"],
                "transcript_pinyin": ["bao1", "guo3", "yi3"],
                "clipped_samples": 4,
                "total_samples": 1000,
                "silence_ms": 300,
                "pause_ms": 240,
                "syllable_count": 12,
                "loudness_lufs": -20,
                "snr_db": 32,
                "utmos_v2": 4.2,
                "utmos_model": "utmosv2-2024",
                "dnsmos_sig": 4.0,
                "dnsmos_bak": 4.5,
                "dnsmos_ovrl": 3.8,
                "dnsmos_model": "dnsmos-p835",
                "secs_wavlm": 0.82,
                "speaker_ref_id": "ref-01",
                "secs_model": "wavlm-large-sv",
            },
            duration=2000,
        )
    )
    metrics = rich["metrics"]
    assert metrics["tts.first_audio_slo@1"]["value"] == 100
    assert metrics["tts.pinyin_cer@1"]["value"] == 0
    assert metrics["tts.clipping@1"]["value"] == pytest.approx(0.4)
    assert metrics["tts.silence_ratio@1"]["value"] == 15
    assert metrics["tts.pause_ratio@1"]["value"] == 12
    assert metrics["tts.speech_rate@1"]["value"] == 360
    assert metrics["tts.loudness@1"]["value"] == -20
    assert metrics["tts.snr@1"]["value"] == 32
    assert metrics["tts.utmos_v2@1"]["value"] == pytest.approx(4.2)
    assert metrics["tts.dnsmos_ovrl@1"]["value"] == pytest.approx(3.8)
    assert metrics["tts.secs_wavlm@1"]["value"] == pytest.approx(0.82)
    # Missing model-score evidence stays missing, never zero.
    bare = row(sample("tts", {"first_audio_ms": 400}, duration=1000))
    assert bare["metrics"]["tts.first_audio_slo@1"]["value"] == 0
    assert bare["metrics"]["tts.utmos_v2@1"]["status"] == "missing"
    assert bare["metrics"]["tts.secs_wavlm@1"]["status"] == "missing"
    # SECS requires the reference id; a score alone is not enough.
    partial = row(sample("tts", {"secs_wavlm": 0.9}))
    assert partial["metrics"]["tts.secs_wavlm@1"]["status"] == "missing"


def test_pinyin_cer_exposes_polyphone_misreading_invisible_to_hanzi_cer():
    evidence = {
        "reference_text": "银行",
        "transcript": "银行",
        "reference_pinyin": ["yin2", "hang2"],
        "transcript_pinyin": ["yin2", "xing2"],
    }
    metrics = evaluate(sample("tts", evidence), [])
    assert metrics["tts.cer@1"]["value"] == 0
    assert metrics["tts.pinyin_cer@1"]["value"] == 50


def test_percentiles_add_p99_and_small_cohort_caution():
    rows = [
        row(sample("tts", {"first_audio_ms": value}, duration=1000))
        for value in range(100, 1100, 100)
    ]
    report = summarize(rows)["metrics"]["tts.first_audio@1"]
    assert report["p50"] == 500 and report["p95"] == 1000 and report["p99"] == 1000
    assert report["n_values"] == 10 and report["percentile_caution"] is True
    large = [
        row(sample("tts", {"first_audio_ms": value}, duration=1000))
        for value in range(1, 101)
    ]
    report = summarize(large)["metrics"]["tts.first_audio@1"]
    assert report["p99"] == 99 and report["percentile_caution"] is False


def test_service_tool_diagnostics_split_name_arguments_and_order():
    expected = [
        {"name": "lookup", "arguments": {"id": "A"}},
        {"name": "update", "arguments": {"date": "周日"}},
    ]
    actual = [
        {"name": "update", "arguments": {"date": "周日"}, "success": True},
        {"name": "lookup", "arguments": {"id": "B"}, "success": True},
    ]
    metrics = evaluate(
        sample(
            "service",
            {"expected_tool_calls": expected, "tool_calls": actual},
        ),
        [],
    )
    assert metrics["service.tool_match@1"]["value"] == 0
    assert metrics["service.tool_name_recall@1"]["value"] == 100
    assert metrics["service.tool_arg_accuracy@1"]["value"] == 50
    assert metrics["service.tool_order@1"]["value"] == 50
    hallucination = evaluate(
        sample(
            "service",
            {"expected_tool_calls": [], "tool_calls": [{"name": "x", "arguments": {}}]},
        ),
        [],
    )
    assert hallucination["service.no_tool_hallucination@1"]["value"] == 0
    clean = evaluate(
        sample("service", {"expected_tool_calls": [], "tool_calls": []}), []
    )
    assert clean["service.no_tool_hallucination@1"]["value"] == 100


def test_service_intent_slot_and_containment_metrics():
    evidence = {
        "expected_intents": ["reschedule", "query"],
        "detected_intents": ["reschedule"],
        "expected_slots": ["日期=周日", "时段=下午"],
        "extracted_slots": ["日期=周日"],
        "escalated": False,
        "receipt_id": "R-1",
        "resolved": True,
        "response_ms": 800,
        "handle_ms": 12000,
    }
    metrics = evaluate(sample("service", evidence), [])
    assert metrics["service.intent_precision@1"]["value"] == 100
    assert metrics["service.intent_recall@1"]["value"] == 50
    assert metrics["service.intent_f1@1"]["value"] == pytest.approx(200 / 3)
    assert metrics["service.intent_sequence@1"]["value"] == 0
    assert metrics["service.slot_f1@1"]["value"] == pytest.approx(200 / 3)
    assert metrics["service.joint_goal@1"]["value"] == 0
    assert metrics["service.containment@1"]["value"] == 100
    assert metrics["service.verified_containment@1"]["value"] == 100
    assert metrics["service.response@1"]["value"] == 800
    assert metrics["service.aht@1"]["value"] == 12000
    abandoned = evaluate(
        sample("service", {"escalated": False, "receipt_id": "R-2", "resolved": False}),
        [],
    )
    assert abandoned["service.containment@1"]["value"] == 100
    assert abandoned["service.verified_containment@1"]["value"] == 0


def test_pass_k_requires_k_receipted_trials_per_task():
    def trial(task, index, resolved):
        return row(
            sample(
                "service",
                {
                    "task_id": task,
                    "trial_index": index,
                    "receipt_id": f"R-{task}-{index}",
                    "resolved": resolved,
                },
            )
        )

    rows = [
        trial("t1", 1, True),
        trial("t1", 2, True),
        trial("t1", 3, True),
        trial("t1", 4, True),
        trial("t2", 1, True),
        trial("t2", 2, False),
        trial("t2", 3, True),
        trial("t2", 4, True),
        trial("t3", 1, True),  # fewer than k trials: excluded
    ]
    report = summarize(rows, "service")["metrics"]["service.pass_k@1"]
    assert report["value"] == 50
    assert (report["numerator"], report["denominator"]) == (1, 2)
    assert report["scope"] == "cohort"
    assert report["coverage"] is None
    assert report["known"] == report["total"] == 1
    # A task needs one and only one result for each of its first four trials.
    base = rows[:3]
    for last in (trial("t1", 3, True), trial("t1", 5, True)):
        assert summarize([*base, last])["metrics"]["service.pass_k@1"]["value"] is None
    for field, value in [("version", "v2"), ("model", "other"), ("locale", "en")]:
        other = trial("t1", 4, True)
        other["sample"][field] = value
        assert summarize([*base, other])["metrics"]["service.pass_k@1"]["value"] is None
    incomplete = trial("t1", 4, True)
    del incomplete["sample"]["evidence"]["receipt_id"]
    extra = [*base, incomplete, trial("t1", 5, True)]
    assert summarize(extra)["metrics"]["service.pass_k@1"]["value"] is None
    with pytest.raises(ValueError):
        validate_evidence("service", {"task_id": "t1", "trial_index": 1.5})
    # Per-sample evaluation never runs cohort operators.
    assert "service.pass_k@1" not in rows[0]["metrics"]
    empty = summarize([], "service")["metrics"]["service.pass_k@1"]
    assert empty["status"] == "missing" and empty["value"] is None


def test_qa_macro_averages_expose_long_tail_rules_and_verdict_errors():
    rows = [
        row(
            sample(
                "qa",
                {
                    "expected_violations": ["common", "rare"],
                    "detected_violations": ["common"],
                },
            )
        ),
        row(
            sample(
                "qa",
                {"expected_violations": ["common"], "detected_violations": ["common"]},
            )
        ),
    ]
    metrics = summarize(rows, "qa")["metrics"]
    # Micro recall (2/3) hides the rare-rule miss; macro recall averages the
    # per-rule recalls: common 2/2 = 100%, rare 0/1 = 0% → 50%.
    assert metrics["qa.recall@1"]["value"] == pytest.approx(200 / 3)
    assert metrics["qa.rule_macro_recall@1"]["value"] == 50
    assert metrics["qa.rule_macro_precision@1"]["value"] == 100
    # Per-rule F1: common 1.0, rare 0.0 → macro 50%.
    assert metrics["qa.rule_macro_f1@1"]["value"] == 50
    verdicts = [
        row(sample("qa", {"gold_pass": False, "machine_pass": True})),
        row(sample("qa", {"gold_pass": True, "machine_pass": True})),
        row(sample("qa", {"gold_pass": True, "machine_pass": False})),
    ]
    metrics = summarize(verdicts, "qa")["metrics"]
    assert metrics["qa.verdict_agreement@1"]["value"] == pytest.approx(100 / 3)
    assert metrics["qa.false_pass@1"]["value"] == 100
    assert metrics["qa.false_fail@1"]["value"] == 50


def test_weighted_kappa_rewards_adjacent_disagreement_and_flags_paradox():
    def reviewed(scores):
        return row(
            sample("tts", {}),
            [
                {"reviewer": f"r{i}", "ratings": {"naturalness": score}, "tags": []}
                for i, score in enumerate(scores)
            ],
        )

    perfect = summarize([reviewed([4, 4]), reviewed([2, 2])], "tts")
    assert perfect["metrics"]["tts.rating_kappa@1"]["value"] == 1
    adjacent = summarize([reviewed([4, 5]), reviewed([2, 3])], "tts")
    distant = summarize([reviewed([1, 5]), reviewed([1, 5])], "tts")
    assert (
        adjacent["metrics"]["tts.rating_kappa@1"]["value"]
        > distant["metrics"]["tts.rating_kappa@1"]["value"]
    )
    # Single-category cohort: chance agreement undefined, keep undefined.
    paradox = summarize([reviewed([5, 5])], "tts")
    assert paradox["metrics"]["tts.rating_kappa@1"]["status"] == "undefined"
    solo = summarize([reviewed([4])], "tts")
    assert solo["metrics"]["tts.rating_kappa@1"]["status"] == "missing"


def test_coaching_grounding_critical_difficulty_and_progress():
    turns = [
        {"role": "user", "text": "我想改期。"},
        {"role": "assistant", "text": "请问您希望改到哪天？"},
    ]
    evidence = {
        "turns": turns,
        "feedback_quotes": ["请问您希望改到哪天？", "不存在的原话"],
        "expected_objectives": ["clarify", "confirm"],
        "covered_objectives": ["clarify"],
        "critical_objectives": ["clarify"],
        "expected_difficulty": 3,
        "observed_difficulty": 3,
    }
    metrics = evaluate(sample("coaching", evidence), [])
    assert metrics["coaching.quote_grounded@1"]["value"] == 50
    assert metrics["coaching.critical_pass@1"]["value"] == 100
    assert metrics["coaching.difficulty_match@1"]["value"] == 100
    missed = evaluate(
        sample(
            "coaching",
            {
                "expected_objectives": ["clarify", "confirm"],
                "covered_objectives": ["confirm"],
                "critical_objectives": ["clarify"],
            },
        ),
        [],
    )
    assert missed["coaching.critical_pass@1"]["value"] == 0

    def attempt(trainee, index, score):
        return row(
            sample(
                "coaching",
                {
                    "trainee_id": trainee,
                    "scenario_id": "reschedule",
                    "attempt_index": index,
                    "rubric_score": score,
                },
            )
        )

    rows = [
        attempt("u1", 1, 60),
        attempt("u1", 2, 80),
        attempt("u2", 1, 70),  # single attempt: excluded
    ]
    progress = summarize(rows, "coaching")["metrics"]["coaching.improvement@1"]
    assert progress["value"] == 20
    for field, value in [("version", "v2"), ("model", "other"), ("locale", "en")]:
        other = attempt("u1", 2, 90)
        other["sample"][field] = value
        assert (
            summarize([rows[0], other])["metrics"]["coaching.improvement@1"]["value"]
            is None
        )
    duplicated = [rows[0], attempt("u1", 1, 100)]
    assert summarize(duplicated)["metrics"]["coaching.improvement@1"]["value"] is None
    with pytest.raises(ValueError):
        validate_evidence("coaching", {"attempt_index": 1.5})
    assert (progress["numerator"], progress["denominator"]) == (20, 1)
    assert (
        summarize([attempt("u2", 1, 70)], "coaching")["metrics"][
            "coaching.improvement@1"
        ]["status"]
        == "missing"
    )


def test_new_evidence_pairing_and_subset_rules_are_enforced():
    for scenario, evidence in [
        ("service", {"expected_slots": ["日期周日"]}),
        ("service", {"task_id": "t1"}),
        ("service", {"trial_index": 1}),
        ("coaching", {"rubric_score": 80}),
        (
            "coaching",
            {
                "expected_objectives": ["a"],
                "critical_objectives": ["b"],
            },
        ),
        ("tts", {"loudness_lufs": 5}),
        ("tts", {"secs_wavlm": 1.5}),
        ("tts", {"utmos_v2": 0}),
    ]:
        with pytest.raises(ValueError):
            validate_evidence(scenario, evidence)
    validate_evidence(
        "coaching",
        {
            "trainee_id": "u1",
            "scenario_id": "s1",
            "attempt_index": 1,
            "rubric_score": 80,
        },
    )
    validate_evidence("service", {"task_id": "t1", "trial_index": 1})
