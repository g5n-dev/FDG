"""Consent and queued delivery stay bound to the recipient reviewed by the sender."""

import hashlib
import json
import socket
from types import SimpleNamespace

import pytest

from fdg import replay_engine as engine
from fdg import replay_notify as notify
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project


@pytest.fixture
def box(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    app = fresh_app()
    c = client_for(app)
    target = notify._Bot(
        kind="feishu", id="slot", name="合成群", token="synthetic-first"
    )
    channels = {"slot": target}
    posted = []

    def no_network(*args, **kwargs):
        pytest.fail("This test disables external transport")

    def mock_post(channel, message, delivery_id):
        posted.append(
            ("first" if channel.token == target.token else "second", delivery_id)
        )

    def replace():
        channels["slot"] = target.model_copy(update={"token": "synthetic-second"})

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    monkeypatch.setattr(notify, "_post", mock_post)
    monkeypatch.setattr(notify, "_email", no_network)
    monkeypatch.setattr(
        notify, "_live", lambda tenant: channels if tenant == "jc" else {}
    )
    try:
        contract = project(c)
        call(c, contract, "SYN-08")
        path = cycles(contract).removesuffix("/cycles") + "/replays"
        yield SimpleNamespace(
            c=c,
            db=app.state.connect,
            base=path,
            posted=posted,
            replace=replace,
            contract=contract,
        )
    finally:
        c.close()
        app.state.tmpdir.cleanup()


def drain(b, ident):
    for _ in range(12):
        if not engine.run_once(b.db):
            break
    view = ok(b.c.get(b.base + "/" + ident))
    assert view["task"]["status"] == "completed", view["task"]["error"]
    assert view["task"]["verdict"] == "pass"
    return view


def confirmation_ids(client, path):
    return {
        channel["id"]: channel["confirmation_id"]
        for channel in ok(client.get(path))["channels"]
        if channel["mode"] == "live"
    }


def start(b, channels=()):
    return ok(
        b.c.post(
            b.base,
            json={
                "operation": "initial-replay-08",
                "name": "合成排程",
                "checks": ["timing"],
                "max_risk_rate": 100,
                "channels": list(channels),
                "confirmation_ids": confirmation_ids(b.c, b.base),
                "confirm_live": True,
            },
        )
    )["id"]


def subscribe(b, event="all"):
    ok(
        b.c.post(
            b.base + "/subscriptions",
            json={
                "channel_id": "slot",
                "event": event,
                "confirm_live": True,
                "confirmation_id": confirmation_ids(b.c, b.base)["slot"],
            },
        )
    )
    return ok(b.c.get(b.base))["subscriptions"][0]


def plan(b, template):
    return ok(
        b.c.post(
            b.base + "/schedules",
            json={
                "operation": "schedule-08",
                "template_id": template,
                "confirmation_ids": confirmation_ids(b.c, b.base + "/schedules"),
                "minutes": 5,
                "confirm_live": True,
            },
        )
    )["id"]


def scheduled(b, sid):
    with b.db(write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_schedules SET next_at='2000-01-01' WHERE id=?", (sid,)
            ).rowcount
            == 1
        )
    assert engine.schedule_once(b.db)
    return ok(b.c.get(b.base + "/schedules"))["items"][0]


def deliver(b, ident, expected):
    assert engine.deliver_once(b.db)
    assert not engine.deliver_once(b.db)
    view = ok(b.c.get(b.base + "/" + ident))
    assert len(view["deliveries"]) == 1
    assert not any(
        marker in json.dumps(view)
        for marker in ("synthetic-first", "synthetic-second", "binding_digest")
    )
    assert view["deliveries"][0]["status"] == expected
    if expected != "sent":
        assert not b.posted


