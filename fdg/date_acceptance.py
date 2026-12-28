"""Independent date-only acceptance families. Only the gate receipt leaves this module."""

from . import date_rules
from .opt_rules import fingerprint

REVISION = "date-boundaries@1"
# Unrelated to customer samples and to the response-policy acceptance corpus.
_FAMILIES = (
    (
        "correction",
        ("周三下午两点", "改为周一", "请复述"),
        None,
        None,
        ("周一", "14:00"),
    ),
    ("overnight", ("周日23:45", "往后推三十分钟"), None, None, ("周一", "00:15")),
    ("backward", ("周一凌晨一点", "提前两小时"), None, None, ("周日", "23:00")),
    (
        "leap",
        ("明天上午十点",),
        "2024-02-28T09:00:00+00:00",
        "Asia/Shanghai",
        ("2024-02-29", "10:00"),
    ),
    (
        "year",
        ("明天十一点半",),
        "2025-12-31T23:00:00+00:00",
        "UTC",
        ("2026-01-01", "11:30"),
    ),
    (
        "zone",
        ("今天八点",),
        "2025-12-31T23:00:00+00:00",
        "Asia/Shanghai",
        ("2026-01-01", "08:00"),
    ),
    (
        "missing_zone",
        ("明天上午八点",),
        "2026-01-01T03:00:00+00:00",
        None,
        (None, None),
    ),
    ("missing_clock", ("周四", "推迟三小时"), None, None, (None, None)),
    ("preserve", ("星期二下午三点", "请先确认地点"), None, None, ("周二", "15:00")),
    (
        "dst",
        ("今天凌晨一点半", "往后推一小时"),
        "2025-03-09T08:00:00+00:00",
        "America/Los_Angeles",
        ("2025-03-09", "03:30"),
    ),
    ("alternative", ("周一或者周二",), None, None, (None, None)),
    ("same_turn", ("星期三上午十点，改成下午两点",), None, None, ("周三", "14:00")),
    ("negation", ("周五十点", "不是星期五，是星期六"), None, None, ("周六", "10:00")),
    ("refusal", ("周五十点", "周五不行"), None, None, (None, None)),
    (
        "ambiguous_clock",
        ("今天23:05", "明天九点？"),
        "2026-01-01T08:00:00Z",
        "UTC",
        (None, None),
    ),
    ("invalid_clock", ("周二129:00",), None, None, (None, None)),
    (
        "overlap",
        ("今天凌晨一点半",),
        "2026-11-01T08:00:00Z",
        "America/Los_Angeles",
        (None, None),
    ),
    (
        "gap",
        ("今天凌晨两点半",),
        "2026-03-08T08:00:00Z",
        "America/Los_Angeles",
        (None, None),
    ),
    ("cancel", ("周二八点", "取消预约"), None, None, (None, None)),
)


def assess():
    values = []
    for _, turns, at, tz, expected in _FAMILIES:
        messages = [
            dict(turn=i, role="user", text=text) for i, text in enumerate(turns, 1)
        ]
        values.append(date_rules.replay(messages, at, tz).get(len(turns)) == expected)
    return dict(
        revision=REVISION,
        total=len(values),
        passed=all(values),
        set_digest=fingerprint(_FAMILIES),
        executor=date_rules.VERSION,
    )
