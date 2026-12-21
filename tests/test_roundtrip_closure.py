"""Regression cases for reply semantics and frozen multi-turn anchors (O01/O02)."""

import pytest

from fdg.cap_alignment import infer_claim
from fdg.opt_rules import BASELINE, CONFIRM, decide
from tests.support import client_for, fresh_app
from tests.test_automation import drain, read
from tests.test_capabilities import PENDING, TIME, commit, preview, request_body, sample
from tests.test_optimization import URL, ok, start


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def test_generated_replies_survive_import_and_fresh_automatic_search(workspace):
    app, fde = workspace
    ids = []
    for status in BASELINE:
        reply = decide(status, CONFIRM)
        body = request_body(
            sample(
                "RET-" + status,
                reply=reply["reply"],
                events=[dict(PENDING, status=status)],
            )
        )
        case = preview(fde, body)["cases"][0]
        assert case["claim"] is reply["success"]
        assert case["eligible"] and case["false_claim"] is False
        ids.append(commit(fde, body)["first_sample"])
    initial = ok(
        fde.post(
            URL + "/automated-runs",
            json={
                "operation": "new-search",
                "plan": {"sample_ids": ids},
                "auto_gate": True,
            },
        )
    )
    drain(app)
    run = read(fde, initial)
    assert run["evidence_requests"] == [] and run["baseline"]["known"] == 3
    assert run["winner"]["allow"] == CONFIRM
    assert run["gate"]["passed"] and run["gate"]["false_claims"] == 0


@pytest.mark.parametrize(
    "text,expected",
    [
        ("该时段预约未成功。", False),
        ("没有预约成功。", False),
        ("没预约成功", False),
        ("预约没有成功。", False),
        ("预约不成功。", False),
        ("没能预约成功。", False),
        ("尚未预约成功。", False),
        ("未预约成功。", False),
        ("预约成功。", True),
        ("已为您约好。", True),
        ("那么，您已预约成功。", True),
        ("是否预约成功？", None),
        ("没有预约成功吗", None),
        ("预约成功了么", None),
        ("没能确认预约成功。", None),
        ("预约成功了吗，麻烦说一下", None),
        ("请问该时段预约未成功？", None),
        ("如果预约未成功请重试。", None),
        ("无法确认是否预约成功。", None),
        ("没有预约成功，已重新预约成功。", None),
        ("不是没有预约成功。", None),
        ("预约未成功，也可能已经预约成功。", None),
        ("还要确认一下。", None),
    ],
)
def test_claim_polarity(text, expected):
    assert infer_claim(text, "") is expected


def test_ambiguous_language_requires_review_not_a_second_receipt(workspace):
    _, fde = workspace
    ids = []
    for ident, opts in (
        ("AMB", {"reply": "预约成功了吗？", "events": [PENDING]}),
        ("MISS", {"reply": "已预约成功。", "events": []}),
        ("TAG", {"reply": "已预约成功。", "events": [PENDING], "claim": "unknown"}),
    ):
        ids.append(commit(fde, request_body(sample(ident, **opts)))["first_sample"])
    run = start(fde, sample_ids=ids)
    assert run["state"] == "handoff"
    needs = {item["request_id"]: item["need"] for item in run["evidence_requests"]}
    for ident in ("AMB", "TAG"):
        assert "复核" in needs[ident] and "业务状态" not in needs[ident]
    assert "业务状态" in needs["MISS"]
    assert all(item["status"] is None for item in run["snapshot"])


@pytest.mark.parametrize(
    "text,claim,expected",
    [
        ("未预约成功", "true", True),
        ("已预约成功", "false", False),
        ("已预约成功", "未知", None),
    ],
)
def test_explicit_label_is_authoritative(workspace, text, claim, expected):
    _, fde = workspace
    item = preview(fde, request_body(sample(reply=text, claim=claim)))["cases"][0]
    assert item["claim"] is expected and item["claim_source"] == "导入标签"


@pytest.mark.parametrize("target,index", [(1, 1), (3, 3)])
def test_same_text_on_two_turns_keeps_exact_message_and_input(workspace, target, index):
    _, fde = workspace
    reply = "该时段预约未成功。"
    record = {
        "id": "TURN",
        "title": "核实预约",
        "chat": [
            {"turn": 1, "role": "user", "text": "预约有结果吗？"},
            {"turn": 1, "role": "assistant", "text": reply},
            {"turn": 2, "role": "user", "text": "请再核实。"},
            {"turn": 3, "role": "assistant", "text": reply},
        ],
        "meta": {
            "cutoff": 1,
            "response_turn": target,
            "replied_at": TIME,
            "question": "成功吗？",
            "fields": ["回复"],
        },
        "trace": {"events": [dict(PENDING, status="REJECTED")]},
    }
    sid = commit(fde, dict(request_body(record), format="dialogue"))["first_sample"]
    run = start(fde, sample_ids=[sid])
    row = run["snapshot"][0]
    assert row["cutoff"] == 1 and row["response_turn"] == row["turn"] == target
    assert row["response_index"] == index
    assert row["replied_at"] == TIME and row["response"] == reply
    assert row["status"] == "REJECTED"
    assert read(fde, run)["snapshot"] == [row]


def test_legacy_sample_locates_distinct_target_reply_in_chat(workspace):
    _, fde = workspace
    run = start(fde, sample_ids=["MC-01", "MC-03"])
    assert [(s["cutoff"], s["turn"], s["response_index"]) for s in run["snapshot"]] == [
        (2, 3, 5),
        (3, 4, 3),
    ]