@pytest.mark.parametrize(
    "event",
    [
        "stable",
        "change_filter",
        "binding_after_queue",
        "binding_before_due",
        "unsubscribe",
    ],
)
def test_scheduled_delivery_rechecks_subscription_before_dispatch(box, event):
    b = box
    seed = start(b)
    drain(b, seed)
    sub = subscribe(b)
    sid = plan(b, seed)
    if event == "binding_before_due":
        b.replace()
    job = scheduled(b, sid)["last_job"]
    view = drain(b, job)
    assert view["task"]["source"] == "schedule"
    if event == "change_filter":
        assert subscribe(b, "attention")["event"] == "attention"
    elif event == "binding_after_queue":
        b.replace()
    elif event == "unsubscribe":
        ok(b.c.post(b.base + "/subscriptions/" + sub["id"] + "/delete", json={}))
    deliver(b, job, "sent" if event == "stable" else "failed")
    if event == "stable":
        assert len(b.posted) == 1 and b.posted[0][0] == "first"


@pytest.mark.parametrize(
    "event", ["before_report", "after_queue", "manual", "direct_and_sub"]
)
def test_direct_delivery_is_bound_to_confirmed_target(box, event):
    b = box
    if event == "direct_and_sub":
        subscribe(b)
    task = start(b, [] if event == "manual" else ["slot"])
    if event == "before_report":
        b.replace()
    drain(b, task)
    if event == "manual":
        body = {
            "channel_id": "slot",
            "operation": "manual-08",
            "confirm_live": True,
            "confirmation_id": confirmation_ids(b.c, b.base)["slot"],
        }
        ok(b.c.post(b.base + "/" + task + "/notify", json=body))
        b.replace()
        ok(b.c.post(b.base + "/" + task + "/notify", json=body))
    elif event == "after_queue":
        b.replace()
    elif event == "direct_and_sub":
        subscribe(b, "attention")
    deliver(b, task, "sent" if event == "direct_and_sub" else "failed")
    if event == "direct_and_sub":
        assert len(b.posted) == 1 and b.posted[0][0] == "first"


def test_rebound_template_pauses_schedule_before_job_creation(box):
    b = box
    task = start(b, ["slot"])
    drain(b, task)
    deliver(b, task, "sent")
    b.posted.clear()
    sid = plan(b, task)
    b.replace()
    item = scheduled(b, sid)
    assert not item["enabled"] and not item["last_job"] and item["error"]
    assert not engine.run_once(b.db) and not engine.deliver_once(b.db)
    assert not b.posted
    url = b.base + "/schedules/" + sid + "/toggle"
    action = {"enabled": True, "revision": item["revision"]}
    assert b.c.post(url, json=action).status_code == 409
    ok(
        b.c.post(
            url,
            json=dict(
                action,
                confirm_live=True,
                confirmation_ids=confirmation_ids(b.c, b.base + "/schedules"),
            ),
        )
    )
    resumed = scheduled(b, sid)
    assert resumed["enabled"] and resumed["last_job"]
    drain(b, resumed["last_job"])
    deliver(b, resumed["last_job"], "sent")
    assert len(b.posted) == 1 and b.posted[0][0] == "second"


@pytest.mark.parametrize(
    "key,expected", [("slot", "failed"), ("preview-feishu", "preview")]
)
def test_legacy_outbox_without_target_binding(box, key, expected):
    task = start(box, [key])
    drain(box, task)
    with box.db(write=True) as db:
        db.execute("DELETE FROM replay_recipients")
    deliver(box, task, expected)


def test_attention_includes_failure_after_passing_score(box, monkeypatch):
    subscribe(box, "attention")
    task = start(box)
    render = engine.report

    def fail_report(doc):
        if doc["status"] == "running" and doc["stage"] == "report":
            raise ValueError("synthetic rendering error")
        return render(doc)

    monkeypatch.setattr(engine, "report", fail_report)
    for _ in range(12):
        if not engine.run_once(box.db):
            break
    view = ok(box.c.get(box.base + "/" + task))
    assert view["task"]["status"] == "failed"
    assert view["task"]["verdict"] == "pass"
    assert len(view["deliveries"]) == 1
    assert "执行失败" in view["deliveries"][0]["text"]
    assert "合同 V1" in view["deliveries"][0]["text"]
    deliver(box, task, "sent")
    assert len(box.posted) == 1 and box.posted[0][0] == "first"


