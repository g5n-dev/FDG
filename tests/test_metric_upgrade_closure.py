"""An offline worker upgrading after a complete membership change."""

from contextlib import closing

import pytest

from fdg import replay_metrics as metrics
from tests.support import client_for
from tests.test_metric_membership_closure import restore, suspend
from tests.test_metric_scope_closure import (
    events,
    scope as metric_scope,
    setup_crossing,
)
from tests.test_replay_metrics import drain, settings
from tests.test_voice_quality import edit, save

scope = metric_scope


def legacy_queue(connect):
    # Earlier installations had no triggers on memberships.
    with connect(write=True) as db:
        db.execute("DROP TRIGGER replay_metric_member_changed")
        db.execute("DROP TRIGGER replay_metric_member_removed")


@pytest.mark.parametrize("remove", [False, True], ids=["summary", "rejoin"])
def test_upgrade_separates_grants_even_at_the_same_recorded_time(scope, remove):
    open_contract, sent = scope
    jc, hl = open_contract(), open_contract("hl")
    raw = setup_crossing(jc)
    setup_crossing(hl)
    legacy_queue(jc.connect)
    old = [row for row in events(jc) if row["tenant"] == "jc"]
    assert len(old) == 3
    label = next(row for row in old if row["revision"] == 1)
    assert metrics._process(jc.connect, label)
    with closing(client_for(jc.c.app, "admin")) as admin:
        suspend(admin, remove)
        restore(admin, remove)
    with closing(client_for(jc.c.app)) as owner:
        assert save(owner, raw, edit(owner, raw))["revision"] == 2
    with jc.connect(write=True) as db:
        # A timestamp alone cannot separate these two revisions.
        db.execute("UPDATE events SET created_at='2026-01-01T00:00:00+00:00'")
        db.execute(
            "UPDATE replay_metric_events SET created_at='2026-01-01T00:00:00+00:00'"
        )
    assert [r["status"] for r in events(jc) if r["tenant"] == "jc"] == [
        "pending",
        "pending",
        "queued",
        "pending",
    ]
    fresh = events(jc)[-1]
    assert fresh["call_id"] == raw["id"] and fresh["revision"] == 2
    restarted = open_contract(old=jc)
    reopened = open_contract(old=restarted)
    drain(reopened)
    assert len(sent) == 4
    assert set(sent) == {("jc", fresh["id"])} | {
        ("hl", r["id"]) for r in events(hl) if r["tenant"] == "hl"
    }
    rows = [r for r in events(jc) if r["tenant"] == "jc"]
    assert [r["status"] for r in rows] == [
        "cancelled",
        "cancelled",
        "cancelled",
        "preview",
    ]
    assert [r["value"] is not None for r in rows] == [False, False, True, True]
    history = settings(reopened)
    assert [r["id"] for r in history["recent"]] == [fresh["id"], label["id"]]
    assert sum(item["events"] for item in history["items"]) == 2
    assert not metrics.deliver_once(restarted.connect)


@pytest.mark.parametrize("damage", ["missing", "malformed", "wrong-revision"])
def test_upgrade_requires_evidence_for_revision_after_regrant(scope, damage):
    open_contract, sent = scope
    jc = open_contract()
    raw = setup_crossing(jc)
    with closing(client_for(jc.c.app, "admin")) as admin:
        suspend(admin, False)
        restore(admin, False)
    with closing(client_for(jc.c.app)) as owner:
        for revision in (2, 3):
            assert save(owner, raw, edit(owner, raw))["revision"] == revision
    second, third = events(jc)[-2:]
    assert [second["revision"], third["revision"]] == [2, 3]
    with jc.connect(write=True) as db:
        change = {
            "missing": "DELETE FROM events",
            "malformed": "UPDATE events SET detail='{'",
            "wrong-revision": """UPDATE events SET detail='{"revision":5}'""",
        }[damage]
        assert (
            db.execute(
                change
                + """ WHERE tenant='jc' AND action='voice.labels.save'
             AND resource=? AND json_extract(detail,'$.revision')=2""",
                (raw["id"],),
            ).rowcount
            == 1
        )
    restarted = open_contract(old=jc)
    drain(restarted)
    assert sent == [("jc", third["id"])]
    assert events(jc)[-2]["status"] == "cancelled"
    assert [row["id"] for row in settings(restarted)["recent"]] == [third["id"]]
