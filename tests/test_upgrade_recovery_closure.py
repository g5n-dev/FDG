"""Offline upgrade drill with synthetic contracts and SQLite backup snapshots."""

import socket
import sqlite3
from contextlib import closing, contextmanager

import pytest
from pydantic import Field

from fdg import replay_engine, replay_notify, replay_store
from fdg.core import membership
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_schedule_closure import drain
from tests.test_voice_cycles import call, cycles, ok, project
from tests.test_voice_requests_closure import compound, merge
from tests.test_voice_timing_filters import page


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    monkeypatch.setenv("FDG_DATA_DIR", str(tmp_path))

    def no_network(*args, **kwargs):
        pytest.fail("升级复验禁止发送消息和外部访问")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(replay_notify, "_post", no_network)
    monkeypatch.setattr(replay_notify, "_email", no_network)
    return tmp_path / "original.sqlite3"


def test_old_default_batch_retries_the_same_operation_after_upgrade(isolated):
    class PreviousStart(replay_store.Start):
        batch_size: int = Field(default=20, ge=1, le=25)

    old = create_app(isolated, testing=True)
    with closing(client_for(old)) as c:
        contract = project(c)
        call(c, contract, "upgrade-call")
    base = cycles(contract).removesuffix("/cycles") + "/replays"
    body = {"name": "默认批次升级", "operation": "same-request-09"}
    previous = PreviousStart.model_validate(body)
    assert "batch_size" not in previous.model_fields_set
    with old.state.connect(write=True) as db:
        task = replay_store.create(
            db,
            dict(membership(db, "fde", "jc")),
            contract["project_id"],
            contract["version"],
            previous,
        )
        # Pre-upgrade rows stored only their materialised plan, not field provenance.
        db.execute(
            "UPDATE replay_jobs SET inputs=json_remove(inputs, '$.batch_size_explicit') WHERE id=?",
            (task["id"],),
        )
    assert task["plan"]["batch_size"] == 20
    upgraded = create_app(isolated, testing=True)
    with closing(client_for(upgraded)) as c:
        response = c.post(base, json=body)
        assert response.status_code == 200, response.text
        assert response.json()["id"] == task["id"]
        assert response.json()["plan"]["batch_size"] == 20
        for change in ({"batch_size": 25}, {"name": "改名"}, {"scope": "risk"}):
            assert c.post(base, json={**body, **change}).status_code == 409
        assert ok(c.get(base))["total"] == 1
        drain(upgraded.state.connect)
    restarted = create_app(isolated, testing=True)
    with closing(client_for(restarted)) as c:
        again = ok(c.post(base, json=body))
        assert again["id"] == task["id"] and again["status"] == "completed"
        assert again["summary"]["calls"] == 1 and again["report"]
        assert not replay_engine.run_once(restarted.state.connect)
        assert not replay_engine.deliver_once(restarted.state.connect)
        with restarted.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='voice.replay.create'"
                ).fetchone()[0]
                == 1
            )
        new = ok(c.post(base, json={**body, "operation": "new-request-09"}))
        assert new["id"] != task["id"] and new["plan"]["batch_size"] == 25


@pytest.mark.parametrize("size", [13, 20])
def test_explicit_batch_is_not_a_legacy_default(isolated, size):
    app = create_app(isolated, testing=True)
    with closing(client_for(app)) as c:
        contract = project(c)
        call(c, contract, "explicit-batch")
        base = cycles(contract).removesuffix("/cycles") + "/replays"
        body = {"name": "明确指定批次", "operation": "explicit-batch-09"}
        previous = ok(c.post(base, json={**body, "batch_size": size}))
        assert c.post(base, json=body).status_code == 409
        assert (
            ok(c.post(base, json={**body, "batch_size": size}))["id"] == previous["id"]
        )
        assert ok(c.get(base))["total"] == 1


def backup(source, destination):
    assert not destination.exists()
    with (
        closing(sqlite3.connect(source)) as src,
        closing(sqlite3.connect(destination)) as target,
    ):
        src.backup(target)
        assert target.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
        assert target.execute("PRAGMA foreign_key_check").fetchall() == []


def legacy_workspace(path, channel):
    app = create_app(path, testing=True)
    with closing(client_for(app)) as c:
        contract = project(c)
        raw = compound(c, contract)
        merge(c, raw)
        base = cycles(contract).removesuffix("/cycles") + "/replays"
        choices = {
            item["id"]: item["confirmation_id"]
            for item in ok(c.get(base))["channels"]
            if item["mode"] == "live"
        }
        task = ok(
            c.post(
                base,
                json={
                    "confirmation_ids": choices,
                    "operation": "old-template-09",
                    "name": "升级前任务",
                    "channels": [channel],
                    "confirm_live": True,
                },
            )
        )["id"]
        drain(app.state.connect)
        detail = ok(c.get(base + "/" + task))
        assert detail["task"]["status"] == "completed"
        assert detail["deliveries"][0]["status"] == "queued"
        form = {
            "minutes": 15,
            "template_id": task,
            "operation": "old-plan-09",
            "confirmation_ids": choices,
            "confirm_live": True,
        }
        sid = ok(c.post(base + "/schedules", json=form))["id"]
    with app.state.connect(write=True) as db:
        db.execute("DROP TRIGGER replay_schedule_transition")
        db.execute("DROP TABLE replay_schedule_receipts")
        db.execute("DROP TRIGGER replay_remove_recipient")
        db.execute("DROP TABLE replay_recipients")
        db.execute("ALTER TABLE voice_index DROP COLUMN followups")
        db.execute("ALTER TABLE voice_index DROP COLUMN timing_flags")
        db.execute(
            "UPDATE voice_index SET risks=0,intents='[]' WHERE call_id=?", (raw["id"],)
        )
        assert (
            db.execute(
                "UPDATE replay_schedules SET next_at='2000-01-01' WHERE id=?", (sid,)
            ).rowcount
            == 1
        )
    return contract, base, detail, form, sid


