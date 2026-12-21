"""Tenant mode transitions must fence both historical and deferred business alerts."""

from contextlib import ExitStack
from types import SimpleNamespace

import pytest

from fdg import replay_metrics as metrics
from fdg.main import create_app
from tests.support import client_for
from tests.test_replay_metrics import add, drain, settings, sub
from tests.test_voice_cycles import call, cycles, ok, project
from tests.test_voice_quality import edit, save

BUSINESS = {"autonomous_rate", "resolution_rate"}


@pytest.fixture
def scope(tmp_path, monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    path = tmp_path / "scope.sqlite3"
    sent = []

    def preview(tenant, channel, message, key, **kwargs):
        assert channel == "preview-email"
        sent.append((tenant, key))
        return {"status": "preview", "detail": "本地模拟"}

    monkeypatch.setattr(metrics.replay_notify, "deliver", preview)
    app = create_app(path, testing=True)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id IN ('jc','hl')")
    with ExitStack() as stack:

        def open_contract(tenant="jc", old=None):
            current = create_app(path, testing=True) if old else app
            client = client_for(current, "fde", tenant)
            stack.callback(client.close)
            contract = (
                old.contract
                if old
                else project(
                    client,
                    guards=[
                        {"key": "resolution_rate", "threshold": 80},
                        {"key": "transfer_rate", "threshold": 10},
                    ],
                )
            )
            base = cycles(contract).removesuffix("/cycles")
            return SimpleNamespace(
                c=client,
                contract=contract,
                connect=current.state.connect,
                url=base + "/replays/metrics",
                base=base,
            )

        yield open_contract, sent


def mode(env, value):
    with env.connect(write=True) as db:
        assert (
            db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (value,)).rowcount
            == 1
        )


def events(env):
    with env.connect() as db:
        return db.execute(
            "SELECT * FROM replay_metric_events ORDER BY rowid"
        ).fetchall()


def setup_crossing(env):
    call(env.c, env.contract, "base")
    for key in BUSINESS:
        add(env, key, "lt", 75)
    add(env, "turns", "gte", 1)
    raw = call(env.c, env.contract, "SAME-X14", False)
    assert call(env.c, env.contract, "SAME-X14", False)["id"] == raw["id"]
    form = edit(env.c, raw)
    assert save(env.c, raw, form)["revision"] == save(env.c, raw, form)["revision"] == 1
    return raw


@pytest.mark.parametrize("restore_first", [False, True])
def test_scope_change_fences_pending_and_queued_across_restart(scope, restore_first):
    open_contract, sent = scope
    jc, hl = open_contract(), open_contract("hl")
    assert setup_crossing(jc)["id"] != setup_crossing(hl)["id"]
    assert jc.c.get(hl.url).status_code == hl.c.get(jc.url).status_code == 404
    original = events(jc)
    assert len(original) == 6 and all(r["status"] == "pending" for r in original)
    queued = next(
        r for r in original if r["tenant"] == "jc" and r["metric"] in BUSINESS
    )
    assert metrics._process(jc.connect, queued)
    assert sum(r["status"] == "queued" for r in events(jc)) == 2
    call(jc.c, jc.contract, "pending", False)
    assert (
        sum(
            r["status"] == "pending" and r["tenant"] == "jc" and r["metric"] in BUSINESS
            for r in events(jc)
        )
        == 2
    )
    mode(jc, "io")
    if restore_first:
        mode(jc, "full")
    jc = open_contract(old=jc)
    drain(jc)
    assert set(sent) == {
        (r["tenant"], r["id"])
        for r in original
        if r["tenant"] == "hl" or r["metric"] == "turns"
    }
    assert len(sent) == 4
    revoked = [r for r in events(jc) if r["tenant"] == "jc" and r["metric"] in BUSINESS]
    assert len(revoked) == 4 and all(
        r["status"] == "cancelled" and r["value"] is None for r in revoked
    )
    assert {r["metric"] for r in settings(hl)["recent"]} == BUSINESS | {"turns"}
    mode(jc, "full")
    assert not metrics.deliver_once(open_contract(old=jc).connect)
    assert len(sent) == 4


