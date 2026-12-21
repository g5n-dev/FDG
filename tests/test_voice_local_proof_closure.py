"""A position in one call is not evidence of the order in another."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fdg.main import create_app
from tests import test_voice_order_handoff_closure as existing
from tests.support import client_for
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok
from tests.test_voice_order_handoff_closure import REFUND
from tests.test_voice_proof_binding_closure import save_proof, status
from tests.test_voice_quality import speech
from tests.test_voice_recording_scope import AUDIO
from tests.test_voice_work import publish, receipt_only, work

desk = existing.desk

PROOF = "RF-SAME-81"
ALIAS = "ｒｆ-ｓａｍｅ-８１"
SINGLE = "这笔订单申请退款"
DOUBLE = "这两笔订单都要退款"
NUMBERED = "订单 A1001 申请退款"


def add(c, doc, name, text=SINGLE, source="", audio=False):
    return call(
        c,
        doc,
        name,
        True if source else None,
        receipt=source,
        segments=[speech(0, 1000, text)],
        **(AUDIO if audio else {}),
    )


@pytest.mark.parametrize(
    "a,b,first,other",
    [
        (SINGLE, SINGLE, None, None),
        (SINGLE, NUMBERED, None, None),
        (NUMBERED, SINGLE, None, None),
        (DOUBLE, DOUBLE, 2, 2),
        (DOUBLE, DOUBLE, 1, 2),
        (DOUBLE, NUMBERED, 1, None),
        (NUMBERED, DOUBLE, None, 2),
    ],
)
def test_unidentified_proof_cannot_verify_another_call_or_position(
    desk, a, b, first, other
):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    x = add(c, doc, "original", a)
    y = add(c, doc, "different", b)
    before = ok(c.get(path(doc)))["report"]
    for _ in range(2):
        ok(save_proof(c, base, x, PROOF, "first-registration", first))
    denied = save_proof(c, base, y, ALIAS, "second-registration", other)
    assert denied.status_code == 409, "未核对订单身份即复用另一通电话的凭证"
    assert (
        "其他订单" in denied.text
        and x["id"] not in denied.text
        and PROOF not in denied.text
    )
    assert status(c, base, y) == "waiting"
    ok(save_proof(c, base, y, "RF-OTHER", "second-registration", other))
    assert ok(c.get(path(doc)))["report"] == before
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record'"
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize(
    "a,b",
    [
        (SINGLE, SINGLE),
        (NUMBERED, SINGLE),
        (SINGLE, NUMBERED),
        ("请帮我退款", "退款还没到账"),
    ],
)
def test_unidentified_imported_receipt_conflicts_survive_restart(desk, a, b):
    app, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    first = add(c, doc, "inbound", a, PROOF)
    assert status(c, base, first) == "verified"
    second = add(c, doc, "later", b, ALIAS)
    before = ok(c.get(path(doc)))["report"]
    assert before["total"] == before["north_star"]["known"] == 2
    assert [status(c, base, row) for row in [first, second]] == ["waiting"] * 2
    fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(fresh) as peer:
        assert [status(peer, base, row) for row in [first, second]] == ["waiting"] * 2
        publish(peer, base, receipt_only(), previous=1, intent=REFUND)
        assert (
            save_proof(
                peer, base, first, PROOF, "again-first", active_version=2
            ).status_code
            == 409
        )
        for i, row in enumerate([first, second]):
            ok(
                save_proof(
                    peer,
                    base,
                    row,
                    f"RF-REVIEW-{i}",
                    f"independent-{i}",
                    active_version=2,
                )
            )
            assert status(peer, base, row) == "verified"
        assert ok(peer.get(path(doc)))["report"] == before


def test_unidentified_audio_copies_cannot_share_a_manual_order_position(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    first, second = [add(c, doc, n, DOUBLE, audio=True) for n in ("first", "copy")]
    ok(save_proof(c, base, first, PROOF, "original-second", 2))
    assert save_proof(c, base, second, ALIAS, "copy-second", 2).status_code == 409
    assert all(
        o["facts"] == {}
        for r in work(c, base, REFUND)["items"]
        if r["id"] == second["id"]
        for o in r["orders"]
    )


def test_unnumbered_concurrent_claims_have_one_winner_even_after_flow_change(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    rows = [add(c, doc, n) for n in ("first", "second")]
    other = client_for(app)
    with ThreadPoolExecutor(2) as pool:
        replies = list(
            pool.map(
                lambda i: save_proof(
                    [c, other][i], base, rows[i], PROOF, f"parallel-proof-{i}"
                ),
                range(2),
            )
        )
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner = next(i for i, r in enumerate(replies) if r.status_code == 200)
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    assert (
        save_proof(
            c, base, rows[1 - winner], ALIAS, "wrong-again", active_version=2
        ).status_code
        == 409
    )
    ok(save_proof(c, base, rows[winner], PROOF, "same-owner", active_version=2))


def test_late_unidentified_source_invalidates_a_previous_manual_receipt(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    row = add(c, doc, "manual", DOUBLE)
    ok(save_proof(c, base, row, PROOF, "manual-first", 1))
    ok(save_proof(c, base, row, "RF-INDEPENDENT", "manual-other", 2))
    assert status(c, base, row) == "verified"
    add(c, doc, "new-source", SINGLE, ALIAS)
    assert status(c, base, row) == "waiting"
    assert save_proof(c, base, row, PROOF, "manual-first", 1).status_code == 409


def test_unidentified_v2_receipts_are_reindexed_atomically_with_original_audit(
    desk, monkeypatch
):
    from fdg import voice_orders

    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    rows = [add(c, doc, n) for n in ("prior-a", "prior-b")]
    for i, r in enumerate(rows):
        ok(save_proof(c, base, r, f"RF-V2-{i}", f"legacy-register-{i}"))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_work SET value='RF-V2-0' WHERE value='RF-V2-1'")
        db.execute("DROP TABLE voice_proof_bindings")
        db.execute("""CREATE TABLE voice_proof_bindings(tenant TEXT NOT NULL,project_id TEXT NOT NULL,
        proof TEXT NOT NULL,owner TEXT NOT NULL,parser_version INTEGER NOT NULL,
        PRIMARY KEY(tenant,project_id,proof,owner)) WITHOUT ROWID""")
    original = voice_orders.bind
    touched = []

    def fail(*args, **kwargs):
        touched.append(args[3]["id"])
        if len(touched) == 2:
            raise RuntimeError("synthetic interruption")
        return original(*args, **kwargs)

    database = Path(app.state.tmpdir.name) / "test.sqlite3"
    with monkeypatch.context() as patch:
        patch.setattr(voice_orders, "bind", fail)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            create_app(database, testing=True)
    assert set(touched) == {r["id"] for r in rows}
    with app.state.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM voice_proof_bindings").fetchone()[0] == 0
        )
        assert (
            len(db.execute("PRAGMA table_info(voice_proof_bindings)").fetchall()) == 5
        )
    for _ in range(2):
        fresh = create_app(database, testing=True)
        with client_for(fresh) as client:
            assert [status(client, base, r) for r in rows] == ["waiting", "waiting"]
            assert (
                save_proof(
                    client, base, rows[0], "RF-V2-0", "legacy-register-0"
                ).status_code
                == 409
            )
        with fresh.state.connect() as db:
            assert (
                db.execute("SELECT count(*) FROM voice_proof_bindings").fetchone()[0]
                == 2
            )
            assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 2
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='voice.work.record'"
                ).fetchone()[0]
                == 2
            )


@pytest.mark.parametrize("split", [True, False])
def test_unidentified_payment_fragments_only_join_within_customer_speech(desk, split):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    parts = [speech(0, 1000, "我要退")]
    if not split:
        parts.append(speech(1050, 1200, "收到", "agent"))
    parts.append(speech(1300, 2100, "款"))
    call(c, doc, "pieces", True, receipt=PROOF, segments=parts)
    second = add(c, doc, "elsewhere", NUMBERED)
    result = save_proof(c, base, second, ALIAS, "claim-fragments")
    assert result.status_code == (409 if split else 200)
