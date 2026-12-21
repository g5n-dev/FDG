"""A corrected order needs its own evidence even after successive corrections."""

from pathlib import Path

import pytest

from fdg.main import create_app
from tests import test_voice_order_handoff_closure as prior
from tests.support import client_for
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok
from tests.test_voice_order_handoff_closure import REFUND, listing, refund
from tests.test_voice_proof_binding_closure import save_proof, single, status
from tests.test_voice_quality import speech
from tests.test_voice_work import publish, receipt_only

desk = prior.desk
CHAIN = "订单号报错了，应该是 B2002。订单号记错了，应该是 C3003 申请退款。"


@pytest.mark.parametrize(
    "tail",
    [
        CHAIN,
        "不是订单 A1001，是订单 B2002。不是订单 B2002，是订单 C3003 申请退款。",
        "订单 A1001 说错了，应该是 B2002。订单 B2002 报错了，应该是 C3003 申请退款。",
    ],
)
def test_repeated_correction_is_one_unverified_order_and_binds_the_last_id(desk, tail):
    app, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    raw = refund(c, doc, second=tail)
    original = ok(c.get(path(doc)))["report"]
    row = listing(c, base)
    assert row["result"]["status"] == "waiting", row
    assert "更正" in row["result"]["reason"] and not row.get("orders"), row
    assert not any(x in str(row) for x in ("A1001", "B2002", "C3003"))
    publish(c, base, receipt_only(), previous=1, intent=REFUND)
    fresh = "PROOF-3003"

    def record(client, item, key):
        return save_proof(client, base, item, fresh, key, active_version=2)

    ok(record(c, raw, "corrected-order"))
    ok(record(c, raw, "corrected-order"))
    assert status(c, base, raw) == "verified"
    assert ok(c.get(path(doc)))["report"] == original
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as other:
        for key in ("A1001", "B2002"):
            old = single(other, doc, "OLD-" + key, key)
            assert record(other, old, "invalid-" + key).status_code == 409
        ok(record(other, single(other, doc, "FINAL", "C3003"), "valid-final"))
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record'"
            ).fetchone()[0]
            == 2
        )


def test_separate_correction_turns_must_not_reuse_the_whole_call_receipt(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    call(
        c,
        doc,
        "SPOKEN",
        True,
        receipt="RF-A1001",
        segments=[
            speech(0, 500, "订单 A1001 要退款"),
            speech(550, 750, "好的", "agent"),
            speech(900, 1300, "订单号报错了，应该是 B2002"),
            speech(1400, 1750, "好的", "agent"),
            speech(1900, 2300, "订单号说错了，应该是 C3003"),
        ],
    )
    row = listing(c, base)
    assert row["result"]["status"] == "waiting" and "更正" in row["result"]["reason"], (
        row
    )


def test_explicit_extra_order_after_corrections_cannot_disappear(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(False), intent=REFUND)
    refund(c, doc, second=CHAIN + "另一笔订单 D4004 也申请退款。")
    row = listing(c, base)
    assert row["result"]["status"] == "waiting"
    assert len(row["orders"]) >= 2


def test_receipt_replay_after_switch_to_conversation_only_needs_authority_again(desk):
    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = single(c, doc, "ORIGINAL", "A1001")

    def submit(op):
        return save_proof(c, base, raw, "PROOF-A1001", op)

    ok(submit("correction-replay"))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    row = listing(c, base)
    assert row["result"]["status"] == "waiting" and "PROOF-A1001" not in str(row)
    assert submit("correction-newop").status_code == 403
    assert submit("correction-replay").status_code == 403
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    ok(submit("correction-replay"))
    assert status(c, base, raw) == "verified"
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 1


def test_corrected_order_cannot_be_validated_by_copying_original_call_proof(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second=CHAIN)
    assert save_proof(c, base, raw, "ｒｆ-ａ１００１", "copy-old").status_code == 409
    assert status(c, base, raw) == "waiting"
    ok(save_proof(c, base, raw, "PROOF-C3003", "independent"))
    assert status(c, base, raw) == "verified"


def test_old_single_fact_cannot_migrate_to_a_different_order_silently(desk):
    from fdg.core import digest
    from tests.test_voice_quality import edit, save

    app, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second=CHAIN)
    ok(save_proof(c, base, raw, "RF-OLD", "pre-fix-proof"))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE voice_proof_bindings SET owner=? WHERE proof=?",
            (digest("A1001"), digest("rf-old")),
        )
    row = listing(c, base)
    assert row["result"]["status"] == "waiting" and row["review_turns"]
    assert save_proof(c, base, raw, "RF-OLD", "pre-fix-proof").status_code == 409
    body = edit(c, raw)
    body["segments"][-1]["intent"] = REFUND
    save(c, raw, body)
    ok(save_proof(c, base, raw, "RF-LATEST", "post-fix-proof", revision=1))
    assert status(c, base, raw) == "verified"


