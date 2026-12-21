"""Older receipt identities must survive new inserts and remain scoped to the reader."""

from contextlib import closing
from pathlib import Path

import pytest

from fdg import replay_engine as engine, replay_notify
from fdg.core import dump, load
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_delivery_closure import box as recipient_box
from tests.test_schedule_recovery_closure import scheduled
from tests.test_voice_cycles import ok

box = recipient_box


def extend_history(db, job, original, count, prefix="history", actor="fde"):
    """Same timestamp as the real first receipt. The fixtures never enter the queue."""
    row = db.execute(
        "SELECT * FROM replay_outbox WHERE job=? AND id=? AND actor='fde'",
        (job, original),
    ).fetchone()
    ids = []
    for n in range(count):
        ident = f"delivery_{prefix}_{n:05}"
        doc = dict(
            load(row["doc"]),
            id=ident,
            status="sent",
            detail="合成历史受理",
            uncertain=False,
        )
        db.execute(
            "INSERT INTO replay_outbox VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                ident,
                job,
                row["channel_id"],
                actor,
                ident,
                None,
                row["created"],
                row["updated"],
                "sent",
                dump(doc),
            ),
        )
        ids.append(ident)
    return ids


def rejected(box, monkeypatch):
    url, _, original = scheduled(box)

    def reject(*args):
        raise replay_notify._Rejected

    monkeypatch.setattr(replay_notify, "_post", reject)
    assert engine.deliver_once(box.db)
    (first,) = ok(box.c.get(url))["deliveries"]
    assert first["status"] == "failed" and first["id"] == original
    return url, original


@pytest.mark.parametrize("count", [0, 99, 100, 204])
def test_delivery_history_keeps_exact_total_and_stable_pages_after_restart(
    box, monkeypatch, count
):
    url, original = rejected(box, monkeypatch)
    job = url.rsplit("/", 1)[1]
    with box.db(write=True) as db:
        ids = [original] + extend_history(db, job, original, count)
    ids.reverse()
    first = ok(box.c.get(url))
    assert [v["id"] for v in first["deliveries"]] == ids[:100]
    info = first.get("delivery_page")
    assert info and info["total"] == len(ids) and info["start"] == 1
    assert info["end"] == min(100, len(ids)) and not info["newer"]
    assert info["older"] == (ids[99] if count >= 100 else None)
    with box.db(write=True) as db:
        (newest,) = extend_history(db, job, original, 1, "new")
    app = create_app(Path(box.c.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with closing(client_for(app)) as user:
        seen = [v["id"] for v in first["deliveries"]]
        while info["older"]:
            page = ok(user.get(url, params={"delivery_before": info["older"]}))
            info = page["delivery_page"]
            assert info["start"] == len(seen) + 2 and info["total"] == len(ids) + 1
            assert page["task"] == first["task"] and page["items"] == first["items"]
            segment = [v["id"] for v in page["deliveries"]]
            assert (
                0 < len(segment) <= 100 and segment == ids[len(seen) : len(seen) + 100]
            )
            assert info["newer"] == segment[0]
            reverse = ok(user.get(url, params={"delivery_after": info["newer"]}))
            assert [v["id"] for v in reverse["deliveries"]] == seen[-100:]
            seen.extend(segment)
        assert seen == ids and newest not in seen
        assert ok(user.get(url))["deliveries"][0]["id"] == newest
        hit = ok(user.get(url, params={"delivery_id": original}))
        assert [v["id"] for v in hit["deliveries"]] == [original]
        assert hit["delivery_page"]["total"] == count + 2
        assert hit["delivery_page"]["start"] == hit["delivery_page"]["end"] == count + 2
        assert "拒绝" in hit["deliveries"][0]["detail"]
        assert (
            user.get(
                url, params={"delivery_id": original, "delivery_after": newest}
            ).status_code
            == 422
        )
    assert box.posted == []


def test_history_never_substitutes_the_latest_receipt_for_a_missing_or_foreign_one(
    box, monkeypatch
):
    url, original = rejected(box, monkeypatch)
    job = url.rsplit("/", 1)[1]
    with box.db(write=True) as db:
        (other,) = extend_history(db, job, original, 1, "other", "another-reader")
    for key in (other, "delivery_missing"):
        lookup = ok(box.c.get(url, params={"delivery_id": key}))
        assert lookup["deliveries"] == [] and lookup["delivery_page"]["total"] == 1
        assert key not in str(lookup)
        for cursor in ("delivery_before", "delivery_after"):
            assert box.c.get(url, params={cursor: key}).status_code == 409
    with closing(client_for(box.c.app, "auditor")) as reviewer:
        assert reviewer.get(url, params={"delivery_id": original}).status_code == 403
    with closing(client_for(box.c.app, tenant="hl")) as peer:
        assert peer.get(url, params={"delivery_id": original}).status_code == 404
    assert box.posted == []
