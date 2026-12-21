"""Keep one call and one receipt distinct from many customer orders."""

from pathlib import Path

import pytest

from fdg.main import create_app
from tests import test_voice_order_handoff_closure as existing
from tests.support import client_for
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok
from tests.test_voice_order_handoff_closure import REFUND, listing, proof, refund
from tests.test_voice_quality import edit, save, speech
from tests.test_voice_work import fact, publish, receipt_only

desk = existing.desk
LOOP = "不是订单 A1001，是订单 B2002。不是订单 B2002，是订单 A1001，都要退款。"


@pytest.mark.parametrize(
    "text,expected",
    [
        ("十一笔订单都要退款", 11),
        ("１２个订单一起退款", 12),
        ("二十一笔退款", 21),
        ("这九十九单都要退款", 99),
        ("不是十一笔订单，是十二笔订单申请退款", 12),
        ("这11笔订单都要退款，重复说一遍，十一笔订单", 11),
    ],
)
def test_two_digit_quantities_cannot_use_a_whole_call_receipt(desk, text, expected):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    refund(c, doc, first=text, second="谢谢")
    row = listing(c, base)
    assert row["result"]["status"] == "waiting", row
    assert [o["order_index"] for o in row["orders"]] == list(range(1, expected + 1))
    assert all(o["result"]["status"] == "waiting" for o in row["orders"])


@pytest.mark.parametrize(
    "tail",
    [
        "这是第十一单退款",
        "第12笔退款怎么查",
        "不是十一笔订单，只有一笔退款",
        "没有12笔退款。",
        "十一笔订单说错了，还是原来那一单退款",
        "这11元是退款金额",
        "工单号 A1112，退款还没到",
    ],
)
def test_ordinals_retractions_and_amounts_do_not_create_extra_orders(desk, tail):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    refund(c, doc, second=tail)
    row = listing(c, base)
    assert row["result"]["status"] == "verified" and not row.get("orders"), row


@pytest.mark.parametrize(
    "tail", ["一百笔订单都要退款", "1000单要退款", "9" * 120 + "笔退款"]
)
def test_large_spoken_count_requires_review_instead_of_fabricating_slots(desk, tail):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second=tail)
    row = listing(c, base)
    assert row.get("review_turns") == [2] and not row.get("orders"), row
    assert row["result"]["status"] == "waiting" and "数量" in row["result"]["reason"]
    url = base + "/work/" + raw["id"]
    assert (
        c.post(url, json=fact("proof", intent=REFUND, value="PROOF-1")).status_code
        == 409
    )


@pytest.mark.parametrize(
    "tail",
    [
        LOOP,
        "不是订单 A1001，是 B2002。不是订单 A1001，是 C3003 申请退款。",
    ],
)
def test_conflicting_order_corrections_require_review_before_any_proof(desk, tail):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second=tail)
    row = listing(c, base)
    url = base + "/work/" + raw["id"]
    attempt = c.post(url, json=proof(1, "OLD-REF", "ambiguous-order"))
    assert attempt.status_code == 409 and row.get("review_turns") == [2], row
    assert "更正" in row["result"]["reason"] and not row.get("orders")
    assert row["result"]["status"] == "waiting" and row["facts"] == {}
    body = edit(c, raw)
    body["segments"][-1]["text"] = "不是订单 A1001，是订单 B2002 申请退款。"
    save(c, raw, body)
    assert c.post(url, json=proof(1, "OLD-REF", "ambiguous-order")).status_code == 409
    assert listing(c, base)["result"]["status"] == "waiting"
    ok(c.post(url, json=fact("proof", intent=REFUND, value="FRESH-REF", revision=1)))
    assert listing(c, base)["result"]["status"] == "verified"
    with app.state.connect() as db:
        assert not db.execute("SELECT 1 FROM voice_order_work").fetchone()
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 1


def test_eleven_proofs_keep_the_last_one_pending_after_regroup_and_restart(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = call(
        c,
        doc,
        "SPLIT-ELEVEN",
        True,
        receipt="RF-OLD",
        segments=[
            speech(0, 900, "这十"),
            speech(1000, 2100, "一笔订单都要退款"),
            speech(2400, 3000, "好的", "agent"),
        ],
    )
    original = ok(c.get(path(doc)))["report"]
    first = listing(c, base)
    assert (
        len(first.get("orders", [])) == 11 and first["result"]["status"] == "waiting"
    ), first
    body = edit(c, raw)
    for part in body["segments"]:
        part.update(turn=1, intent=REFUND)
    save(c, raw, body)
    url = base + "/work/" + raw["id"]
    for i in range(1, 11):
        data = proof(i, f"LOCAL-{i:02}", f"eleven-proof-{i}", revision=1)
        ok(c.post(url, json=data))
        ok(c.post(url, json=data))
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as peer:
        pending = listing(peer, base)
        assert pending["result"]["status"] == "waiting"
        assert [x["result"]["status"] for x in pending["orders"]] == [
            "verified"
        ] * 10 + ["waiting"]
        assert (
            peer.post(
                url, json=proof(11, "LOCAL-01", "eleven-repeat", revision=1)
            ).status_code
            == 409
        )
        ok(peer.post(url, json=proof(11, "LOCAL-11", "eleven-final", revision=1)))
    assert listing(c, base)["result"]["status"] == "verified"
    assert ok(c.get(path(doc)))["report"] == original
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 11
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record'"
            ).fetchone()[0]
            == 11
        )


def test_repeating_the_same_id_correction_is_not_a_contradiction(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(
        c,
        doc,
        second="不是订单 A1001，是订单 B2002。再说一遍，不是订单 A1001，是订单 B2002 申请退款。",
    )
    row = listing(c, base)
    assert not row.get("review_turns") and not row.get("orders"), row
    ok(
        c.post(
            base + "/work/" + raw["id"],
            json=fact("proof", intent=REFUND, value="NEW-B2002"),
        )
    )
    assert listing(c, base)["result"]["status"] == "verified"


def test_a_second_order_cannot_make_the_superseded_call_receipt_valid(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(
        c,
        doc,
        second="不是订单 A1001，是订单 B2002 申请退款。另一笔订单 C3003 也要退款。",
    )
    row = listing(c, base)
    assert len(row["orders"]) == 2
    url = base + "/work/" + raw["id"]
    for i in (1, 2):
        assert (
            c.post(
                url, json=proof(i, "ｒｆ-ａ１００１", f"old-receipt-{i}")
            ).status_code
            == 409
        )
        ok(c.post(url, json=proof(i, f"FRESH-{i}", f"fresh-receipt-{i}")))
    assert listing(c, base)["result"]["status"] == "verified"


def test_old_multi_order_manual_copy_reopens_on_read_and_retry(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(
        c,
        doc,
        second="不是订单 A1001，是订单 B2002 申请退款。另一笔订单 C3003 也要退款。",
    )
    url = base + "/work/" + raw["id"]
    for i in (1, 2):
        payload = proof(i, f"REAL-{i}", f"original-{i}")
        ok(c.post(url, json=payload))
    assert listing(c, base)["result"]["status"] == "verified"
    with app.state.connect(write=True) as db:
        changed = db.execute(
            "UPDATE voice_order_work SET value='ＲＦ-Ａ１００１' WHERE value='REAL-1'"
        )
        assert changed.rowcount == 1
    row = listing(c, base)
    assert row["result"]["status"] == "waiting" and row["review_turns"], row
    assert c.post(url, json=payload).status_code == 409
