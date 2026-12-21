"""A delayed acknowledgement must be reconciled before a retry leaves the queue."""

from contextlib import closing
from functools import partial
from multiprocessing import get_context
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from fdg import replay_engine as engine, replay_notify as notify
from fdg.core import connect
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_delivery_closure import box as recipient_box
from tests.test_schedule_recovery_closure import expire, first, post, scheduled
from tests.test_voice_cycles import ok

box = recipient_box


def _sender(path, channel, accepted, release, outcome):
    """Independent sender holding only its own in-memory mock transport."""

    def blocked(*args, **kwargs):
        raise AssertionError("external transport disabled")

    def receive(_channel, _message, _key):
        assert channel == _channel
        accepted.set()
        assert release.wait(20)
        if outcome == "rejected":
            raise notify._Rejected

    with (
        patch("socket.socket.connect", blocked),
        patch("socket.getaddrinfo", blocked),
        patch.object(
            notify, "_live", lambda tenant: {"slot": channel} if tenant == "jc" else {}
        ),
        patch.object(notify, "_post", receive),
        patch.object(notify, "_email", blocked),
    ):
        assert engine.deliver_once(partial(connect, path))


@pytest.mark.parametrize(
    "outcome", ["accepted", "rejected", "new_destination", "earlier_attempt"]
)
def test_sender_restart_rechecks_late_ack_before_dispatching_reviewed_retry(
    box, outcome
):
    url, _, original = scheduled(box)
    path = Path(box.c.app.state.tmpdir.name) / "test.sqlite3"
    ctx = get_context("spawn")
    accepted, release = ctx.Event(), ctx.Event()
    sender = ctx.Process(
        target=_sender,
        args=(path, notify._live("jc")["slot"], accepted, release, outcome),
    )
    sender.start()
    try:
        assert accepted.wait(8), "original mock transport did not run"
        assert first(box, url)["status"] == "sending"
        app = create_app(path, testing=True)
        with closing(client_for(app)) as client:
            resumed = SimpleNamespace(c=client, base=box.base, db=app.state.connect)
            expire(resumed, original)
            assert first(resumed, url)["uncertain"] is True
            if outcome == "new_destination":
                box.replace()
            for _ in range(2):
                ok(post(resumed, url, reviewed_delivery=original))
            retry, earlier = ok(client.get(url))["deliveries"]
            assert retry["reviewed_delivery"] == earlier["id"] == original
            assert retry["status"] == "queued"
            reviewed = original
            if outcome == "earlier_attempt":
                # An intermediate retry also timed out before the first ack.
                with patch.object(notify, "_post", side_effect=TimeoutError) as timeout:
                    assert engine.deliver_once(resumed.db)
                    timeout.assert_called_once()
                reviewed = retry["id"]
                assert ok(client.get(url))["deliveries"][0]["uncertain"]
                ok(
                    post(
                        resumed,
                        url,
                        operation="review-second",
                        reviewed_delivery=reviewed,
                    )
                )
                retry, middle, earlier = ok(client.get(url))["deliveries"]
                assert middle["id"] == reviewed and earlier["id"] == original
    finally:
        release.set()
        sender.join(timeout=10)
        if sender.is_alive():
            sender.terminate()
            sender.join()
    assert sender.exitcode == 0
    queued, *unresolved, settled = ok(box.c.get(url))["deliveries"]
    assert queued["status"] == "queued" and queued["id"] == retry["id"]
    assert settled["id"] == original
    assert settled["status"] == ("failed" if outcome == "rejected" else "sent")
    assert not settled.get("uncertain")
    assert engine.deliver_once(box.db) and not engine.deliver_once(box.db)
    detail = ok(box.c.get(url))
    latest, *remaining, previous = detail["deliveries"]
    assert remaining == unresolved
    assert previous == settled and not detail["delivery_checks"]
    assert latest["id"] == retry["id"] and latest["reviewed_delivery"] == reviewed
    assert (
        detail["task"]["status"] == "completed"
        and detail["task"]["summary"]["calls"] == 1
    )
    if outcome in ("accepted", "earlier_attempt"):
        assert box.posted == [], "原通知已受理，尚未出队的同目标重发不能重复通知"
        assert latest["status"] == "superseded" and "未重发" in latest["detail"]
    else:
        destination = "second" if outcome == "new_destination" else "first"
        assert len(box.posted) == 1 and box.posted[0][0] == destination
        assert latest["status"] == "sent"
