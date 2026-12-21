"""Bind an explicit human confirmation to the channel that was actually displayed."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fdg import replay_engine, replay_metrics, replay_notify
from tests import test_replay_delivery_closure as delivery
from tests.test_replay_metric_recipient_closure import trigger
from tests.test_replay_metrics import sub
from tests.test_voice_cycles import ok, project, cycles

box = delivery.box


def displayed(b, url=None):
    data = ok(b.c.get(url or b.base))
    (channel,) = [x for x in data["channels"] if x["id"] == "slot"]
    assert channel["name"] == "合成群" and channel["mode"] == "live"
    assert "synthetic-" not in str(data)
    return channel.get("confirmation_id")


def confirmed(token, many=False):
    proof = (
        {"confirmation_ids": {"slot": token}} if many else {"confirmation_id": token}
    )
    return {"confirm_live": True, **(proof if token else {})}


def starter(token):
    return {
        "name": "合成收件核对",
        "checks": ["timing"],
        "operation": "confirm-ten-001",
        "channels": ["slot"],
        **confirmed(token, True),
    }


def counts(b):
    with b.db() as db:
        return tuple(
            db.execute("SELECT count(*) FROM " + table).fetchone()[0]
            for table in (
                "replay_jobs",
                "replay_subs",
                "replay_metric_subs",
                "replay_metric_events",
                "replay_recipients",
                "replay_schedules",
                "replay_outbox",
                "events",
            )
        )


@pytest.mark.parametrize(
    "kind", ["metric", "subscription", "start", "notify", "retry", "schedule", "resume"]
)
def test_confirmed_channel_cannot_change_between_display_and_write(box, kind):
    b = box
    metric = b.base + "/metrics"
    schedules = b.base + "/schedules"
    token = displayed(b, metric if kind == "metric" else b.base)
    url = b.base
    if kind == "metric":
        url = metric
        body = sub(channel_id="slot", **confirmed(token))
    elif kind == "subscription":
        url += "/subscriptions"
        body = {"channel_id": "slot", "event": "all", **confirmed(token)}
    elif kind == "start":
        body = starter(token)
    else:
        job = ok(b.c.post(b.base, json=starter(token)))["id"]
        delivery.drain(b, job)
        assert replay_engine.deliver_once(b.db) and len(b.posted) == 1
        b.posted.clear()
        if kind == "notify":
            url += f"/{job}/notify"
            body = {
                "operation": "notify-only-ten",
                "channel_id": "slot",
                **confirmed(token),
            }
        elif kind == "retry":
            url += f"/{job}/retry"
            body = {"operation": "retry-only-ten", **confirmed(token, True)}
        else:
            url = schedules
            body = {
                "operation": "plan-only-ten",
                "minutes": 10,
                "template_id": job,
                **confirmed(token, True),
            }
            if kind == "resume":
                sid = ok(b.c.post(url, json=body))["id"]
                url += f"/{sid}/toggle"
                ok(b.c.post(url, json={"revision": 1, "enabled": False}))
                body = {"revision": 2, "enabled": True, **confirmed(token, True)}
    before = counts(b)
    b.replace()
    stale = b.c.post(url, json=body)
    assert stale.status_code == 409, (kind, stale.status_code, stale.text)
    assert "重新" in stale.text and "synthetic-" not in stale.text
    assert counts(b) == before and not b.posted and not replay_engine.deliver_once(b.db)
    fresh = displayed(b, metric if kind == "metric" else b.base)
    assert token and fresh and token != fresh
    body.update(confirmed(fresh, kind in ("start", "retry", "schedule", "resume")))
    ok(b.c.post(url, json=body))
    if kind == "metric":
        trigger(b, "after-reconfirmation")
        assert replay_metrics.deliver_once(b.db) and not replay_metrics.deliver_once(
            b.db
        )
        assert [dest for dest, _ in b.posted] == ["second"]
    elif kind == "notify":
        assert replay_engine.deliver_once(b.db) and not replay_engine.deliver_once(b.db)
        assert [dest for dest, _ in b.posted] == ["second"]


def test_metric_change_rejection_preserves_old_pending_evidence(box):
    b = box
    url = b.base + "/metrics"
    token = displayed(b, url)
    body = sub(channel_id="slot", **confirmed(token))
    sid = ok(b.c.post(url, json=body))["id"]
    event = trigger(b, "prior-event")
    b.replace()
    before = counts(b)
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(
            pool.map(
                lambda _: b.c.post(url, json={**body, "threshold": 2}).status_code,
                range(2),
            )
        ) == [409, 409]
    assert counts(b) == before
    with b.db() as db:
        row = db.execute(
            "SELECT sub,status FROM replay_metric_events WHERE id=?", (event["id"],)
        ).fetchone()
        assert tuple(row) == (sid, "pending")
    assert replay_metrics.deliver_once(b.db) and not b.posted
    assert ok(b.c.get(url))["recent"][0]["status"] == "failed"


def test_live_confirmation_is_required_and_bound_to_project_and_purpose(box):
    b = box
    url = b.base + "/metrics"
    token = displayed(b, url)
    assert token and len(token) == 64 and token == displayed(b, url)
    other = project(
        b.c, name="另一个项目", operation="other-project-010", contract_no="VC-010"
    )
    other_url = cycles(other).removesuffix("/cycles") + "/replays/metrics"
    for wrong in (None, displayed(b), displayed(b, other_url)):
        assert (
            b.c.post(url, json=sub(channel_id="slot", **confirmed(wrong))).status_code
            == 409
        )
    assert (
        b.c.post(url, json=sub(channel_id="slot", confirmation_id=token)).status_code
        == 409
    )
    assert not ok(b.c.get(url))["items"]
    assert not b.posted
    ok(b.c.post(url, json=sub()))
    with b.db() as db:
        assert token not in json.dumps(
            [tuple(r) for r in db.execute("SELECT detail FROM events")]
        )


def test_confirmation_uses_the_displayed_snapshot_and_does_not_leak_into_reports(
    box, monkeypatch
):
    b = box
    original = replay_notify._live
    first = original("jc")["slot"]

    def rotate(tenant):
        current = dict(original(tenant))
        b.replace()
        return current

    monkeypatch.setattr(replay_notify, "_live", rotate)
    token = displayed(b)
    assert b.c.post(b.base, json=starter(token)).status_code == 409
    assert first.token not in str(ok(b.c.get(b.base)))
    proof = displayed(b)
    job = ok(b.c.post(b.base, json=starter(proof)))["id"]
    response = delivery.drain(b, job)
    assert proof not in json.dumps(response["task"])
    assert "confirmation_ids" not in response["task"]["plan"]
    assert replay_engine.deliver_once(b.db)
    assert [dest for dest, _ in b.posted] == ["second"]
