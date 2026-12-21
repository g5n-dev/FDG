"""Monotone, role-aware alignment of authorized dialogue events."""

from collections import Counter
import re
import unicodedata

from fastapi import HTTPException


def _terms(s):
    # Bounded work even for very long messages. This score proposes alignment only.
    body = re.sub(r"[^\w]+", "", unicodedata.normalize("NFKC", s).casefold())[:128]
    return Counter(body)


def _cost(a, b, left, right):
    if a["role"] != b["role"]:
        return 9
    if a["text"] == b["text"]:
        return 0
    common = sum((left & right).values())
    similarity = 2 * common / max(1, left.total() + right.total())
    return 1.32 - 0.95 * similarity + (0 if a["turn"] == b["turn"] else 0.18)


def align(a, b):
    n, m = len(a), len(b)
    if n * m > 180000 or n + m > 2200:
        raise HTTPException(422, "对话较长，请先将关键区间导入为同源样本后分段比较。")
    terms_a = [_terms(e["text"]) for e in a]
    terms_b = [_terms(e["text"]) for e in b]
    d = [list(range(m + 1))] + [[i] + [0] * m for i in range(1, n + 1)]
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            d[i][j] = min(
                d[i - 1][j] + 1,
                d[i][j - 1] + 1,
                d[i - 1][j - 1]
                + _cost(a[i - 1], b[j - 1], terms_a[i - 1], terms_b[j - 1]),
            )
    pairs = []
    while n or m:
        if n and d[n][m] == d[n - 1][m] + 1:
            n -= 1
            pairs.append((n, None))
        elif m and d[n][m] == d[n][m - 1] + 1:
            m -= 1
            pairs.append((None, m))
        else:
            n -= 1
            m -= 1
            pairs.append((n, m))
    return pairs[::-1]


def difference(a, b, anchors=None, stop=None):
    ia = ib = 0
    pairs = []
    for first, second in anchors or []:
        if (
            not (ia <= first < len(a) and ib <= second < len(b))
            or a[first]["role"] != b[second]["role"]
        ):
            raise HTTPException(422, "对齐锚点须按消息顺序排列且角色相同。")
        pairs.extend(
            (x + ia if x is not None else None, y + ib if y is not None else None)
            for x, y in align(a[ia:first], b[ib:second])
        )
        pairs.append((first, second))
        ia = first + 1
        ib = second + 1
    pairs.extend(
        (x + ia if x is not None else None, y + ib if y is not None else None)
        for x, y in align(a[ia:], b[ib:])
    )
    if stop is not None and stop >= len(pairs):
        raise HTTPException(422, "目标变化点不在当前对齐范围内。")
    result = []
    for i, (x, y) in enumerate(pairs):
        left_event = a[x] if x is not None else None
        right_event = b[y] if y is not None else None
        flag = (
            "insert"
            if not left_event
            else "omit"
            if not right_event
            else "same"
            if left_event["text"] == right_event["text"]
            else "changed"
        )
        result.append(
            {
                "a": left_event,
                "b": right_event,
                "type": flag,
                "comparable": (stop is None or i < stop)
                and left_event is not None
                and right_event is not None,
                "left_index": x,
                "right_index": y,
            }
        )
    return result


def matches(value, expect, method):
    a, b = str(value).strip(), str(expect).strip()
    if method == "normalize":
        return (
            unicodedata.normalize("NFKC", a).casefold()
            == unicodedata.normalize("NFKC", b).casefold()
        )
    if method == "contains":
        return bool(b) and b in a
    return a == b