def test_scope_filters_history_catalog_and_resubscription_but_allows_cancel(scope):
    open_contract, sent = scope
    jc = open_contract()
    raw = setup_crossing(jc)
    drain(jc)
    history = settings(jc)["recent"]
    assert len(history) == len(sent) == 3
    assert [r["value"] for r in history if r["metric"] in BUSINESS] == [50, 50]
    mode(jc, "io")
    assert ok(jc.c.get(jc.base))["report"]["north_star"]["value"] is None
    reduced = ok(jc.c.get(jc.url, params={"call_id": raw["id"]}))
    assert not BUSINESS.intersection(m["key"] for m in reduced["metrics"])
    assert [r["metric"] for r in reduced["recent"]] == ["turns"]
    paused = [s for s in reduced["items"] if s["metric"] in BUSINESS]
    assert len(paused) == 2 and all(
        s["restricted"] and not s["events"] and not s["last_status"] for s in paused
    )
    for key in BUSINESS:
        for target in ["preview-email", metrics.WORKBENCH]:
            response = jc.c.post(jc.url, json=sub(key, "lt", 75, target))
            assert response.status_code == 403
    ok(jc.c.post(jc.url + "/" + paused[0]["id"] + "/delete"))
    add(jc, "transfer_rate", "gt", 10)
    call(jc.c, jc.contract, "restricted", None, transferred=True)
    pending = [r for r in events(jc) if r["status"] == "pending"]
    assert [r["metric"] for r in pending] == ["transfer_rate"]
    mode(jc, "full")
    jc = open_contract(old=jc)
    drain(jc)
    restored = settings(jc)
    assert len(sent) == 4 and sent[-1] == ("jc", pending[0]["id"])
    assert restored["recent"][1:] == history
    assert paused[0]["id"] not in {s["id"] for s in restored["items"]}


@pytest.mark.parametrize("staged", [False, True])
def test_legacy_queue_is_fenced_on_upgrade_and_only_new_crossing_alerts(scope, staged):
    open_contract, sent = scope
    jc = open_contract()
    call(jc.c, jc.contract, "base")
    add(jc, "autonomous_rate", "lt", 75)
    call(jc.c, jc.contract, "legacy-crossing", False)
    (event,) = events(jc)
    if staged:
        assert metrics._process(jc.connect, event)
    # Recreate the old schema and a tenant already in conversation-only mode
    # when the first upgraded process opens the file.
    with jc.connect(write=True) as db:
        db.execute("DROP TRIGGER replay_metric_scope_reduced")
    mode(jc, "io")
    assert events(jc)[0]["status"] == ("queued" if staged else "pending")
    jc = open_contract(old=jc)
    (revoked,) = events(jc)
    assert revoked["status"] == "cancelled" and revoked["value"] is None
    mode(jc, "full")
    assert not metrics.deliver_once(jc.connect) and sent == []
    for name in ("recovery-a", "recovery-b"):
        call(jc.c, jc.contract, name)
    drain(jc)
    assert not sent
    new = call(jc.c, jc.contract, "fresh-crossing", False)
    drain(jc)
    (receipt,) = settings(jc)["recent"]
    assert receipt["value"] == 60 and receipt["call_id"] == new["id"]
    assert sent == [("jc", receipt["id"])]


def test_inflight_evaluation_cannot_requeue_after_full_io_full(scope, monkeypatch):
    open_contract, sent = scope
    jc = open_contract()
    call(jc.c, jc.contract, "base")
    add(jc, "autonomous_rate", "lt", 75)
    call(jc.c, jc.contract, "mid-evaluation", False)
    (event,) = events(jc)
    evaluated = []
    evaluate = metrics._evaluate

    def interrupt(db, source, batch):
        matches = evaluate(db, source, batch)
        evaluated.append(matches[event["id"]][0])
        # A second connection commits both changes before the read snapshot
        # is applied. The worker must only claim a still-pending event.
        mode(jc, "io")
        mode(jc, "full")
        return matches

    monkeypatch.setattr(metrics, "_evaluate", interrupt)
    assert metrics.deliver_once(jc.connect)
    assert evaluated == [50] and sent == []
    (revoked,) = events(jc)
    assert revoked["id"] == event["id"] and revoked["status"] == "cancelled"
    assert revoked["value"] is None and not settings(jc)["recent"]
    assert not metrics.deliver_once(open_contract(old=jc).connect)


def test_obsolete_metric_can_be_removed_without_sending_its_queued_receipt(scope):
    open_contract, sent = scope
    jc = open_contract()
    sid = add(jc, "autonomous_rate", "lt", 75)
    call(jc.c, jc.contract, "old-schema", False)
    (event,) = events(jc)
    assert metrics._process(jc.connect, event)
    with jc.connect(write=True) as db:
        db.execute("UPDATE replay_metric_subs SET metric='retired_metric'")
        db.execute("UPDATE replay_metric_events SET metric='retired_metric'")
    drain(jc)
    assert not sent and events(jc)[0]["status"] == "cancelled"
    listing = settings(jc)
    assert not listing["recent"]
    (stale,) = listing["items"]
    assert stale["id"] == sid and stale["label"] == "历史指标已不可用"
    ok(jc.c.post(jc.url + "/" + sid + "/delete"))
    assert not settings(jc)["items"]
