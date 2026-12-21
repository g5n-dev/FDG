"""A customer can explicitly distinguish orders before quoting either order number."""

import pytest

from tests import test_voice_order_handoff_closure as existing
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok
from tests.test_voice_order_handoff_closure import (
    REFUND,
    listing,
    proof,
    refund,
)
from tests.test_voice_quality import edit, save, speech
from tests.test_voice_work import fact, publish, receipt_only

desk = existing.desk


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ("订单 A1001 申请退款", "还有一单也要退款。"),
        ("上一笔订单申请退款", "另一笔订单也要退款"),
        ("这单要退款", "第二单也申请退款"),
        ("第一单申请退款", "另一笔订单 B2002 也要退款"),
        ("订单 A1001 申请退款", "另外一笔退款也没到账"),
    ],
)
def test_unnumbered_additional_order_stays_open_across_regroup(desk, first, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = refund(c, doc, first=first, second=second)
    original = ok(c.get(path(doc)))["report"]
    for merged in [False, True]:
        if merged:
            body = edit(c, raw)
            for part in body["segments"]:
                part.update(turn=1, intent=REFUND)
            save(c, raw, body)
        item = listing(c, base)
        assert item["result"]["status"] == "waiting", item
        assert [o["turns"] for o in item["orders"]] == [[1], [1 if merged else 2]]
        assert all(o["result"]["status"] == "waiting" for o in item["orders"])
        assert original == ok(c.get(path(doc)))["report"]


@pytest.mark.parametrize(
    "text", ["两笔订单都要退款", "这两个订单一起退款", "2单都需要退款"]
)
def test_explicit_two_orders_without_identifiers_need_distinct_proofs(desk, text):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, first=text, second="就这两笔订单，谢谢")
    item = listing(c, base)
    assert [o["turns"] for o in item["orders"]] == [[1], [1]]
    url = base + "/work/" + raw["id"]
    assert (
        c.post(url, json=fact("proof", intent=REFUND, value="RF-1001")).status_code
        == 409
    )
    ok(c.post(url, json=proof(1, "RF-1001", "first-refund")))
    assert c.post(url, json=proof(2, "ＲＦ-１００１", "same-refund")).status_code == 409
    assert listing(c, base)["result"]["status"] == "waiting"
    ok(c.post(url, json=proof(2, "RF-1002", "second-refund")))
    assert listing(c, base)["result"]["status"] == "verified"


def test_implicit_unnumbered_order_requires_intent_review_before_local_evidence(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second="另一笔订单也是。")
    item = listing(c, base)
    assert item["review_turns"] == [2] and item["facts"] == {}
    url = base + "/work/" + raw["id"]
    assert (
        c.post(url, json=fact("proof", intent=REFUND, value="RF-1001")).status_code
        == 409
    )
    body = edit(c, raw)
    body["segments"][-1]["intent"] = REFUND
    save(c, raw, body)
    assert [o["turns"] for o in listing(c, base)["orders"]] == [[1], [2]]


@pytest.mark.parametrize(
    "tail",
    [
        "这笔申请退款两次了",
        "同一单退款的第二笔手续费",
        "不是另一单，还是这笔退款。",
        "只有一单要退款，没有另一笔订单。",
        "工单号 112 单独发给我，退款进度如何？",
        "第二天退款吗",
        "还有一笔 20 元的手续费",
        "退款不是两笔订单，是一个订单",
        "另一单的说法不对，还是订单 A1001 退款",
    ],
)
def test_repetition_amount_and_negation_do_not_invent_extra_orders(desk, tail):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, second=tail)
    item = listing(c, base)
    assert item["result"]["status"] == "verified" and not item.get("orders"), item


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("另", "一笔订单也要退款"),
        ("还有一", "单也需要退款"),
        ("订单号", "B2002 也要退款"),
        ("订", "单 B2002 也要退款"),
    ],
)
def test_split_customer_order_reference_stays_open_before_and_after_repair(
    desk, head, tail
):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = call(
        c,
        doc,
        "SPLIT",
        True,
        receipt="RF-A1001",
        segments=[
            speech(0, 800, "订单 A1001 申请退款"),
            speech(900, 1200, "好", "agent"),
            speech(1300, 1800, head),
            speech(1900, 2700, tail),
        ],
    )
    before = listing(c, base)
    assert before["result"]["status"] == "waiting", before
    assert [o["turns"] for o in before["orders"]] == [[1], [3]]
    body = edit(c, raw)
    body["segments"][-1]["turn"] = 2
    save(c, raw, body)
    after = listing(c, base)
    assert [o["turns"] for o in after["orders"]] == [[1], [2]]


def test_one_utterance_can_distinguish_two_requests_without_numbers(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, first="这单要退款，另一单也要退款。", second="谢谢")
    item = listing(c, base)
    assert item["result"]["status"] == "waiting"
    assert [o["turns"] for o in item["orders"]] == [[1], [1]]


def test_never_attach_customer_fragment_across_an_agent_reply(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, first="订单 A1001 要退款，另", second="一笔订单的退款怎么这么慢？")
    item = listing(c, base)
    assert item["result"]["status"] == "verified" and not item.get("orders")


@pytest.mark.parametrize(
    ("head", "tail"),
    [
        ("没有另", "一笔订单，只有原先的退款"),
        ("不是", "另一笔订单，仍是原来的退款"),
        ("退款工", "单号 S9001 怎么查"),
        ("退款运", "单号 SF9001 怎么查"),
        ("另一笔订单", "说错了，仍是原来的退款"),
    ],
)
def test_split_negation_or_ticket_cannot_add_a_spurious_order(desk, head, tail):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    call(
        c,
        doc,
        "SPLIT-CONTROL",
        True,
        receipt="RF-A1001",
        segments=[
            speech(0, 800, "订单 A1001 申请退款"),
            speech(900, 1200, "好", "agent"),
            speech(1300, 1800, head),
            speech(1900, 2700, tail),
        ],
    )
    item = listing(c, base)
    assert not item.get("orders") and not item.get("review_turns"), item
    assert item["result"]["status"] == "verified"


@pytest.mark.parametrize(
    ("text", "count"),
    [
        ("三笔订单都要退款", 3),
        ("四个订单退款", 4),
        ("９单都要退款", 9),
        ("这十笔订单都要退款", 10),
    ],
)
def test_explicit_order_quantity_is_not_collapsed_to_a_pair(desk, text, count):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, first=text, second="谢谢")
    item = listing(c, base)
    assert item["result"]["status"] == "waiting"
    assert [o["order_index"] for o in item["orders"]] == list(range(1, count + 1))
