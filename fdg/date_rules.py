"""Bounded date/time inheritance from user turns. No gold or assistant text enters this executor."""

import re
import unicodedata
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

VERSION = "dialogue.date/inherit@1"
DAYS = "一二三四五六日"
NUM = r"(?:[0-9]{1,2}|[零一二两三四五六七八九十]{1,3})"
SHIFT = re.compile(rf"(往后推|往前推|提前|推迟|顺延|延后|后移)({NUM})(天|日|小时|分钟)")
WEEK = re.compile(r"(下周|下星期|星期|周)([一二三四五六日天])")
CLOCK = re.compile(
    rf"(?<![0-9零一二两三四五六七八九十])(上午|中午|下午|晚上|凌晨)?({NUM})"
    rf"(?:点(半|{NUM}分)?|:([0-9]{{2}}))(?![0-9零一二两三四五六七八九十分刻:])"
)
CHANGE = re.compile("改成|改为|改到|换成|换到|更正为|不对[,。]?")
UNCLEAR = re.compile(
    r"取消|算了|或者|还是改|不要|别改到|不确定|不是|不行|不能|不方便|"
    r"不对[吗么]|大后天|前天|上周|上星期|下下|周末|半小时|下个月|下月|"
    r"\d+月\d+|\d+[/年]\d+|\d+天[前后]|一刻|三刻"
)
TEMPORAL = re.compile(
    "周|星期|点|天|日期|时刻|分钟|小时|上午|下午|中午|晚上|凌晨|:|改期|提前|顺延|推迟|延后|往后推|往前推"
)
RELATIVE = re.compile("今天|明天|后天|昨天")
ABSOLUTE = re.compile(r"(?<![0-9])(\d{4}-\d\d-\d\d)(?![0-9])")


def number(raw):
    if raw.isdigit():
        return int(raw)
    raw = raw.replace("两", "二")
    if "十" in raw:
        tens, units = raw.split("十")
        return number(tens or "一") * 10 + number(units or "零")
    if len(raw) != 1:
        raise ValueError
    return "零一二三四五六七八九".index(raw)


def _local(day, minutes, zone):
    wall = datetime.combine(day, datetime.min.time()) + timedelta(minutes=minutes)
    first = wall.replace(tzinfo=zone)
    if first.utcoffset() != first.replace(fold=1).utcoffset():
        raise ValueError("需要确认夏令时切换附近的本地时刻")
    return first


def _corrections(text):
    # The first assignment can introduce one slot that a later correction
    # intentionally keeps ("周三下午两点，改为四点"). Never merge alternatives.
    text = re.sub(r"^不是[^,。]+[,。](?:而?是|要)", "", text)
    if ("?" in text and TEMPORAL.search(text)) or "不对吗" in text:
        raise ValueError
    parts = CHANGE.split(text)
    if len(parts) > 4 or not parts[-1].strip("。,!"):
        raise ValueError
    if len(parts) > 1 and (
        not TEMPORAL.search(parts[-1]) and not ABSOLUTE.search(parts[-1])
    ):
        raise ValueError
    return [part for part in parts if part]


def replay(messages, anchor=None, zone=None):
    """Capture the state after each user turn. Unsupported choices stay unknown."""
    try:
        tz = ZoneInfo(zone) if zone else None
        instant = datetime.fromisoformat(anchor) if anchor else None
        base = (
            instant.astimezone(tz).date() if instant and instant.tzinfo and tz else None
        )
    except (ValueError, OverflowError, ZoneInfoNotFoundError):
        return {}
    result = {}
    day = weekday = minutes = None
    for msg in messages:
        if msg.get("role") != "user":
            continue
        text = unicodedata.normalize("NFKC", msg.get("text", "")).replace(" ", "")
        try:
            for text in _corrections(text):
                explicit = ABSOLUTE.findall(text)
                weekdays = WEEK.findall(text)
                relative = RELATIVE.findall(text)
                shifts = SHIFT.findall(text)
                clock_text = WEEK.sub(" ", ABSOLUTE.sub(" ", text))
                clocks = CLOCK.findall(clock_text)
                if (
                    UNCLEAR.search(text)
                    or re.search("或|到.*至|可不可以", text)
                    and TEMPORAL.search(text)
                    or len(explicit) + len(weekdays) + len(relative) + len(shifts) > 1
                    or len(clocks) > 1
                    or re.search(
                        r"\d:|[0-9零一二两三四五六七八九十]点",
                        CLOCK.sub("", clock_text),
                    )
                    or shifts
                    and clocks
                    and shifts[0][-1] in ("小时", "分钟")
                ):
                    raise ValueError
                if explicit:
                    day = date.fromisoformat(explicit[0])
                    weekday = day.weekday()
                if relative:
                    if not base:
                        raise ValueError
                    day = base + timedelta(
                        days={"今天": 0, "明天": 1, "后天": 2, "昨天": -1}[relative[0]]
                    )
                    weekday = day.weekday()
                if weekdays:
                    kind, value = weekdays[0]
                    weekday = DAYS.index(value.replace("天", "日"))
                    day = None
                    if kind.startswith("下"):
                        if not base:
                            raise ValueError
                        day = base + timedelta(days=7 + weekday - base.weekday())
                if shifts:
                    action, amount, unit = shifts[0]
                    step = number(amount) * (-1 if action in ("提前", "往前推") else 1)
                    offset = step
                    if unit in ("小时", "分钟"):
                        if minutes is None:
                            raise ValueError
                        shift = step * (60 if unit == "小时" else 1)
                        if day and tz:
                            instant = _local(day, minutes, tz).astimezone(
                                timezone.utc
                            ) + timedelta(minutes=shift)
                            local = instant.astimezone(tz)
                            offset = (local.date() - day).days
                            minutes = local.hour * 60 + local.minute
                        else:
                            offset, minutes = divmod(minutes + shift, 1440)
                    if weekday is not None:
                        weekday = (weekday + offset) % 7
                    if day:
                        day += timedelta(days=offset)
                if clocks:
                    prefix, hour, minute, digital = clocks[0]
                    h = number(hour)
                    m = (
                        30
                        if minute == "半"
                        else number(digital or minute.rstrip("分") or "0")
                    )
                    if prefix and not 1 <= h <= 12 or m > 59 or h >= 24:
                        raise ValueError
                    if prefix in ("上午", "晚上") and h == 12:
                        raise ValueError
                    if prefix in ("下午", "晚上", "中午") and h < 12:
                        h += 12
                    if prefix == "凌晨" and h == 12:
                        h = 0
                    minutes = h * 60 + m
                elif re.search("上午|中午|下午|晚上|凌晨", text):
                    minutes = None
                if day and tz and minutes is not None:
                    _local(day, minutes, tz)
                if not (
                    weekdays or relative or explicit or shifts or clocks
                ) and re.search(
                    "改期|下周|改天|提前|顺延|推迟|延后|往后推|往前推|下个月|几点|哪天|时区|下星期",
                    text,
                ):
                    raise ValueError
        except (ValueError, OverflowError):
            day = weekday = minutes = None
        result[msg["turn"]] = (
            day.isoformat()
            if day
            else "周" + DAYS[weekday]
            if weekday is not None
            else None,
            f"{minutes // 60:02d}:{minutes % 60:02d}" if minutes is not None else None,
        )
    return result
