"""History pages and original delivery receipts share the current visibility scope."""

from fdg import replay_metrics as metrics
from fdg import replay_notify
from tests import test_replay_delivery_closure as delivery
from tests import test_replay_metrics as records
from tests.support import client_for
from tests.test_metric_receipt_recovery import history, subscribe
from tests.test_replay_metric_recipient_closure import trigger
from tests.test_voice_cycles import call, ok
from tests.test_voice_quality import edit, save

box = delivery.box
env = records.env


def test_metric_history_resolves_older_unknown_despite_concurrent_insert(
    box, monkeypatch
):
    sub = subscribe(box)
    original = replay_notify._post

    def lose_first(*args):
        original(*args)
        if len(box.posted) == 1:
            raise TimeoutError()

    monkeypatch.setattr(replay_notify, "_post", lose_first)
    event = trigger(box, "first")
    assert metrics.deliver_once(box.db)
    raw = {"id": event["call_id"]}

    def append():
        save(box.c, raw, edit(box.c, raw))
        assert metrics.deliver_once(box.db)

    for _ in range(30):
        append()
    # Identical visible timestamps still have a deterministic insertion order.
    with box.db(write=True) as db:
        db.execute("UPDATE replay_metric_events SET created_at='2025-01-01T00:00:00Z'")
    head = history(box)
    assert [x["revision"] for x in head["recent"]] == list(range(31, 1, -1))
    before = head["recent"][-1]["id"]
    assert head.get("next_before") == before
    append()
    box.replace()
    path = box.base + "/metrics"
    older = ok(box.c.get(path, params={"before": before}))
    assert older["before"] == before and older["next_before"] == ""
    assert [x["id"] for x in older["recent"]] == [event["id"]]
    row = older["recent"][0]
    assert row["recipient_changed"] and row["uncertain"] and "recipient" not in row
    assert older["items"][0]["events"] == 32
    assert older["items"][0]["unconfirmed"] == 1
    assert older["items"][0]["last_status"] == "sent"
    filtered = ok(box.c.get(path, params={"unknown_for": sub}))
    assert filtered["recent"] == older["recent"] and filtered["unknown_for"] == sub
    assert (
        box.c.get(path, params={"unknown_for": sub, "before": before}).status_code
        == 409
    )
    assert len(box.posted) == 32 and not metrics.deliver_once(box.db)


def test_metric_history_rechecks_subject_and_hidden_cursor(env):
    sub = records.add(env)
    raw = call(env.c, env.contract, "sample")
    save(env.c, raw, edit(env.c, raw))
    records.drain(env)
    event = records.settings(env)["recent"][0]
    params = {"before": event["id"]}
    assert ok(env.c.get(env.url, params=params))["recent"] == []
    with env.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE user_id='expert1' AND tenant='jc'"
        )
    with client_for(env.app, "expert1") as other:
        for selection in (params, {"unknown_for": sub}):
            assert other.get(env.url, params=selection).status_code == 409
    records.hide(env, raw)
    assert env.c.get(env.url, params=params).status_code == 409
    assert records.settings(env)["recent"] == []