def interrupt_upgrade(path, table):
    # The test factory prepares eagerly. Use the real deferred startup path on
    # the already seeded temporary database so the fault hits the migration.
    app = create_app(path)
    connect = app.state.connect
    observed = []

    def interrupt(action, target, column, database, trigger):
        if (action, target) == table:
            observed.append(target)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    @contextmanager
    def interrupted_connect(write=False):
        with connect(write=write) as db:
            db.set_authorizer(interrupt)
            yield db

    app.state.connect = interrupted_connect
    with pytest.raises(sqlite3.DatabaseError, match="not authorized|prohibited"):
        app.state.prepare()
    assert observed == [table[1]] and not app.state.ready
    with connect() as db:
        assert db.execute("SELECT count(*) FROM replay_jobs").fetchone()[0] == 1
        assert db.execute("SELECT status FROM replay_outbox").fetchone()[0] == "queued"
        assert db.execute("SELECT last_job FROM replay_schedules").fetchone()[0] is None


@pytest.mark.parametrize("channel", ["preview-feishu", "legacy-bot"])
def test_interrupted_upgrade_and_restored_wal_preserve_one_schedule(
    isolated, monkeypatch, channel
):
    target = replay_notify._Bot(
        kind="feishu", id="legacy-bot", name="模拟群", token="synthetic-only"
    )
    monkeypatch.setattr(
        replay_notify,
        "_live",
        lambda tenant: {target.id: target} if tenant == "jc" else {},
    )
    snapshot = isolated.with_name("backup.sqlite3")
    restored = isolated.with_name("recovered.sqlite3")
    with closing(sqlite3.connect(isolated)) as held:
        assert held.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
        held.execute("BEGIN")
        assert held.execute("SELECT count(*) FROM sqlite_schema").fetchone()[0] == 0
        contract, base, original, form, sid = legacy_workspace(isolated, channel)
        assert isolated.with_name(isolated.name + "-wal").stat().st_size > 0
        backup(isolated, snapshot)
    interrupt_upgrade(isolated, (sqlite3.SQLITE_UPDATE, "voice_index"))
    interrupt_upgrade(
        isolated, (sqlite3.SQLITE_CREATE_TRIGGER, "replay_schedule_transition")
    )
    backup(snapshot, restored)
    live = channel == "legacy-bot"
    for path in (isolated, restored):
        app = create_app(path, testing=True)
        with closing(client_for(app)) as c:
            assert ok(c.get("/api/health"))["status"] == "ok"
            assert page(c, contract, "unanswered", intent="退费退款")["total"] == 1
            endpoint = base + "/schedules"
            (row,) = ok(c.get(endpoint))["items"]
            assert row["id"] == sid and row["first_at"] is None and row["revision"] == 1
            assert c.post(endpoint, json=form).status_code == 409
            assert replay_engine.deliver_once(app.state.connect)
            assert not replay_engine.deliver_once(app.state.connect)
            old = ok(c.get(base + "/" + form["template_id"]))
            assert old["task"]["report"] == original["task"]["report"]
            assert old["deliveries"][0]["id"] == original["deliveries"][0]["id"]
            assert old["deliveries"][0]["status"] == ("failed" if live else "preview")
            assert replay_engine.schedule_once(app.state.connect)
            assert not replay_engine.schedule_once(app.state.connect)
            (updated,) = ok(c.get(endpoint))["items"]
            if live:
                assert not updated["enabled"] and not updated["last_job"]
                assert updated["revision"] == 2 and updated["error"]
            else:
                assert updated["enabled"] and updated["last_job"]
                drain(app.state.connect)
                assert replay_engine.deliver_once(app.state.connect)
                child = ok(c.get(base + "/" + updated["last_job"]))
                assert child["task"]["parent_id"] == form["template_id"]
                assert child["task"]["summary"]["calls"] == 1
                assert child["deliveries"][0]["status"] == "preview"
        restarted = create_app(path, testing=True)
        with closing(client_for(restarted)) as c:
            assert ok(c.get(endpoint))["items"] == [updated]
            assert ok(c.get(base))["total"] == (1 if live else 2)
            assert not replay_engine.schedule_once(restarted.state.connect)
            assert not replay_engine.deliver_once(restarted.state.connect)
    with closing(sqlite3.connect(snapshot)) as db:
        assert db.execute("SELECT status FROM replay_outbox").fetchone()[0] == "queued"
        assert db.execute("SELECT last_job FROM replay_schedules").fetchone()[0] is None
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='replay_schedule_receipts'"
        ).fetchone()
