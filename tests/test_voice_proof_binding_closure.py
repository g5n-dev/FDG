"""An explicit order can recur across calls. Its proof cannot close another order."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fdg.main import create_app
from tests import test_voice_order_handoff_closure as existing
from tests.support import client_for
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok, project
from tests.test_voice_order_handoff_closure import REFUND, proof, refund
from tests.test_voice_quality import speech
from tests.test_voice_work import fact, publish, receipt_only, work

desk = existing.desk


def single(c, doc, name, key):
    return call(
        c,
        doc,
        name,
        None,
        segments=[speech(100, 1000, f"订单 {key} 申请退款。")],
    )


def save_proof(c, base, raw, value, operation, index=None, **kwargs):
    args = fact("proof", intent=REFUND, value=value, operation=operation, **kwargs)
    if index:
        args = proof(index, value, operation, **kwargs)
    return c.post(base + "/work/" + raw["id"], json=args)


def status(c, base, raw):
    data = work(c, base, REFUND)
    row = next(r for r in data["items"] if r["id"] == raw["id"])
    return row["result"]["status"]


@pytest.mark.parametrize("single_first", [True, False])
def test_cross_call_proof_belongs_to_the_same_explicit_order_only(desk, single_first):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    same = single(c, doc, "REPEAT", "Ａ１００１")
    other = single(c, doc, "THIRD", "C3003")
    multi = refund(c, doc)
    original = ok(c.get(path(doc)))["report"]
    sequence = [(same, None), (multi, 1)]
    for i, (raw, index) in enumerate(sequence if single_first else reversed(sequence)):
        ok(save_proof(c, base, raw, "RF-9001", f"same-order-{i}", index))
    assert status(c, base, same) == "verified"
    assert status(c, base, multi) == "waiting"
    for attempt in range(2):
        r = save_proof(c, base, other, "ｒｆ-９００１", "third-one")
        assert r.status_code == 409, "A1001 已登记的回执错误地核验了另一通的 C3003"
        assert "其他订单" in r.text and "A1001" not in r.text
        assert status(c, base, other) == "waiting"
    ok(save_proof(c, base, other, "RF-9003", "third-fixed"))
    ok(save_proof(c, base, multi, "RF-9002", "multi-second", 2))
    for raw in (same, other, multi):
        assert status(c, base, raw) == "verified"
    assert ok(c.get(path(doc)))["report"] == original
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record'"
            ).fetchone()[0]
            == 4
        )


def test_different_call_proofs_compete_across_connections_and_survive_restart(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    calls = [single(c, doc, f"ORDER-{i}", key) for i, key in enumerate(["0012", "12"])]
    with client_for(app) as peer, ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [
            pool.submit(save_proof, user, base, calls[i], "REF-Z9", f"race-ref-{i}")
            for i, user in enumerate((c, peer))
        ]
        results = [job.result().status_code for job in jobs]
    assert sorted(results) == [200, 409]
    loser = calls[results.index(409)]
    fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(fresh) as later:
        assert status(later, base, loser) == "waiting"
        assert (
            save_proof(later, base, loser, "ref-z9", "restart-proof").status_code == 409
        )
        ok(save_proof(later, base, loser, "REF-Z10", "restart-corrected"))
        assert all(status(later, base, raw) == "verified" for raw in calls)
        other = project(
            later, name="另一项目", contract_no="VC-02", operation="another-project"
        )
        second = path(other) + "/flows"
        ok(
            later.post(
                second + "/publish",
                json={
                    "intent": REFUND,
                    "previous": 0,
                    "operation": "publish-other-project",
                    "definition": receipt_only(),
                },
            )
        )
        ok(
            save_proof(
                later,
                second,
                single(later, other, "ORDER-3", "B222"),
                "REF-Z9",
                "project-isolated",
            )
        )


def test_order_receipt_does_not_become_reusable_when_flow_is_replaced(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    first = single(c, doc, "ORIGINAL", "A1001")
    multi = refund(c, doc)
    ok(save_proof(c, base, first, "R-REF-09", "original-proof"))
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    r = save_proof(
        c, base, multi, "Ｒ-ＲＥＦ-０９", "flow-duplicate", 2, active_version=2
    )
    assert r.status_code == 409
    ok(save_proof(c, base, multi, "R-REF-09", "flow-first", 1, active_version=2))
    ok(save_proof(c, base, multi, "R-REF-10", "flow-second", 2, active_version=2))
    assert status(c, base, multi) == "verified"


def test_historical_cross_order_proofs_require_review_after_upgrade(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    first = single(c, doc, "OLD-1", "A1001")
    second = refund(c, doc)
    ok(save_proof(c, base, first, "RF-001", "prior-first"))
    ok(save_proof(c, base, second, "RF-002", "prior-second", 2))
    ok(save_proof(c, base, second, "RF-003", "prior-third", 1))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE voice_order_work SET value='ＲＦ-００１' WHERE value='RF-002'"
        )
        db.execute("DROP TABLE IF EXISTS voice_proof_bindings")
    fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(fresh) as later:
        items = work(later, base, REFUND)["items"]
        assert len(items) == 2
        assert all(row["result"]["status"] == "waiting" for row in items)
        assert all(
            row["review_turns"] and "回执" in row["result"]["reason"] for row in items
        )
        assert (
            save_proof(later, base, first, "RF-001", "prior-first").status_code == 409
        )
    with fresh.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 1


@pytest.mark.parametrize(
    "tail",
    [
        "不是订单 A1001，是订单 B2002 要退款。",
        "订单 A1001 说错了，应该是 B2002 申请退款。",
        "刚才订单号报错了，正确的订单号是 B2002，需要退款。",
    ],
)
def test_explicit_number_correction_demands_new_evidence_not_an_extra_order(desk, tail):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = refund(c, doc, second=tail)
    original = ok(c.get(path(doc)))["report"]
    item = existing.listing(c, base)
    assert item["result"]["status"] == "waiting", "改号后原通话级回执仍自动核验通过"
    assert "更正" in item["result"]["reason"] and not item.get("orders")
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    ok(save_proof(c, base, raw, "PROOF-NEW", "corrected-manual", active_version=2))
    assert status(c, base, raw) == "verified"
    assert ok(c.get(path(doc)))["report"] == original
    same = single(c, doc, "CORRECTED", "B2002")
    old = single(c, doc, "OLD", "A1001")
    ok(save_proof(c, base, same, "PROOF-NEW", "corrected-again", active_version=2))
    assert (
        save_proof(
            c, base, old, "PROOF-NEW", "old-receipt", active_version=2
        ).status_code
        == 409
    )


def test_denial_about_a_ticket_or_a_fee_cannot_replace_a_real_second_order(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    refund(c, doc, second="刚才报错了工单号，另一笔订单 B2002 也需要退款。")
    item = existing.listing(c, base)
    assert len(item["orders"]) == 2 and item["result"]["status"] == "waiting"


def test_duplicate_source_proof_requires_local_review_only_for_different_orders(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(custom=False), intent=REFUND)

    def add(key, name):
        return call(
            c,
            doc,
            name,
            True,
            receipt="回执 RF-777",
            segments=[speech(0, 1000, f"订单 {key} 申请退款")],
        )

    first = add("A1001", "first")
    again = add("A1001", "again")
    assert status(c, base, first) == status(c, base, again) == "verified"
    changed = add("B2002", "other")
    original = ok(c.get(path(doc)))["report"]
    assert original["total"] == original["north_star"]["known"] == 3
    for raw in (first, again, changed):
        assert status(c, base, raw) == "waiting", "两通不同订单错误复用原始回执"
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    assert (
        save_proof(
            c, base, changed, "回执 RF-777", "duplicate-old", active_version=2
        ).status_code
        == 409
    )
    ok(
        save_proof(
            c, base, changed, "业务 RF-2002", "independent-proof", active_version=2
        )
    )
    assert status(c, base, changed) == "verified"
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE voice_proof_bindings")
    fresh = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(fresh) as later:
        assert status(later, base, changed) == "verified"
        assert (
            save_proof(
                later,
                base,
                first,
                "回执 RF-777",
                "duplicate-after-restart",
                active_version=2,
            ).status_code
            == 409
        )
        assert ok(later.get(path(doc)))["report"] == original


def test_original_receipt_cannot_be_rebound_manually_to_unrelated_call(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    call(
        c,
        doc,
        "source",
        True,
        receipt="RAW-A1",
        segments=[speech(0, 1000, "订单 A1001 申请退款")],
    )
    later = single(c, doc, "other", "C3003")
    result = save_proof(c, base, later, "ＲＡＷ-Ａ１", "manual-raw")
    assert result.status_code == 409
    ok(save_proof(c, base, later, "RAW-C3", "manual-unique"))
    assert status(c, base, later) == "verified"


def test_proof_binding_upgrade_interruption_retries_without_partial_index(
    desk, monkeypatch
):
    from fdg import voice_orders

    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    for index in (1, 2):
        raw = single(c, doc, f"OLD-{index}", f"A10{index}")
        ok(save_proof(c, base, raw, f"PROOF-{index}", f"old-step-{index}"))
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE voice_proof_bindings")
    original = voice_orders.bind
    touched = []

    def stop(*args, **kwargs):
        touched.append(1)
        if len(touched) == 2:
            raise RuntimeError("synthetic interruption")
        return original(*args, **kwargs)

    path_db = Path(app.state.tmpdir.name) / "test.sqlite3"
    with monkeypatch.context() as scoped:
        scoped.setattr(voice_orders, "bind", stop)
        with pytest.raises(RuntimeError, match="synthetic interruption"):
            create_app(path_db, testing=True)
    assert len(touched) == 2
    with app.state.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='voice_proof_bindings'"
        ).fetchone()
    for _ in range(2):
        fresh = create_app(path_db, testing=True)
        with fresh.state.connect() as db:
            assert (
                db.execute("SELECT count(*) FROM voice_proof_bindings").fetchone()[0]
                == 2
            )
