"""A call-level result must not silently settle another order with the same intent."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok, project
from tests.test_voice_quality import edit, save, speech
from tests.test_voice_work import fact, publish, receipt_only, work

REFUND = "退费退款"


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with client_for(app) as client:
            contract = project(client)
            yield app, client, contract, path(contract) + "/flows"
    finally:
        app.state.tmpdir.cleanup()


def refund(
    c, doc, second="另一笔订单 B2002 也要退款", first="订单 A1001 申请退款", **changes
):
    return call(
        c,
        doc,
        "TWO-REFUNDS",
        True,
        receipt="RF-A1001",
        segments=[
            speech(0, 1200, first),
            speech(1400, 2300, "收到，工单 C3003。", "agent"),
            speech(2500, 3400, second),
        ],
        **changes,
    )


def listing(c, base):
    data = work(c, base, REFUND)
    assert data["total"] == len(data["items"]) == 1
    return data["items"][0]


def proof(order, value, operation, **kwargs):
    return fact(
        "proof",
        intent=REFUND,
        order_index=order,
        value=value,
        operation=operation,
        **kwargs,
    )


@pytest.mark.parametrize(
    "second",
    [
        "另一笔订单 B2002 也要退款",
        "订单号：Ｂ２００２也要退款",
        "订单编号是 B-2002，请退款",
    ],
)
def test_same_intent_orders_cannot_share_whole_call_evidence(desk, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = refund(c, doc, second)
    original = ok(c.get(path(doc)))["report"]
    for merged in [False, True]:
        if merged:
            body = edit(c, raw)
            for p in body["segments"]:
                p.update(turn=1, intent=REFUND)
            save(c, raw, body)
        item = listing(c, base)
        assert item["result"]["status"] == "waiting"
        assert "多笔订单" in item["result"]["reason"]
        assert item["turns"] == ([1] if merged else [1, 2])
        assert [x["turns"] for x in item["orders"]] == [[1], [1 if merged else 2]]
        assert [x["order_index"] for x in item["orders"]] == [1, 2]
        assert not any(secret in str(item) for secret in ("A1001", "B2002", "C3003"))
        assert ok(c.get(path(doc)))["report"] == original
        assert original["north_star"]["known"] == 1


@pytest.mark.parametrize(
    "second",
    ["订单号：Ａ１００１再次申请退款", "同一单退款何时到账？", "退款金额是 2002 元"],
)
def test_one_order_repeated_or_only_agent_mentions_another_number(desk, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, second)
    item = listing(c, base)
    assert item["result"]["status"] == "verified" and not item.get("orders")


def test_same_turn_two_orders_and_resolved_gate_remain_pending(desk):
    _, c, doc, base = desk
    flow = receipt_only(custom=False)
    flow["steps"].insert(
        0,
        dict(
            flow["steps"][0],
            id="check",
            kind="condition",
            field="call.resolved",
            op="equals",
            value="true",
            yes="next",
        ),
    )
    publish(c, base, flow, intent=REFUND)
    refund(c, doc, first="订单 A1001 和 B2002 都要退款", second="谢谢")
    item = listing(c, base)
    assert item["result"]["status"] == "waiting" and item["result"]["at"] == "check"
    assert [x["turns"] for x in item["orders"]] == [[1], [1]]


def test_order_proofs_are_independent_idempotent_and_survive_restart(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc)
    original = ok(c.get(path(doc)))["report"]
    url = base + "/work/" + raw["id"]
    assert (
        c.post(url, json=fact("proof", intent=REFUND, value="RF-SHARED")).status_code
        == 409
    )
    assert c.post(url, json=proof(3, "RF-WRONG", "wrong-order")).status_code == 409
    first = proof(1, "REF-001", "proof-one")
    assert ok(c.post(url, json=first)) == ok(c.post(url, json=first)) == {"saved": True}
    assert c.post(url, json=dict(first, order_index=2)).status_code == 409
    assert c.post(url, json=proof(2, "ＲＥＦ-００１", "proof-again")).status_code == 409
    item = listing(c, base)
    assert item["facts"] == {} and item["result"]["status"] == "waiting"
    assert [x["result"]["status"] for x in item["orders"]] == ["verified", "waiting"]
    assert item["orders"][1]["facts"] == {}
    with client_for(
        create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    ) as peer:
        assert listing(peer, base) == item
        ok(peer.post(url, json=proof(2, "REF-002", "proof-two")))
    assert listing(c, base)["result"]["status"] == "verified"
    assert ok(c.get(path(doc)))["report"] == original
    with app.state.connect() as db:
        events = db.execute(
            "SELECT detail FROM events WHERE action='voice.work.record' AND resource=?",
            (raw["id"],),
        ).fetchall()
        assert len(events) == 2 and all("REF-" not in x[0] for x in events)
    body = edit(c, raw)
    body["segments"][0]["text"] = "订单 A1001 申请退款。"
    save(c, raw, body)
    assert c.post(url, json=first).status_code == 409
    assert all(not x["facts"] for x in listing(c, base)["orders"])


def test_parallel_same_receipt_can_be_bound_to_only_one_order(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc)
    url = base + "/work/" + raw["id"]
    with client_for(app) as peer, ThreadPoolExecutor(max_workers=2) as pool:
        tasks = [
            pool.submit(actor.post, url, json=proof(i, "RF-9000", f"parallel-{i}"))
            for i, actor in enumerate((c, peer), 1)
        ]
        assert sorted(task.result().status_code for task in tasks) == [200, 409]
    item = listing(c, base)
    assert item["result"]["status"] == "waiting"
    assert sum(bool(x["facts"]) for x in item["orders"]) == 1
    with client_for(app, "expert1") as expert, client_for(app, "fde", "hl") as other:
        for user, status in ((expert, 403), (other, 404)):
            assert (
                user.post(url, json=proof(1, "OTHER-100", "scope-denied")).status_code
                == status
            )


@pytest.mark.parametrize(
    "second", ["另一单 B2002 也要退款", "订单号是 B2002，也一样。"]
)
def test_elliptical_other_order_does_not_settle_from_call_receipt(desk, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = refund(c, doc, second)
    item = listing(c, base)
    assert item["result"]["status"] == "waiting"
    assert "多笔订单" in item["result"]["reason"]
    if "退款" not in second:
        assert item["turns"] == [1] and not item.get("orders")
        body = edit(c, raw)
        body["segments"][-1]["intent"] = REFUND
        save(c, raw, body)
    assert [entry["turns"] for entry in listing(c, base)["orders"]] == [[1], [2]]


@pytest.mark.parametrize(
    "second",
    ["退款工单号 S9001，处理好了吗？", "退款运单号 SF9001", "退款凭证是 RE2002"],
)
def test_ticket_or_tracking_numbers_are_not_additional_refund_orders(desk, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, second)
    item = listing(c, base)
    assert item["result"]["status"] == "verified" and not item.get("orders")


def test_unassigned_second_order_cannot_be_erased_by_one_manual_proof(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, "订单 B2002 也是。")
    response = c.post(
        base + "/work/" + raw["id"], json=fact("proof", intent=REFUND, value="RF-1001")
    )
    assert response.status_code == 409
    item = listing(c, base)
    assert item["review_turns"] == [2] and item["result"]["status"] == "waiting"
    assert item["facts"] == {} and "标注" in item["result"]["reason"]
