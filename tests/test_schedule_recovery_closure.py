"""A scheduled report accepted by a mock receiver must survive a lost acknowledgement."""

import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest

from fdg import replay_engine as engine
from fdg import replay_notify
from fdg.main import create_app
from tests import test_replay_delivery_closure as delivery
from tests.support import client_for
from tests.test_voice_cycles import call, cycles, ok, project

box = delivery.box


def scheduled(b):
    template = delivery.start(b)
    delivery.drain(b, template)
    subscription = delivery.subscribe(b)
    sid = delivery.plan(b, template)
    job = delivery.scheduled(b, sid)["last_job"]
    item = delivery.drain(b, job)
    assert item["task"]["source"] == "schedule"
    assert item["task"]["parent_id"] == template
    assert item["task"]["summary"]["calls"] == item["total"] == 1
    url = b.base + "/" + job
    return url, subscription["id"], item["deliveries"][0]["id"]


def post(b, url, **changes):
    args = {
        "operation": "confirm-after-restart",
        "channel_id": "slot",
        "confirm_live": True,
        "confirmation_id": delivery.confirmation_ids(b.c, b.base)["slot"],
    }
    args.update(changes)
    return b.c.post(url + "/notify", json=args)


def age_delivery(b, did):
    with b.db(write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_outbox SET updated='2000' WHERE id=? AND status='sending'",
                (did,),
            ).rowcount
            == 1
        )


def expire(b, did):
    age_delivery(b, did)
    assert engine.deliver_once(b.db)
    assert not engine.deliver_once(b.db)


def first(b, url):
    [item] = ok(b.c.get(url))["deliveries"]
    return item


