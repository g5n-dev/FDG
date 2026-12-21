"""A delayed original receipt can arrive after the reviewed retry has left the queue."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest

from fdg import replay_engine as engine, replay_notify as notify
from fdg.core import load
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_delivery_closure import box as recipient_box
from tests.test_schedule_recovery_closure import expire, post, scheduled
from tests.test_voice_cycles import ok

box = recipient_box


@pytest.mark.parametrize(
    "outcome", ["original_first", "retry_first", "timeout", "changed", "rejected"]
)
def test_dispatched_retry_separates_same_recipient_acknowledgements(
    box, monkeypatch, outcome
):
    url, _, original = scheduled(box)
    ready = [Event(), Event()]
    finish = [Event(), Event()]
    receive = notify._post

    def held(*args):
        index = len(box.posted)
        receive(*args)
        ready[index].set()
        assert finish[index].wait(12)
        if index == 1 and outcome == "timeout":
            raise TimeoutError
        if index == 0 and outcome == "rejected":
            raise notify._Rejected

    monkeypatch.setattr(notify, "_post", held)
    with ThreadPoolExecutor(2) as workers:
        try:
            first = workers.submit(engine.deliver_once, box.db)
            assert ready[0].wait(6)
            expire(box, original)
            if outcome == "changed":
                box.replace()
            ok(post(box, url, reviewed_delivery=original))
            second = workers.submit(engine.deliver_once, box.db)
            assert ready[1].wait(6)
            retry, prior = ok(box.c.get(url))["deliveries"]
            assert prior["uncertain"] and retry["status"] == "sending"
            assert retry["reviewed_delivery"] == prior["id"] == original
            assert post(box, url, operation="third-while-pending").status_code == 409
            order = [0, 1] if outcome == "original_first" else [1, 0]
            for i in order:
                finish[i].set()
                assert [first, second][i].result(timeout=5)
                if i == order[0]:
                    halfway = ok(box.c.get(url))
                    latest = halfway["deliveries"][0]
                    if outcome == "original_first":
                        assert (
                            latest["status"] == "sending"
                            and latest["accepted_prior"] == original
                        )
                        assert halfway["delivery_checks"]["slot"]["pending"]
                    else:
                        assert not latest.get("accepted_prior")

        finally:
            for event in finish:
                event.set()
    assert len(box.posted) == 2 and len({k for _, k in box.posted}) == 2
    assert not engine.deliver_once(box.db)
    app = create_app(Path(box.c.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with closing(client_for(app)) as client:
        detail = ok(client.get(url))
    retry, prior = detail["deliveries"]
    assert prior["id"] == original
    assert prior["status"] == ("failed" if outcome == "rejected" else "sent")
    assert retry["status"] == ("failed" if outcome == "timeout" else "sent")
    assert detail["task"]["summary"]["calls"] == 1
    assert detail["task"]["source"] == "schedule"
    assert bool(detail["delivery_checks"]) == (outcome == "timeout")
    with box.db() as db:
        records = [
            load(r[0])
            for r in db.execute(
                "SELECT doc FROM replay_outbox WHERE job=? ORDER BY rowid",
                (detail["task"]["id"],),
            )
        ]
        assert [r["id"] for r in records] == [original, retry["id"]]
        assert [r["status"] for r in records] == [prior["status"], retry["status"]]
    if outcome in ("changed", "rejected"):
        assert not retry.get("accepted_prior")
    else:
        assert retry.get("accepted_prior") == original, (
            "重发已出队，原通知受理后缺少同目标回执关联"
        )

    # The retry belongs to the reviewed attempt even after the channel changes.
    if outcome == "retry_first":
        box.replace()
        for i in range(99):
            ok(
                box.c.post(
                    url + "/notify",
                    json={
                        "channel_id": "preview-feishu",
                        "operation": f"preview-beyond-{i}",
                    },
                )
            )
        visible = ok(box.c.get(url))["deliveries"]
        assert len(visible) == 100 and all(d["id"] != original for d in visible)
        assert (
            visible[-1]["id"] == retry["id"]
            and visible[-1]["accepted_prior"] == original
        )
        assert len(box.posted) == 2
        # A legacy receipt without the destination snapshot cannot prove a duplicate.
        with box.db(write=True) as db:
            assert (
                db.execute(
                    "DELETE FROM replay_recipients WHERE tenant='jc' AND ref=?",
                    (original,),
                ).rowcount
                == 1
            )
        assert not ok(box.c.get(url))["deliveries"][-1].get("accepted_prior")
