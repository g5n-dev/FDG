"""A transcriber can split an order inside the number, even across three fragments."""

from pathlib import Path

import pytest

from fdg.main import create_app
from tests import test_voice_order_handoff_closure as existing
from tests.support import client_for
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok
from tests.test_voice_order_handoff_closure import REFUND, listing
from tests.test_voice_proof_binding_closure import save_proof, single, status
from tests.test_voice_quality import edit, save, speech
from tests.test_voice_work import publish, receipt_only

desk = existing.desk


def transcript(*parts):
    return [
        speech(i * 500, i * 500 + 430, part or "收到", "customer" if part else "agent")
        for i, part in enumerate(parts)
    ]


def imported(c, doc, *parts, name="SPLIT-REFUND", receipt="ONE-RECEIPT"):
    return call(c, doc, name, True, segments=transcript(*parts), receipt=receipt)


@pytest.mark.parametrize(
    "first,second",
    [
        (("订单 A10", "01 申请退款"), ("订单 A10", "02 也要退款")),
        (("订单 A10", "01 申请退款"), ("订单 Ａ１０", "０２ 也要退款")),
        (("订单号幺零零一申请退款",), ("订单号一零零二也要退款",)),
        (("订单 A10", "零一 申请退款"), ("订单 A10", "零二 也要退款")),
        (("订单号幺零", "01 申请退款"), ("订单号一零", "02 也要退款")),
        (("订", "单号 A1", "001 申请退款"), ("订单号 A1", "00", "2 申请退款")),
    ],
)
def test_distinct_spoken_or_split_suffix_needs_two_receipts(desk, first, second):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    raw = imported(c, doc, *first, None, *second)
    report = ok(c.get(path(doc)))["report"]
    start = listing(c, base)
    assert start["result"]["status"] == "waiting", start
    assert [r["turns"] for r in start["orders"]] == [
        [len(first)],
        [len(first) + len(second)],
    ]
    assert not any(number in str(start) for number in ["1001", "1002", "幺零零一"])
    revised = edit(c, raw)
    for p in revised["segments"]:
        p.update(turn=1, intent=REFUND)
    save(c, raw, revised)
    row = listing(c, base)
    assert [r["turns"] for r in row["orders"]] == [[1], [1]]
    assert row["result"]["status"] == "waiting"
    assert ok(c.get(path(doc)))["report"] == report


@pytest.mark.parametrize(
    "parts",
    [
        ("订单 A10", "01 退款", None, "订单 A1001 再次申请退款"),
        ("订单号幺零零一申请退款", None, "订单 1001 还要多久退款"),
        ("订单 1001 退款", None, "订单一笔退款金额 2002 元"),
        ("订单 1001 退款", None, "工单号一零零二，退款多久"),
        ("订单 1001 退款", None, "订单 1001", "200 元退款"),
        ("订单 A1001 退款", None, "订单 A1001一共申请两次退款"),
        ("订单 1001 退款", None, "订单二零二六年五月申请退款"),
        ("订单 1001 退款", None, "订单一二三四十元能退款吗"),
        ("订单 1001 退款", None, "订单一共两天能退款吗"),
    ],
)
def test_fragment_controls_do_not_create_a_phantom_order(desk, parts):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    imported(c, doc, *parts)
    row = listing(c, base)
    assert row["result"]["status"] == "verified" and not row.get("orders"), row


def test_three_part_correction_retires_the_original_proof(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    raw = imported(
        c,
        doc,
        "订单 A1001 申请退款",
        None,
        "不是订单 A10",
        "01，应该",
        "是 B2002 申请退款",
    )
    row = listing(c, base)
    assert row["result"]["status"] == "waiting" and "更正" in row["result"]["reason"], (
        row
    )
    assert not row.get("orders") and not row.get("review_turns")
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    assert (
        save_proof(
            c, base, raw, "ONE-RECEIPT", "copy-source", active_version=2
        ).status_code
        == 409
    )
    ok(save_proof(c, base, raw, "NEW-RECEIPT", "independent", active_version=2))
    assert status(c, base, raw) == "verified"
    assert (
        save_proof(
            c,
            base,
            single(c, doc, "OLD", "A1001"),
            "NEW-RECEIPT",
            "wrong-id",
            active_version=2,
        ).status_code
        == 409
    )


def test_split_id_binding_survives_restart_and_keeps_leading_zeros(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    a = imported(c, doc, "订单号 00", "12 申请退款", receipt="REF-ORIGINAL")
    b = imported(c, doc, "订单号 00", "13 申请退款", name="SECOND", receipt="REF-OTHER")
    ok(save_proof(c, base, a, "REF-NEW", "initial-ref"))
    fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(fresh) as later:
        assert save_proof(later, base, b, "REF-NEW", "other-call").status_code == 409
        assert (
            save_proof(later, base, b, "REF-ORIGINAL", "wrong-source").status_code
            == 409
        )
        assert (
            save_proof(
                later, base, single(later, doc, "SHORT", "12"), "REF-NEW", "wrong-short"
            ).status_code
            == 409
        )
        same = single(later, doc, "RETURN", "零零幺二")
        ok(save_proof(later, base, same, "REF-NEW", "same-order"))
        ok(save_proof(later, base, b, "REF-SECOND", "other-new"))
        assert all(status(later, base, r) == "verified" for r in [a, b, same])


def test_pre_split_index_rechecks_original_receipts_on_upgrade(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    calls = [
        imported(c, doc, f"订单号{key}要退款", name=f"VOICE-{i}")
        for i, key in enumerate(["幺零零一", "一零零二"])
    ]
    original = ok(c.get(path(doc)))["report"]
    # Before spoken IDs were recognised, neither call had a binding.
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE voice_proof_bindings")
        db.execute("""CREATE TABLE voice_proof_bindings(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL,proof TEXT NOT NULL, owner TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,proof,owner)) WITHOUT ROWID""")
    for _ in range(2):
        fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
        with client_for(fresh) as peer:
            assert [status(peer, base, r) for r in calls] == ["waiting", "waiting"]
            assert ok(peer.get(path(doc)))["report"] == original
        with fresh.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM voice_proof_bindings WHERE tenant='jc' AND project_id=?",
                    (doc["project_id"],),
                ).fetchone()[0]
                == 2
            )
