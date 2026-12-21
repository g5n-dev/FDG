"""An FDE grant cannot revive work queued under a previous membership."""

from contextlib import closing
from hashlib import sha256
from pathlib import Path

import pytest

from fdg import replay_metrics as metrics
from fdg.main import create_app
from tests.support import client_for
from tests.test_metric_receipt_recovery import box as delivery_box, subscribe
from tests.test_metric_scope_closure import (
    scope as scope_fixture,
    events,
    setup_crossing,
)
from tests.test_replay_metric_recipient_closure import trigger
from tests.test_replay_metrics import drain
from tests.test_summary_role import REDUCE, RESTORE, SCOPE
from tests.test_voice_cycles import call, ok
from tests.test_voice_quality import edit, save

box = delivery_box
scope = scope_fixture


def suspend(admin, remove):
    if remove:
        ok(admin.delete("/api/members/fde"))
    else:
        ok(admin.post(SCOPE, json=REDUCE))


def restore(admin, remove):
    if remove:
        ok(
            admin.post(
                "/api/members",
                json={"username": "fde", "existing": True, "role": "fde"},
            )
        )
    else:
        ok(admin.post(SCOPE, json=RESTORE))


@pytest.mark.parametrize("remove", [False, True], ids=["summary", "removed"])
@pytest.mark.parametrize("queued", [False, True], ids=["unevaluated", "queued"])
def test_regaining_metric_access_does_not_send_withdrawn_alerts(box, remove, queued):
    sid = subscribe(box)
    old = trigger(box, "prior")
    if queued:
        assert metrics._process(box.db, old)
    with closing(client_for(box.c.app, "admin")) as admin:
        suspend(admin, remove)
        assert box.c.get(box.base + "/metrics").status_code == 401
        restore(admin, remove)
    app = create_app(Path(box.c.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with closing(client_for(app)) as owner:
        # The worker was offline for the entire transition.
        metrics.deliver_once(app.state.connect)
        assert box.posted == []
        with app.state.connect() as db:
            row = db.execute(
                "SELECT * FROM replay_metric_events WHERE id=?", (old["id"],)
            ).fetchone()
            assert row["status"] == "cancelled" and "未发送" in row["detail"]
            assert (row["value"] is not None) == queued
            assert not db.execute("SELECT 1 FROM replay_metric_receipts").fetchone()
        latest = ok(owner.get(box.base + "/metrics"))
        assert latest["items"][0]["events"] == int(queued)
        assert latest["items"][0]["id"] == sid
        if queued:
            assert latest["recent"][0]["status"] == "cancelled"
        raw = call(owner, box.contract, "fresh")
        save(owner, raw, edit(owner, raw))
        assert metrics.deliver_once(app.state.connect)
        assert not metrics.deliver_once(app.state.connect)
        sent = ok(owner.get(box.base + "/metrics"))["recent"][0]
        assert sent["call_id"] == raw["id"] and sent["status"] == "sent"
        assert box.posted == [
            ("first", sha256(("jc\0slot\0" + sent["id"]).encode()).hexdigest())
        ]


@pytest.mark.parametrize("remove", [False, True])
def test_metric_subscriber_absent_during_another_fdes_import(scope, remove):
    open_contract, sent = scope
    jc, hl = open_contract(), open_contract("hl")
    setup_crossing(jc)
    setup_crossing(hl)
    saved = events(jc)
    assert len(saved) == 6
    with closing(client_for(jc.c.app, "admin")) as admin:
        with jc.connect(write=True) as db:
            db.execute(
                "UPDATE memberships SET role='fde' WHERE tenant='jc' AND user_id='expert1'"
            )
        with closing(client_for(jc.c.app, "expert1")) as editor:
            suspend(admin, remove)
            raw = call(editor, jc.contract, "while-absent", False)
            save(editor, raw, edit(editor, raw))
            restore(admin, remove)
    drain(jc)
    assert len(sent) == 3 and set(sent) == {
        ("hl", r["id"]) for r in saved if r["tenant"] == "hl"
    }
    assert not [r for r in events(jc) if r["call_id"] == raw["id"]]
    assert all(r["status"] == "cancelled" for r in events(jc) if r["tenant"] == "jc")


def test_revocation_during_metric_evaluation_never_requeues(box, monkeypatch):
    subscribe(box)
    event = trigger(box, "before-evaluation")
    evaluate = metrics._evaluate
    with closing(client_for(box.c.app, "admin")) as admin:

        def evaluate_then_revoke(db, source, batch):
            matches = evaluate(db, source, batch)
            assert source["id"] in matches
            suspend(admin, False)
            restore(admin, False)
            return matches

        monkeypatch.setattr(metrics, "_evaluate", evaluate_then_revoke)
        assert metrics.deliver_once(box.db)
        assert not metrics.deliver_once(box.db)
    assert not box.posted
    with box.db() as db:
        assert (
            db.execute(
                "SELECT status FROM replay_metric_events WHERE id=?", (event["id"],)
            ).fetchone()[0]
            == "cancelled"
        )


def test_preexisting_queue_on_open_while_owner_is_summary_only(box):
    subscribe(box)
    old = trigger(box, "legacy")
    assert metrics._process(box.db, old)
    with box.db(write=True) as db:
        db.execute("DROP TRIGGER IF EXISTS replay_metric_member_changed")
    with closing(client_for(box.c.app, "admin")) as admin:
        suspend(admin, False)
        with box.db() as db:
            assert (
                db.execute("SELECT status FROM replay_metric_events").fetchone()[0]
                == "queued"
            )
        app = create_app(
            Path(box.c.app.state.tmpdir.name) / "test.sqlite3", testing=True
        )
        restore(admin, False)
    assert not metrics.deliver_once(app.state.connect)
    assert not box.posted
    with box.db() as db:
        assert (
            db.execute("SELECT status FROM replay_metric_events").fetchone()[0]
            == "cancelled"
        )


def test_deactivated_metric_owner_cannot_revive_an_earlier_alert(box):
    subscribe(box)
    event = trigger(box, "before-deactivation")
    assert metrics._process(box.db, event)
    with box.db(write=True) as db:
        db.execute("UPDATE users SET active=0 WHERE id='fde'")
    with box.db(write=True) as db:
        db.execute("UPDATE users SET active=1 WHERE id='fde'")
    metrics.deliver_once(box.db)
    assert box.posted == []
    with box.db() as db:
        assert (
            db.execute("SELECT status FROM replay_metric_events").fetchone()[0]
            == "cancelled"
        )