@pytest.mark.parametrize("consumer", ["manual", "lifespan"])
def test_stopped_sender_after_acceptance_then_unsubscribe(box, monkeypatch, consumer):
    b = box
    url, sub, did = scheduled(b)
    accept = replay_notify._post

    def stop_worker(*args):
        accept(*args)
        raise SystemExit

    monkeypatch.setattr(replay_notify, "_post", stop_worker)
    with pytest.raises(SystemExit):
        engine.deliver_once(b.db)
    assert len(b.posted) == 1
    ok(b.c.post(b.base + "/subscriptions/" + sub + "/delete", json={}))
    app = create_app(Path(b.c.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    # Entering TestClient starts real workers. Count the winning consumer
    # rather than racing an unobserved background worker for the same row.
    consumed = Event()
    recovered = []
    step = engine.deliver_once

    def observe(connect):
        result = step(connect)
        if result:
            recovered.append(result)
            consumed.set()
        return result

    monkeypatch.setattr(engine, "deliver_once", observe)
    if consumer == "lifespan":
        age_delivery(b, did)
    session = client_for(app)
    with session if consumer == "lifespan" else closing(session) as client:
        resumed = SimpleNamespace(c=client, base=b.base, db=app.state.connect)
        if consumer == "lifespan":
            assert consumed.wait(5), "重启后的真实后台未消费过期投递"
        else:
            expire(resumed, did)
        assert recovered == [True]
        item = first(resumed, url)
        assert "结果未知" in item["detail"] and item["uncertain"]
        assert post(resumed, url).status_code == 409
        assert len(b.posted) == 1 and not engine.deliver_once(resumed.db)


def test_no_second_sender_while_queued_or_waiting_for_a_late_receipt(box, monkeypatch):
    b = box
    url, _, did = scheduled(b)
    assert post(b, url).status_code == 409
    started, finish = Event(), Event()
    accept = replay_notify._post

    def delayed(*args):
        accept(*args)
        started.set()
        assert finish.wait(10)

    monkeypatch.setattr(replay_notify, "_post", delayed)
    with ThreadPoolExecutor(max_workers=1) as pool:
        worker = pool.submit(engine.deliver_once, b.db)
        try:
            assert started.wait(5)
            assert post(b, url).status_code == 409
            expire(b, did)
            assert first(b, url)["uncertain"]
        finally:
            finish.set()
        assert worker.result(timeout=5)
    assert first(b, url)["status"] == "sent"
    assert not first(b, url).get("uncertain")
    assert post(b, url, reviewed_delivery=did).status_code == 409
    assert len(b.posted) == 1 and not engine.deliver_once(b.db)


@pytest.mark.parametrize("legacy", [False, True])
def test_timeout_requires_review_of_that_receipt_and_idempotent_resubmission(
    box, monkeypatch, legacy
):
    b = box
    url, _, did = scheduled(b)
    accept = replay_notify._post

    def timed_out(*args):
        accept(*args)
        raise TimeoutError

    monkeypatch.setattr(replay_notify, "_post", timed_out)
    assert engine.deliver_once(b.db) and len(b.posted) == 1
    assert not engine.deliver_once(b.db)
    if legacy:
        with b.db(write=True) as db:
            doc = json.loads(
                db.execute(
                    "SELECT doc FROM replay_outbox WHERE id=?", (did,)
                ).fetchone()[0]
            )
            doc.pop("uncertain", None)
            db.execute(
                "UPDATE replay_outbox SET doc=? WHERE id=?", (json.dumps(doc), did)
            )
    assert post(b, url).status_code == 409
    assert post(b, url, reviewed_delivery="another-delivery").status_code == 409
    assert first(b, url)["uncertain"]
    assert "超时" in first(b, url)["detail"]
    monkeypatch.setattr(replay_notify, "_post", accept)
    for _ in range(2):
        ok(post(b, url, reviewed_delivery=did))
    assert engine.deliver_once(b.db) and not engine.deliver_once(b.db)
    assert len(set(b.posted)) == len(b.posted) == 2
    assert post(b, url, operation="other-tab", reviewed_delivery=did).status_code == 409
    current, previous = ok(b.c.get(url))["deliveries"]
    assert current["reviewed_delivery"] == did
    with b.db() as db:
        [event] = db.execute(
            "SELECT detail FROM events WHERE action='voice.replay.notify' AND resource=?",
            (url.rsplit("/", 1)[1],),
        ).fetchall()
        assert json.loads(event[0])["reviewed_delivery"] == did
    assert (
        current["status"] == "sent" and previous["id"] == did and previous["uncertain"]
    )


def test_another_tenants_identical_channel_and_operations_are_independent(
    box, monkeypatch
):
    b = box
    url, _, did = scheduled(b)
    accept, original = replay_notify._post, replay_notify._live
    other = original("jc")["slot"].model_copy(update={"token": "synthetic-second"})

    def timeout(*args):
        accept(*args)
        raise TimeoutError

    monkeypatch.setattr(replay_notify, "_post", timeout)
    assert engine.deliver_once(b.db) and first(b, url)["uncertain"]
    monkeypatch.setattr(replay_notify, "_post", accept)
    monkeypatch.setattr(
        replay_notify,
        "_live",
        lambda tenant: {"slot": other} if tenant == "hl" else original(tenant),
    )
    app = create_app(Path(b.c.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with closing(client_for(app, tenant="hl")) as client:
        contract = project(client, north_star={"key": "transfer_rate", "threshold": 10})
        call(client, contract, "SYN-08", resolved=None)
        base = cycles(contract).removesuffix("/cycles") + "/replays"
        peer = SimpleNamespace(c=client, base=base, db=app.state.connect)
        other_url, _, other_did = scheduled(peer)
        assert other_did != did and other_url != url
        assert engine.deliver_once(peer.db)
        assert first(peer, other_url)["status"] == "sent"
        assert post(peer, other_url, reviewed_delivery=did).status_code == 409
        assert client.get(url).status_code == 404
        assert post(b, url, reviewed_delivery=other_did).status_code == 409
        assert post(b, url).status_code == 409
        ok(post(peer, other_url))
        ok(post(b, url, reviewed_delivery=did))
        assert engine.deliver_once(peer.db) and engine.deliver_once(b.db)
        assert not engine.deliver_once(b.db)
    assert [target for target, _ in b.posted] == ["first", "second", "second", "first"]
    assert len({key for _, key in b.posted}) == 4


def test_review_does_not_disappear_beyond_latest_one_hundred(box, monkeypatch):
    b = box
    url, _, did = scheduled(b)

    def interrupted(*_):
        raise OSError

    monkeypatch.setattr(replay_notify, "_post", interrupted)
    assert engine.deliver_once(b.db)
    assert first(b, url)["uncertain"]
    for index in range(100):
        ok(
            b.c.post(
                url + "/notify",
                json={"channel_id": "preview-feishu", "operation": f"preview-{index}"},
            )
        )
    data = ok(b.c.get(url))
    assert len(data["deliveries"]) == 100
    assert all(x["mode"] == "preview" for x in data["deliveries"])
    assert data["delivery_checks"] == {"slot": {"pending": False, "id": did}}
    assert post(b, url).status_code == 409
    assert b.posted == []


def test_acknowledged_rejection_allows_normal_retry(box, monkeypatch):
    b = box
    url, _, _ = scheduled(b)
    accept = replay_notify._post

    def rejected(*_):
        raise replay_notify._Rejected

    monkeypatch.setattr(replay_notify, "_post", rejected)
    assert engine.deliver_once(b.db) and not b.posted
    assert first(b, url)["status"] == "failed"
    assert not ok(b.c.get(url))["delivery_checks"]
    monkeypatch.setattr(replay_notify, "_post", accept)
    ok(post(b, url))
    assert engine.deliver_once(b.db) and len(b.posted) == 1
    assert not engine.deliver_once(b.db)
