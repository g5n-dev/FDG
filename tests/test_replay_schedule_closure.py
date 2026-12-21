"""One schedule per confirmed intent, with explicit pause and recovery."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from fdg import replay_engine, voice_replay
from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project


def drain(connect):
    for _ in range(16):
        if not replay_engine.run_once(connect):
            return
    pytest.fail("未在预定步骤内结束回放")


@pytest.fixture
def setup(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    app = fresh_app()
    try:
        with client_for(app) as c:
            contract = project(c)
            call(c, contract, "SCHEDULE-ONE")
            base = cycles(contract).removesuffix("/cycles") + "/replays"
            task = ok(
                c.post(
                    base,
                    json={
                        "operation": "schedule-template",
                        "name": "排程对照",
                        "checks": ["timing"],
                        "max_risk_rate": 100,
                    },
                )
            )
            drain(app.state.connect)
            assert ok(c.get(base + "/" + task["id"]))["task"]["status"] == "completed"
            at = (datetime.now(UTC) + timedelta(days=5)).replace(microsecond=0)
            form = {
                "template_id": task["id"],
                "minutes": 15,
                "first_at": at.isoformat(),
                "operation": "plan-initial-01",
            }
            yield SimpleNamespace(
                app=app,
                c=c,
                base=base,
                url=base + "/schedules",
                body=form,
                at=at,
                contract=contract,
                connect=app.state.connect,
            )
    finally:
        app.state.tmpdir.cleanup()


def items(e):
    return ok(e.c.get(e.url))["items"]


def create(e, **overrides):
    return e.c.post(e.url, json=dict(e.body, **overrides))


def toggle(e, sid, enabled, revision):
    return e.c.post(
        e.url + "/" + sid + "/toggle", json={"enabled": enabled, "revision": revision}
    )


def force_due(e, sid):
    with e.connect(write=True) as db:
        db.execute(
            "UPDATE replay_schedules SET next_at='2001-01-01T00:00:00+00:00' WHERE id=?",
            (sid,),
        )


def test_same_operation_cannot_silently_move_first_replay_or_hide_invalid_time(setup):
    e = setup
    original = ok(create(e))
    assert (
        create(e, first_at=(e.at + timedelta(minutes=1)).isoformat()).status_code == 409
    )
    assert create(e, first_at="").status_code == 409
    assert create(e, first_at="not-a-date").status_code == 422
    assert create(e, first_at="2099-01-01T00:00").status_code == 422
    assert create(e, minutes=20).status_code == 409
    assert ok(create(e, first_at=e.at.isoformat().replace("+00:00", "Z"))) == original
    assert (
        ok(create(e, first_at=e.at.astimezone(UTC).isoformat(timespec="milliseconds")))
        == original
    )
    (row,) = items(e)
    assert row["operation"] == e.body["operation"] and row["revision"] == 1
    assert (
        row["id"] == original["id"]
        and row["first_at"] == row["next_at"] == e.body["first_at"]
    )
    with e.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.schedule'"
            ).fetchone()[0]
            == 1
        )


def test_first_replay_binding_survives_execution_restart_and_late_retry(
    setup, monkeypatch
):
    e = setup
    original = ok(create(e))
    force_due(e, original["id"])
    assert replay_engine.schedule_once(e.connect)
    (row,) = items(e)
    assert row["last_job"] and row["next_at"] != e.body["first_at"]
    monkeypatch.setattr(
        voice_replay, "now", lambda: (e.at + timedelta(days=1)).isoformat()
    )
    with client_for(
        create_app(Path(e.app.state.tmpdir.name) / "test.sqlite3", testing=True)
    ) as restarted:
        assert ok(restarted.post(e.url, json=e.body)) == original
        assert (
            restarted.post(
                e.url, json=dict(e.body, first_at=row["next_at"])
            ).status_code
            == 409
        )
        assert (
            restarted.post(
                e.url, json=dict(e.body, operation="other-operation")
            ).status_code
            == 422
        )
    assert items(e) == [row]


def test_schedule_controls_cannot_reactivate_or_postpone_after_a_lost_receipt(setup):
    e = setup
    sid = ok(create(e))["id"]
    (initial,) = items(e)
    assert ok(toggle(e, sid, True, 1))["ok"] and items(e) == [initial]
    assert ok(toggle(e, sid, False, 1))["ok"]
    (off,) = items(e)
    assert off["revision"] == 2 and not off["enabled"]
    assert ok(toggle(e, sid, False, 1))["ok"] and items(e) == [off]
    assert ok(toggle(e, sid, True, 2))["ok"]
    (on,) = items(e)
    assert on["revision"] == 3 and on["enabled"]
    assert on["next_at"] == e.body["first_at"]
    assert ok(toggle(e, sid, True, 2))["ok"] and items(e) == [on]
    assert ok(toggle(e, sid, False, 3))["ok"]
    assert toggle(e, sid, True, 2).status_code == 409
    assert toggle(e, sid, False, 1).status_code == 409
    assert not items(e)[0]["enabled"]
    assert ok(create(e))["id"] == sid and not items(e)[0]["enabled"]
    force_due(e, sid)
    assert not replay_engine.schedule_once(e.connect)
    with e.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.schedule.toggle'"
            ).fetchone()[0]
            == 3
        )


def test_schedule_duplicate_submission_and_workers_produce_one_coherent_report(setup):
    e = setup

    def submit(_):
        with client_for(e.app) as c:
            return ok(c.post(e.url, json=dict(e.body, first_at="")))["id"]

    with ThreadPoolExecutor(2) as pool:
        sid, other = pool.map(submit, range(2))
        assert sid == other
        (row,) = items(e)
        assert row["first_at"] == "" and row["last_job"] is None
        assert create(e, first_at=row["next_at"]).status_code == 409
        call(e.c, e.contract, "SCHEDULE-TWO")
        force_due(e, sid)
        assert sorted(
            pool.map(lambda _: replay_engine.schedule_once(e.connect), range(2))
        ) == [False, True]
    job = items(e)[0]["last_job"]
    assert job
    force_due(e, sid)
    assert replay_engine.schedule_once(e.connect)
    assert items(e)[0]["last_job"] == job and "跳过" in items(e)[0]["error"]
    drain(e.connect)
    view = ok(e.c.get(e.base + "/" + job))["task"]
    assert view["source"] == "schedule" and view["parent_id"] == e.body["template_id"]
    assert (
        view["total"] == view["summary"]["calls"] == 2 and view["status"] == "completed"
    )
    assert view["report"] and "共 2 通" in view["report"]
    assert ok(e.c.get(e.base))["total"] == 2
    assert not replay_engine.deliver_once(e.connect)
    with client_for(e.app, tenant="hl") as other_tenant:
        assert other_tenant.get(e.url).status_code in (403, 404)
        assert other_tenant.get(e.base + "/" + job).status_code in (403, 404)


def test_legacy_schedule_does_not_guess_first_time_from_the_next_run(setup):
    e = setup
    sid = ok(create(e))["id"]
    with e.connect(write=True) as db:
        db.execute("DELETE FROM replay_schedule_receipts WHERE schedule=?", (sid,))
    (row,) = items(e)
    assert row["first_at"] is None
    assert create(e).status_code == 409
    assert items(e) == [row]
    assert ok(toggle(e, sid, False, row["revision"]))["ok"]
    assert not items(e)[0]["enabled"]
