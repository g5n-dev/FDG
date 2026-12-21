"""An interrupted send is not proof of rejection or permission to replay it."""

from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest

from fdg import replay_metrics as metrics
from fdg import replay_notify
from tests import test_replay_delivery_closure as delivery
from tests.test_replay_metric_recipient_closure import trigger
from tests.test_replay_metrics import sub
from tests.test_voice_cycles import ok
from tests.test_voice_quality import edit, save

box = delivery.box


def subscribe(box):
    url = box.base + "/metrics"
    payload = sub(
        channel_id="slot",
        confirm_live=True,
        confirmation_id=delivery.confirmation_ids(box.c, url)["slot"],
    )
    return ok(box.c.post(url, json=payload))["id"]


def history(box):
    return ok(box.c.get(box.base + "/metrics"))


@pytest.mark.parametrize("withdraw", [False, True])
def test_metric_late_acceptance_reconciles_one_original_attempt(
    box, monkeypatch, withdraw
):
    ident = subscribe(box)
    event = trigger(box, "late")
    started, release = Event(), Event()
    original = replay_notify._post

    def delayed(*args):
        original(*args)
        started.set()
        assert release.wait(10)

    monkeypatch.setattr(replay_notify, "_post", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        sender = pool.submit(metrics.deliver_once, box.db)
        try:
            assert started.wait(5)
            assert history(box)["recent"][0]["status"] == "sending"
            with box.db(write=True) as db:
                assert (
                    db.execute(
                        "UPDATE replay_metric_events SET updated='2000' WHERE status='sending' AND id=?",
                        (event["id"],),
                    ).rowcount
                    == 1
                )
            assert metrics.deliver_once(box.db)
            expired = history(box)
            assert not metrics.deliver_once(box.db)
            if withdraw:
                ok(box.c.post(box.base + "/metrics/" + ident + "/delete", json={}))
            box.replace()
            assert (subscribe(box) == ident) is not withdraw
        finally:
            release.set()
        assert sender.result()
    final = history(box)
    assert len(final["recent"]) == 1
    row = final["recent"][0]
    assert row["id"] == event["id"] and row["status"] == "sent"
    assert row["recipient_changed"] and not row["uncertain"]
    assert expired["recent"][0]["uncertain"] and expired["items"][0]["last_uncertain"]
    assert final["items"][0]["events"] == (0 if withdraw else 1)
    assert not final["items"][0]["recipient_changed"]
    assert not metrics.deliver_once(box.db)
    assert [dest for dest, _ in box.posted] == ["first"]


@pytest.mark.parametrize("outcome", ["timeout", "refused", "unknown", "success"])
def test_metric_receipts_preserve_ambiguity_and_original_destination(
    box, monkeypatch, outcome
):
    subscribe(box)
    event = trigger(box, "receipt")
    original = replay_notify._post

    def endpoint(*args):
        if outcome == "refused":
            raise replay_notify._Rejected()
        original(*args)
        if outcome == "timeout":
            raise TimeoutError()
        if outcome == "unknown":
            raise OSError("private-test-value")

    monkeypatch.setattr(replay_notify, "_post", endpoint)
    assert metrics.deliver_once(box.db)
    data = history(box)
    row = data["recent"][0]
    assert row["id"] == event["id"] and row["status"] == (
        "sent" if outcome == "success" else "failed"
    )
    assert row["uncertain"] is (outcome in {"timeout", "unknown"})
    assert data["items"][0]["last_uncertain"] is row["uncertain"]
    assert not row["recipient_changed"] and not data["items"][0]["recipient_changed"]
    assert "private-test-value" not in str(data) and "synthetic-first" not in str(data)
    with box.db(write=True) as db:
        metrics.init(db)
    assert history(box)["recent"][0] == row
    box.replace()
    moved = history(box)
    assert moved["items"][0]["recipient_changed"]
    assert moved["recent"][0]["recipient_changed"]
    assert not metrics.deliver_once(box.db)
    assert len(box.posted) == int(outcome != "refused")


@pytest.mark.parametrize(
    "detail,unknown",
    [
        ("通知请求超时，尚未确认是否送达。", True),
        ("通知请求失败，尚未确认是否送达。", True),
        ("发送结果未知，请先核实接收方。", True),
        ("渠道不可用，请管理员检查配置和文件权限。", False),
    ],
)
def test_legacy_metric_delivery_does_not_invent_a_recipient(box, detail, unknown):
    subscribe(box)
    event = trigger(box, "legacy")
    assert metrics._process(box.db, event)
    with box.db(write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_metric_events SET status='failed',detail=? WHERE id=? AND status='queued'",
                (detail, event["id"]),
            ).rowcount
            == 1
        )
        db.execute("DROP TABLE IF EXISTS replay_metric_receipts")
        metrics.init(db)
        metrics.init(db)
    data = history(box)
    row = data["recent"][0]
    assert row["uncertain"] is unknown and row["recipient_changed"]
    assert data["items"][0]["last_uncertain"] is unknown
    assert not metrics.deliver_once(box.db) and not box.posted


def test_unconfirmed_alert_remains_counted_after_recent_history_rolls_over(
    box, monkeypatch
):
    subscribe(box)
    original = replay_notify._post

    def interrupt_first(*args):
        original(*args)
        if len(box.posted) == 1:
            raise TimeoutError()

    monkeypatch.setattr(replay_notify, "_post", interrupt_first)
    first = trigger(box, "older")
    assert metrics.deliver_once(box.db)
    raw = first["call_id"]
    for _ in range(30):
        call = {"id": raw}
        save(box.c, call, edit(box.c, call))
        assert metrics.deliver_once(box.db)
    data = history(box)
    assert len(box.posted) == 31
    assert len(data["recent"]) == 30 and all(not x["uncertain"] for x in data["recent"])
    assert (
        data["items"][0]["last_status"] == "sent" and data["items"][0]["events"] == 31
    )
    assert data["items"][0]["unconfirmed"] == 1
