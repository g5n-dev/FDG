"""Independent scalar oracle and timeline examples for speech evaluation."""

from random import Random

import pytest

from fdg.voice_evaluation import compare


def part(text, start=0, end=100, speaker="customer"):
    return {"text": text, "start_ms": start, "end_ms": end, "speaker": speaker}


def distance(x, y):
    row = list(range(len(y) + 1))
    for i, a in enumerate(x, 1):
        nxt = [i]
        for j, b in enumerate(y, 1):
            nxt.append(min(row[j] + 1, nxt[-1] + 1, row[j - 1] + (a != b)))
        row = nxt
    return row[-1]


def test_cer_uses_reference_characters_without_punctuation_case_or_spaces():
    original = [part(" 报 修，A＂bC！。\n"), part("12 号", 100, 200)]
    revised = [part("报修abc。13号", 0, 200)]
    assert compare(original, revised) == {
        "edits": 1,
        "characters": 8,
        "cer": 12.5,
        "voiced_ms": 200,
        "matched_ms": 200,
        "role_accuracy": 100.0,
        "reason": "",
    }
    inserted = compare([part("甲乙丙丁")], [part("甲")])
    assert inserted["edits"] == 3 and inserted["cer"] == 300
    assert compare([], [part("到货")])["cer"] == 100
    assert compare([part("C++")], [part("c")])["edits"] == 2


def test_exact_distances_against_dp_for_unequal_lengths_and_unicode():
    rng = Random(23)
    for n in (1, 2, 6, 33, 63, 64, 65, 111, 261):
        for m in (1, 4, 31, 63, 122):
            a = "".join(rng.choices("物流预约a2", k=n))
            b = "".join(rng.choices("物流预约a2", k=m))
            for original, reference in ((a, b), (b, a)):
                data = compare([part(original)], [part(reference)])
                assert data["edits"] == distance(original, reference)


def test_role_sets_compare_overlap_missing_and_silence_exactly_once():
    original = [
        part("您好", 0, 100, "agent"),
        part("查询", 50, 140),
        part("物流", 200, 250),
    ]
    reference = [
        part("您好", 0, 80, "agent"),
        part("查询", 60, 140),
        part("物流", 200, 260, "agent"),
    ]
    data = compare(original, reference)
    # Both agree over [0,50), [60,80), [100,140). Neither is speaking
    # over [140,200), and a missing tail still contributes to the denominator.
    assert data["matched_ms"] == 110 and data["voiced_ms"] == 200
    assert data["role_accuracy"] == pytest.approx(55)
    assert data["cer"] == 0
    assert compare([], reference)["role_accuracy"] == 0
    assert compare(reference, [])["role_accuracy"] == 0
    split = [part("查", 60, 110), part("询", 110, 140)]
    assert compare(split, [part("查询", 60, 140)])["role_accuracy"] == 100


def test_undefined_denominators_and_bounded_exact_scoring():
    empty = compare([], [])
    assert empty["voiced_ms"] == empty["characters"] == 0
    assert empty["cer"] is None and empty["role_accuracy"] is None and empty["reason"]
    spaces = compare([part("物流")], [part(" ，； ")])
    assert spaces["cer"] is None and spaces["reason"]
    trimmed = compare([part("查" * 79_999 + "货")], [part("查" * 79_999 + "账")])
    assert trimmed["edits"] == 1 and trimmed["characters"] == 80_000
    assert trimmed["cer"] == pytest.approx(100 / 80_000)
    long = compare([part("查" * 80_000)], [part("退" * 80_000)])
    assert long["cer"] is None and long["edits"] is None and long["reason"]
    assert long["role_accuracy"] == 100 and long["characters"] == 80_000
