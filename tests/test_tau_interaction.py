"""Synthetic τ-Voice trajectories. U = user, A = agent, X = both, . = silence."""

import json

import pytest

from fdg.tau_interaction import score_interactions


def trace(timeline, *, backchannels=(), inserts=()):
    ticks = []
    for i, state in enumerate(timeline):
        user = {"contains_speech": state in "UX"}
        if i in backchannels:
            user["turn_taking_action"] = {"action": "backchannel"}
        ticks.append(
            {
                "tick_id": i,
                "user_chunk": user,
                "agent_chunk": {"contains_speech": state in "AX"},
            }
        )
    for index, source, kind, text in inserts:
        ticks[index]["user_chunk"][source] = {
            "speech_insert": {"type": kind, "text": text}
        }
    return {"ticks": ticks}


def test_pool_events_across_simulations_without_losing_missed_replies():
    # Two replies (1 and 3 ticks), a missed reply, and an unfinished tail.
    pending = trace("U.U...AA.U.")
    pending["ticks"][0]["user_chunk"]["transcript"] = "private"
    report = score_interactions([pending, trace("U.A"), {}, {"ticks": []}])
    assert report == {
        "response_latency_mean": 0.4,
        "yield_latency_mean": None,
        "response_rate": 2 / 3,
        "yield_rate": None,
        "agent_interruption_rate": 0.0,
        "selectivity_backchannel": None,
        "selectivity_vocal_tic": None,
        "selectivity_non_directed": None,
        "counts": {
            "n_simulations": 2,
            "response_total": 3,
            "yield_total": 0,
            "backchannel_total": 0,
            "vocal_tic_total": 0,
            "non_directed_total": 0,
            "agent_interrupts_count": 0,
        },
    }
    assert "private" not in json.dumps(report, allow_nan=False)


def test_simultaneous_onsets_and_overlapping_agent_segments():
    # Agent wins an onset tie with the next user. Multiple agent starts can
    # occur within one user turn, so I_A is not a probability capped at one.
    report = score_interactions([trace("U.XXUXU.")], tick_seconds=0.25)
    assert report["counts"]["response_total"] == 1
    assert report["response_rate"] == 1
    assert report["response_latency_mean"] == 0.25
    assert report["counts"]["yield_total"] == 1
    assert report["yield_rate"] == 1
    assert report["yield_latency_mean"] == 0.5
    assert report["counts"]["agent_interrupts_count"] == 2
    assert report["agent_interruption_rate"] == 2


def test_yield_window_excludes_stop_at_two_seconds_and_absent_stop():
    report = score_interactions(
        [trace("AXAA.U."), trace("AXAAA."), trace("AXA")], tick_seconds=0.5
    )
    assert report["counts"]["yield_total"] == 3
    assert report["yield_rate"] == 1 / 3
    assert report["yield_latency_mean"] == 1.5
    # No response expected when the agent is speaking on the first tick
    # after the user segment or when neither side speaks again.
    assert report["counts"]["response_total"] == 0
    assert report["agent_interruption_rate"] is None


def test_selectivity_priorities_and_strict_one_second_window():
    tic = (1, "speech_effects", "vocal_tic", "um")
    background = (2, "source_effects", "non_directed_phrase", "private")
    report = score_interactions(
        [
            trace("AXU.", backchannels=(1,), inserts=(tic, background)),
            trace("AXXA.", backchannels=(1,)),
            trace("AXU.", inserts=(tic, background)),
            trace("AXX.", inserts=(background,)),
        ],
        tick_seconds=0.5,
    )
    assert report["counts"]["backchannel_total"] == 2
    assert report["counts"]["vocal_tic_total"] == 1
    assert report["counts"]["non_directed_total"] == 1
    assert report["counts"]["yield_total"] == 0
    assert report["selectivity_backchannel"] == 0.5
    assert report["selectivity_vocal_tic"] == 0
    assert report["selectivity_non_directed"] == 1
    assert "private" not in json.dumps(report)


def test_inserts_during_user_speech_or_silence_have_inclusive_reply_window():
    a = (0, "speech_effects", "vocal_tic", "um")
    b = (1, "source_effects", "vocal_tic", "um")
    c = (2, "source_effects", "vocal_tic", "ah")
    report = score_interactions(
        [
            trace("UU....A", inserts=(a,)),
            trace("UU.....A", inserts=(a,)),
            trace("......A", inserts=(a, b)),
            trace("....", inserts=(a, b, c)),
        ],
        tick_seconds=0.5,
    )
    assert report["counts"]["vocal_tic_total"] == 5
    assert report["selectivity_vocal_tic"] == 0.6


def test_gap_inserts_during_agent_speech_only_count_erroneous_yields():
    insert = (0, "source_effects", "non_directed_phrase", "aside")
    report = score_interactions(
        [trace(line, inserts=(insert,)) for line in ("AA.", "AA", "AAA.")],
        tick_seconds=0.5,
    )
    assert report["counts"]["non_directed_total"] == 2
    assert report["selectivity_non_directed"] == 0


def test_simultaneous_matching_inserts_keep_the_latest_active():
    inserts = [
        (0, "source_effects", "vocal_tic", "um"),
        (1, "source_effects", "vocal_tic", "um"),
        (1, "speech_effects", "vocal_tic", "um"),
        (2, "speech_effects", "vocal_tic", "um"),
    ]
    # First insert causes a yield. The second ends on tick 3, so a reply
    # exactly 2 seconds later on tick 7 also counts as an error.
    report = score_interactions([trace("A......A", inserts=inserts)], tick_seconds=0.5)
    assert report["counts"]["vocal_tic_total"] == 2
    assert report["selectivity_vocal_tic"] == 0


def test_terminal_stop_marker_and_empty_denominators():
    report = score_interactions([trace("A.X"), trace("UA"), trace("...")])
    assert report["counts"]["n_simulations"] == 3
    assert report["counts"]["agent_interrupts_count"] == 0
    assert all(v is None for k, v in report.items() if k != "counts")


@pytest.mark.parametrize(
    "value", [None, "0.2", True, 0, -1, float("nan"), float("inf"), 1e-320]
)
def test_reject_invalid_tick_duration(value):
    with pytest.raises(ValueError, match="tick_seconds"):
        score_interactions([trace("U.A")], value)


@pytest.mark.parametrize(
    "bad",
    [
        None,
        [],
        [{}],
        [None],
        [{"ticks": "invalid"}],
        [{"ticks": [None]}],
        [{"ticks": [{}]}],
        [{"ticks": [{"user_chunk": {"contains_speech": "false"}}]}],
        [{"ticks": [{"user_chunk": None, "tick_id": 1}]}],
        [trace("...", inserts=[(0, "source_effects", "unknown", "um")])],
    ],
)
def test_reject_malformed_or_unrecorded_input(bad):
    with pytest.raises(ValueError, match="ticks|simulations"):
        score_interactions(bad)
