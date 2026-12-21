"""A rejected retry cannot erase an earlier delivery whose acknowledgement is still missing."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from fdg import replay_engine as engine, replay_notify as notify
from fdg.core import load
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_delivery_closure import box as recipient_box
from tests.test_schedule_recovery_closure import expire, post, scheduled
from tests.test_voice_cycles import ok

box = recipient_box


@pytest.mark.parametrize("outcome", ["same", "changed", "rejected", "after_dispatch"])
def test_rejected_retries_keep_the_original_unknown_until_its_late_ack(
    box, monkeypatch, outcome
):
    url, _, original = scheduled(box)
    waiting, release = Event(), Event()
    accepted = notify._post
    attempts = []

    def sender(channel, message, key):
        attempts.append(key)
        if len(attempts) == 1:
            waiting.set()
            assert release.wait(20)
            if outcome == "rejected":
                raise notify._Rejected
        elif len(attempts) in (2, 3):
            raise notify._Rejected
        accepted(channel, message, key)

    monkeypatch.setattr(notify, "_post", sender)
    path = Path(box.c.app.state.tmpdir.name) / "test.sqlite3"
    with ThreadPoolExecutor(1) as pool:
        first = pool.submit(engine.deliver_once, box.db)
        try:
            assert waiting.wait(6)
            expire(box, original)
            reviewed = original
            ids = [original]
            for n in range(1, 4):
                app = create_app(path, testing=True)
                with closing(client_for(app)) as client:
                    b = SimpleNamespace(c=client, base=box.base, db=app.state.connect)
                    detail = ok(client.get(url))
                    assert detail["task"]["source"] == "schedule"
                    assert detail["task"]["summary"]["calls"] == 1
                    check = detail["delivery_checks"].get("slot")
                    assert check and not check["pending"] and check["id"] == reviewed, (
                        detail["delivery_checks"]
                    )
                    if n > 1:
                        assert check["uncertain_delivery"] == original
                        assert (
                            post(
                                b,
                                url,
                                operation="stale-tab",
                                reviewed_delivery=original,
                            ).status_code
                            == 409
                        )
                    assert post(b, url, operation="unreviewed").status_code == 409
                    if n == 3 and outcome == "changed":
                        box.replace()
                    for _ in range(2):
                        ok(
                            post(
                                b,
                                url,
                                operation=f"retry-number-{n}",
                                reviewed_delivery=reviewed,
                            )
                        )
                    queued = ok(client.get(url))["deliveries"][0]
                    assert (
                        queued["status"] == "queued"
                        and queued["reviewed_delivery"] == reviewed
                    )
                    ids.append(queued["id"])
                    reviewed = queued["id"]
                    if n < 3 or outcome == "after_dispatch":
                        assert engine.deliver_once(b.db)
                    if n < 3:
                        failed = ok(client.get(url))["deliveries"][0]
                        assert failed["status"] == "failed" and not failed.get(
                            "uncertain"
                        )
        finally:
            release.set()
            assert first.result(timeout=6)
    assert engine.deliver_once(box.db) == (outcome != "after_dispatch")
    assert not engine.deliver_once(box.db)
    restart = create_app(path, testing=True)
    with closing(client_for(restart)) as client:
        final = ok(client.get(url))
    assert not final["delivery_checks"]
    assert [r["id"] for r in reversed(final["deliveries"])] == ids
    assert len(attempts) == len(set(attempts)) == (3 if outcome == "same" else 4)
    latest = final["deliveries"][0]
    if outcome == "same":
        assert (
            latest["status"] == "superseded" and latest["accepted_delivery"] == original
        )
        assert len(box.posted) == 1
    else:
        assert latest["status"] == "sent"
        assert latest.get("accepted_prior") == (
            original if outcome == "after_dispatch" else None
        )
        assert len(box.posted) == (1 if outcome == "rejected" else 2)
    with box.db() as db:
        rows = [
            load(r[0])
            for r in db.execute(
                "SELECT doc FROM replay_outbox WHERE job=? ORDER BY rowid",
                (final["task"]["id"],),
            )
        ]
        assert [r.get("reviewed_delivery") for r in rows] == [None, *ids[:-1]]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.notify' AND resource=?",
                (final["task"]["id"],),
            ).fetchone()[0]
            == 3
        )
