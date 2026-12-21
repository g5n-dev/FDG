"""Every metric alert must honor the originally confirmed recipient."""

import pytest

from fdg import replay_metrics as metrics
from tests import test_replay_delivery_closure
from tests.test_replay_metrics import sub
from tests.test_voice_cycles import call, ok
from tests.test_voice_quality import edit, save

box = test_replay_delivery_closure.box


def trigger(b, name):
    raw = call(b.c, b.contract, name)
    save(b.c, raw, edit(b.c, raw))
    with b.db() as db:
        event = db.execute(
            "SELECT * FROM replay_metric_events WHERE status='pending'"
        ).fetchone()
    assert event
    return event


@pytest.mark.parametrize("state", ["pending", "queued", "missing"])
def test_metric_alert_never_follows_a_replaced_target(box, state):
    url = box.base + "/metrics"
    body = sub(
        channel_id="slot",
        confirm_live=True,
        confirmation_id=test_replay_delivery_closure.confirmation_ids(box.c, url)[
            "slot"
        ],
    )
    sid = ok(box.c.post(url, json=body))["id"]
    event = trigger(box, "before")
    if state == "queued":
        metrics._process(box.db, event)
        assert ok(box.c.get(url))["recent"][0]["status"] == "queued"
    if state == "missing":
        with box.db(write=True) as db:
            db.execute("DELETE FROM replay_recipients WHERE ref=?", (sid,))
    else:
        box.replace()
    assert metrics.deliver_once(box.db)
    assert box.posted == []
    first = ok(box.c.get(url))["recent"][0]
    assert first["status"] == "failed" and "未发送" in first["detail"]
    assert not metrics.deliver_once(box.db)
    assert box.c.post(url, json=sub(channel_id="slot")).status_code == 409
    body["confirmation_id"] = test_replay_delivery_closure.confirmation_ids(box.c, url)[
        "slot"
    ]
    assert ok(box.c.post(url, json=body))["id"] == sid
    trigger(box, "after")
    assert metrics.deliver_once(box.db)
    assert [dest for dest, _ in box.posted] == [
        "first" if state == "missing" else "second"
    ]
    assert ok(box.c.get(url))["items"][0]["events"] == 2
    assert not metrics.deliver_once(box.db)


@pytest.mark.parametrize("stage", ["pending", "queued"])
def test_metric_reconfirmation_does_not_redirect_old_work(box, stage):
    url = box.base + "/metrics"
    body = sub(
        channel_id="slot",
        confirm_live=True,
        confirmation_id=test_replay_delivery_closure.confirmation_ids(box.c, url)[
            "slot"
        ],
    )
    sid = ok(box.c.post(url, json=body))["id"]
    event = trigger(box, "old")
    if stage == "queued":
        metrics._process(box.db, event)
    assert ok(box.c.post(url, json=body))["id"] == sid
    with box.db() as db:
        assert (
            db.execute(
                "SELECT status FROM replay_metric_events WHERE id=?", (event["id"],)
            ).fetchone()[0]
            == stage
        )
    box.replace()
    assert box.c.post(url, json=body).status_code == 409
    body["confirmation_id"] = test_replay_delivery_closure.confirmation_ids(box.c, url)[
        "slot"
    ]
    assert ok(box.c.post(url, json=body))["id"] == sid
    assert not metrics.deliver_once(box.db)
    assert not box.posted
    if stage == "queued":
        assert ok(box.c.get(url))["recent"][0]["status"] == "cancelled"
    trigger(box, "current")
    assert metrics.deliver_once(box.db)
    assert [dest for dest, _ in box.posted] == ["second"]
    ok(box.c.post(f"{url}/{sid}/delete", json={}))
    with box.db() as db:
        assert not db.execute(
            "SELECT 1 FROM replay_recipients WHERE ref=?", (sid,)
        ).fetchone()