def change_scope(app, mode):
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))


@pytest.mark.parametrize(
    "surface", ["overview", "calls", "intent-breakdown", "cycles", "replay", "close"]
)
def test_contract_results_follow_current_scope_and_restore_without_rescoring(
    desk, surface
):
    from tests.test_voice_cycles import close, cycles, proposal

    app, c, doc, _ = desk
    call(c, doc, "BASELINE", False, receipt="RF-BASELINE")
    body = proposal(min_new_calls=1)
    cycle = ok(c.post(cycles(doc), json=body))
    call(c, doc, "OBSERVATION", True, receipt="RF-OBSERVATION")
    before = ok(c.get(cycles(doc)))["items"][0]
    assert before["status"] == "pass" and before["baseline"]["verdict"] == "fail"
    original = ok(c.get(path(doc)))["report"]
    change_scope(app, "io")
    if surface == "overview":
        report = ok(c.get(path(doc)))["report"]
        assert report["verdict"] == "unknown" and report["north_star"]["known"] == 0
        assert report["total"] == 2 and report["north_star"]["value"] is None
    elif surface == "calls":
        rows = ok(c.get(path(doc) + "/calls"))["items"]
        assert len(rows) == 2 and all(
            r["resolved"] is None and r["signal"] == "unknown" for r in rows
        )
        assert ok(c.get(path(doc) + "/calls?scope=miss"))["total"] == 0
        assert ok(c.get(path(doc) + "/calls?scope=unknown"))["total"] == 2
    elif surface == "intent-breakdown":
        rows = ok(c.get(path(doc) + "/intent-breakdown"))["items"]
        assert rows and all(r["unknown"] == r["total"] and r["miss"] == 0 for r in rows)
    elif surface == "cycles":
        row = ok(c.get(cycles(doc)))["items"][0]
        assert row["restricted"] and row["status"] == "unknown"
        assert row["baseline"] is None and row["observation"] is None
    elif surface == "replay":
        assert c.post(cycles(doc), json=body).status_code == 403
    else:
        assert c.post(close(cycle)).status_code == 403
    change_scope(app, "full")
    assert ok(c.get(cycles(doc)))["items"] == [before]
    assert ok(c.get(path(doc)))["report"] == original
    assert not ok(c.post(close(cycle)))["active"]


def test_io_keeps_observable_goals_but_restricts_contract_with_business_guard(desk):
    from tests.test_voice_cycles import close, cycles, project, proposal

    app, c, _, _ = desk
    for index, guards in enumerate([[], [{"key": "resolution_rate", "threshold": 60}]]):
        doc = project(
            c,
            name=f"对照{index}",
            contract_no=f"VC-C{index}",
            operation=f"scope-contract-{index}",
            north_star={"key": "transfer_rate", "threshold": 30},
            guards=guards,
        )
        call(c, doc, "guard-case", True, receipt="RF-GUARD")
        change_scope(app, "io")
        original = ok(c.get(path(doc)))["report"]
        assert original["north_star"]["status"] == "pass"
        started = c.post(cycles(doc), json=proposal(operation=f"start-cycle-{index}"))
        if guards:
            assert (
                original["verdict"] == "unknown"
                and original["guards"][0]["status"] == "unknown"
            )
            assert started.status_code == 403 and ok(c.get(cycles(doc)))["items"] == []
        else:
            assert original["verdict"] == "pass"
            assert not ok(c.post(close(ok(started))))["restricted"]
        change_scope(app, "full")


def test_explicit_addition_is_not_counted_with_two_superseded_ids(desk):
    _, c, doc, base = desk
    publish(c, base, receipt_only(), intent=REFUND)
    raw = refund(c, doc, second=CHAIN + "另一笔订单 D4004 也申请退款。")
    assert len(listing(c, base)["orders"]) == 2
    ok(save_proof(c, base, raw, "NEW-C3003", "changed-first", 1))
    assert status(c, base, raw) == "waiting"
    ok(save_proof(c, base, raw, "NEW-D4004", "changed-second", 2))
    assert status(c, base, raw) == "verified"
    for i, key in enumerate(["C3003", "D4004"]):
        same = single(c, doc, "REVISIT-" + key, key)
        ok(save_proof(c, base, same, "NEW-" + key, f"verified-order-{i}"))
