"""Validation of the visible questionnaire, independent from identity and persistence."""

from __future__ import annotations

import json
import math
from hashlib import sha256
from typing import Any

from fastapi import HTTPException


def compact(value: Any) -> str:
    return json.dumps(
        value,
        sort_keys=True,
        ensure_ascii=False,
        separators=(",", ":"),
        allow_nan=False,
    )


def digest(value: Any) -> str:
    return sha256(compact(value).encode("utf-8")).hexdigest()


def check(ok: Any, message: str, status: int = 422):
    if not ok:
        raise HTTPException(status, message)


def short_text(value: Any, maximum=2000, required=False) -> str:
    check(
        isinstance(value, str) and len(value) <= maximum,
        f"请填写不超过 {maximum} 字的文字。",
    )
    check(not required or value.strip(), "请填写必需的答案或依据。")
    return value.strip()


def project(form: dict, reverse: bool) -> dict:
    """Allowlist projection. Never copy a source row, observer state or answer key."""
    result = {
        "prompt": form["prompt"],
        "fields": form["fields"],
        "cutoff": form["cutoff"],
        "focus": form["focus"],
        "complete": form.get("complete", False),
        "messages": [
            {
                "key": m["key"],
                "speaker": m["speaker"],
                "text": m["text"],
                "turn": m["turn"],
            }
            for m in form["messages"]
        ],
    }
    if form.get("outputs"):
        outputs = form["outputs"]
        result["outputs"] = list(reversed(outputs)) if reverse else list(outputs)
    return result


def _anchors(value: Any, visible: dict) -> list[dict]:
    check(isinstance(value, list) and len(value) <= 16, "每题最多引用 16 处证据。")
    texts = {m["key"]: m["text"] for m in visible["messages"]}
    texts.update(
        {f"output-{i}": text for i, text in enumerate(visible.get("outputs", []))}
    )
    result = []
    for a in value:
        check(
            isinstance(a, dict)
            and set(a) <= {"key", "start", "end", "quote", "reference"},
            "证据格式不正确。",
        )
        key, start, end = a.get("key"), a.get("start"), a.get("end")
        check(isinstance(key, str) and key in texts, "只能引用当前题面的证据。")
        text = texts[key]
        check(
            type(start) is int and type(end) is int and 0 <= start < end <= len(text),
            "请重新选择有效的原文区间。",
        )
        check(0 < end - start <= 1024, "单次引用请控制在 1024 字内。")
        quote = text[start:end]
        check(quote == a.get("quote"), "原文与选区不一致，请重新引用。")
        pos = {"key": key, "start": start, "end": end, "quote": quote}
        if "reference" in a:
            ref = a["reference"]
            messages = {m["key"]: m for m in visible["messages"]}
            check(
                isinstance(ref, dict)
                and set(ref) == {"key", "field", "relation"}
                and isinstance(ref["key"], str)
                and ref["key"] in messages
                and key in messages
                and messages[ref["key"]]["turn"] < messages[key]["turn"]
                and ref["field"] in visible["fields"]
                and ref["relation"] in ("keep", "replace", "relative", "negate"),
                "引用必须指向当前题面内更早的轮次及有效字段。",
            )
            pos["reference"] = dict(ref)
        if pos not in result:
            result.append(pos)
    return result


def validate_answer(value: Any, visible: dict, kind: str, *, final: bool) -> dict:
    """Validate partial saves too, especially any reference to evidence out of scope."""
    keys = {"reason", "anchors", "outcome"}
    keys |= {"expected"} if kind == "label" else {"scores", "preference"}
    check(
        isinstance(value, dict) and set(value) <= keys, "答案包含当前任务不允许的字段。"
    )
    outcome = value.get("outcome", "answer")
    check(
        outcome in ("answer", "missing", "inapplicable"),
        "请选择正常作答、材料不足或不适用。",
    )
    unresolved = outcome != "answer"
    answer = {
        "outcome": outcome,
        "reason": short_text(value.get("reason", ""), required=final),
        "anchors": _anchors(value.get("anchors", []), visible),
    }
    if unresolved:
        return answer
    if kind == "label":
        expected = value.get("expected", {})
        check(
            isinstance(expected, dict) and set(expected) <= set(visible["fields"]),
            "请按本题字段作答。",
        )
        answer["expected"] = {
            key: short_text(expected.get(key, ""), 500, required=final)
            for key in visible["fields"]
        }
    else:
        pref = value.get("preference", "")
        check(
            pref in ("", "left", "right", "tie", "incomparable")
            and (not final or pref),
            "请选择更合适的回答、平局或不可比。",
        )
        answer["preference"] = pref
        if pref == "incomparable":
            return answer
        vals = value.get("scores", [None] * 6)
        check(
            isinstance(vals, list) and len(vals) == 6,
            "请分别为两个回答的三个维度评分。",
        )
        check(
            all(
                (type(n) is int and 1 <= n <= 5) or (not final and n is None)
                for n in vals
            ),
            "请为两个回答的每个维度选择 1 至 5 分。",
        )
        answer["scores"] = vals
    check(not final or answer["anchors"], "请在原场景中选取至少一处判断依据。")
    return answer


def canonical(answer: dict, reverse: bool) -> dict:
    """Strip presentation order before comparing independent decisions."""
    result = {**answer}
    if reverse:
        pref = answer.get("preference")
        if pref:
            result["preference"] = {"left": "right", "right": "left"}.get(pref, pref)
        if "scores" in answer:
            result["scores"] = answer["scores"][3:] + answer["scores"][:3]
        result["anchors"] = [
            {
                **a,
                "key": {"output-0": "output-1", "output-1": "output-0"}.get(
                    a["key"], a["key"]
                ),
            }
            for a in answer.get("anchors", [])
        ]
    return result


def _label_facts(answer: dict) -> tuple[str, frozenset[tuple[str, str, str, str]]]:
    # Compare the directed links that would be frozen with the expected values.
    # Different quote boundaries and citation order alone are not disagreements.
    links = frozenset(
        (anchor["key"], ref["key"], ref["field"], ref["relation"])
        for anchor in answer.get("anchors", [])
        if (ref := anchor.get("reference"))
    )
    return compact(answer["expected"]), links


def classify(answers: list[dict], kind: str) -> str:
    if not answers:
        return "collecting"
    if any(a["outcome"] != "answer" for a in answers):
        return "needs_evidence"
    if kind == "label":
        agree = len({_label_facts(a) for a in answers}) == 1
    else:
        prefs = {a["preference"] for a in answers}
        if "incomparable" in prefs:
            return "needs_evidence" if len(prefs) == 1 else "disputed"
        agree = len(prefs) == 1 and all(
            max(group) - min(group) < 2
            for group in zip(*(a["scores"] for a in answers))
        )
    return "ready" if agree else "disputed"


def route(score: Any, uncertainty: Any, threshold: float) -> tuple[int, str]:
    def valid(number, maximum):
        return (
            type(number) in (float, int)
            and math.isfinite(number)
            and 0 <= number <= maximum
        )

    if not valid(score, 100):
        return 0, "待校验分数"
    if score < threshold:
        return 0, "未达阈值"
    if not valid(uncertainty, 1):
        return 0, "缺少有效不确定性"
    return (2, "双人独立判断") if uncertainty >= 0.60 else (1, "单人独立判断")