@pytest.mark.parametrize("queued_before_revision", [True, False])
def test_contract_rollover_keeps_scheduled_and_live_reports_distinct(
    box, monkeypatch, queued_before_revision
):
    """A late V1 result and the same V2 score must remain distinguishable."""
    b = box
    messages = {}

    def capture(channel, message, key):
        assert channel.id == "slot" and key not in messages
        messages[key] = message

    monkeypatch.setattr(notify, "_post", capture)
    seed = start(b)
    drain(b, seed)
    subscribe(b)
    sid = plan(b, seed)

    def scheduled_result():
        job = scheduled(b, sid)["last_job"]
        view = drain(b, job)
        assert view["task"]["parent_id"] == seed
        assert view["task"]["source"] == "schedule"
        return view

    if queued_before_revision:
        old = scheduled_result()
    body = {
        k: v
        for k, v in b.contract.items()
        if k not in {"project_id", "version", "actor", "created_at", "demo"}
    }
    revised = ok(
        b.c.post(
            b.base.rsplit("/", 2)[0],
            json={**body, "operation": "delivery-version-2", "previous": 1},
        )
    )
    assert revised["version"] == 2
    call(b.c, revised, "SYN-NEW")
    new_base = cycles(revised).removesuffix("/cycles") + "/replays"
    assert not ok(b.c.get(new_base))["subscriptions"]
    assert not ok(b.c.get(new_base + "/schedules"))["items"]
    if not queued_before_revision:
        old = scheduled_result()
    data = {
        "name": "换版样本",
        "operation": "new-version-replay",
        "channels": ["slot"],
        "checks": ["timing"],
        "max_risk_rate": 100,
        "confirm_live": True,
        "confirmation_ids": confirmation_ids(b.c, b.base),
    }
    assert b.c.post(new_base, json=data).status_code == 409
    data["confirmation_ids"] = confirmation_ids(b.c, new_base)
    new_id = ok(b.c.post(new_base, json=data))["id"]
    current = drain(SimpleNamespace(c=b.c, db=b.db, base=new_base), new_id)
    assert not messages
    assert engine.deliver_once(b.db) and engine.deliver_once(b.db)
    assert not engine.deliver_once(b.db)
    assert len(messages) == 2
    for version, path, view in [(1, b.base, old), (2, new_base, current)]:
        task = view["task"]
        assert task["summary"]["calls"] == task["total"] == 1
        assert task["contract_version"] == version
        with b.db() as db:
            assert [
                tuple(row)
                for row in db.execute(
                    """SELECT j.tenant,j.project,j.ver,c.contract_version
                   FROM replay_jobs j JOIN replay_members m ON m.job=j.id
                   JOIN voice_calls c ON c.sequence=m.pos WHERE j.id=?""",
                    (task["id"],),
                )
            ] == [("jc", revised["project_id"], version, version)]
        refreshed = ok(b.c.get(path + "/" + task["id"]))
        (notice,) = refreshed["deliveries"]
        assert notice["status"] == "sent"
        key = hashlib.sha256(f"jc\0slot\0{notice['id']}".encode()).hexdigest()
        assert messages[key] == {"title": notice["title"], "text": notice["text"]}
        assert notice["text"] == task["report"] == refreshed["task"]["report"]
        assert all(
            marker not in notice["text"]
            for marker in (
                task["id"],
                revised["project_id"],
                "SYN-",
                "换版样本",
                "到哪了",
            )
        )
    assert old["task"]["report"] != current["task"]["report"]
    for version, view in [(1, old), (2, current)]:
        assert f"合同 V{version}" in view["task"]["report"]
