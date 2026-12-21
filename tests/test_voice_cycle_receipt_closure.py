"""Operation-scoped reconciliation of a voice retest, including late closes."""

from contextlib import closing
from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_voice_correction_chain import change_scope
from tests.test_voice_cycles import (
    call,
    close,
    cycles,
    ok,
    project,
    proposal,
    setup as cycle_setup,
)

setup = cycle_setup


def counts(app):
    with app.state.connect() as db:
        return tuple(
            db.execute("SELECT count(*) FROM " + name).fetchone()[0]
            for name in ("voice_cycles", "voice_cycle_members", "agent_ops", "events")
        )


def test_cycle_receipt_finds_the_closed_original_despite_same_title_and_restart(setup):
    app, c, doc, url = setup
    call(c, doc, "baseline", False)
    key = {"operation": "cycle-test-01"}
    empty = counts(app)
    assert ok(c.post(url + "/receipt", json=key)) == {**key, "cycle": None}
    assert counts(app) == empty
    started = ok(c.post(url, json=proposal(min_new_calls=1)))
    call(c, doc, "after")
    original = ok(c.post(close(started)))
    assert original["status"] == "pass" and original["closed_at"]
    new = ok(c.post(url, json=proposal(operation="cycle-test-02", min_new_calls=1)))
    call(c, doc, "after-two", False)
    latest = ok(c.get(url))["items"][0]
    assert latest["id"] == new["id"] and latest["status"] == "fail" and latest["active"]
    restart = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with closing(client_for(restart)) as other:
        before = counts(restart)
        for lookup in (key, {"cycle_id": original["id"]}):
            assert ok(other.post(url + "/receipt", json=lookup)) == {
                **lookup,
                "cycle": original,
            }
        assert (
            ok(other.post(url + "/receipt", json={"cycle_id": new["id"]}))["cycle"]
            == latest
        )
        assert counts(restart) == before
        assert ok(other.get(url))["items"] == [latest, original]


@pytest.mark.parametrize("lookup", ["start", "close"])
def test_cycle_receipt_revalidates_contract_actor_and_frozen_visibility(setup, lookup):
    app, c, doc, url = setup
    raw = call(c, doc, "baseline")
    started = ok(c.post(url, json=proposal()))
    body = (
        {"operation": "cycle-test-01"}
        if lookup == "start"
        else {"cycle_id": started["id"]}
    )
    other = project(
        c, name="独立服务台", operation="next-project-01", contract_no="VC-02"
    )
    target = url + "/receipt"
    assert c.post(cycles(other) + "/receipt", json=body).status_code == 404
    assert (
        c.post(cycles({**doc, "version": 2}) + "/receipt", json=body).status_code == 404
    )
    for role, tenant, code in [
        ("owner", "jc", 403),
        ("expert1", "jc", 403),
        ("fde", "hl", 404),
    ]:
        with closing(client_for(app, role, tenant)) as viewer:
            assert viewer.post(target, json=body).status_code == code
    for invalid in (
        {},
        {"operation": "bad"},
        {"operation": "cycle-test-01", "cycle_id": started["id"]},
        {**body, "tenant": "jc"},
    ):
        assert c.post(target, json=invalid).status_code == 422
    change_scope(app, "io")
    assert c.post(target, json=body).status_code == 403
    change_scope(app, "full")
    assert ok(c.post(target, json=body))["cycle"] == started
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
                (raw["sample_id"],),
            ).rowcount
            == 1
        )
    before = counts(app)
    hidden = ok(c.post(target, json=body))["cycle"]
    assert hidden["restricted"] and hidden["status"] == "unknown"
    assert hidden["baseline"] is hidden["observation"] is None
    assert counts(app) == before


def test_cycle_history_does_not_hide_active_cycle_when_clock_moves_back(
    setup, monkeypatch
):
    from fdg import voice_cycles

    app, c, doc, url = setup
    call(c, doc, "base")
    monkeypatch.setattr(voice_cycles, "now", lambda: "2026-05-10T01:05:00+00:00")
    first = ok(c.post(url, json=proposal()))
    ok(c.post(close(first)))
    marker = ok(c.post(url, json=proposal(operation="other-time-01")))
    ok(c.post(close(marker)))
    monkeypatch.setattr(voice_cycles, "now", lambda: "2026-05-10T01:01:00+00:00")
    current = ok(c.post(url, json=proposal(operation="rollback-clock-02")))
    rows = [
        ok(c.get(url, params={"offset": i, "limit": 1}))["items"][0] for i in range(3)
    ]
    assert [r["id"] for r in rows] == [current["id"], marker["id"], first["id"]]
    assert rows[0]["active"] and not any(r["active"] for r in rows[1:])


@pytest.mark.parametrize("mode", ["read", "retry"])
def test_cycle_receipt_rejects_a_different_frozen_action_after_recovery(setup, mode):
    app, c, doc, url = setup
    call(c, doc, "baseline")
    original = ok(c.post(url, json=proposal()))
    ok(c.post(close(original)))
    newer = ok(
        c.post(
            url,
            json=proposal(
                operation="another-cycle", action="核实回访记录后解释维修进度。"
            ),
        )
    )
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE agent_ops SET result=json_object('id',?) WHERE tenant='jc' AND op='cycle-test-01'",
                (newer["id"],),
            ).rowcount
            == 1
        )
    before = counts(app)
    r = (
        c.post(url + "/receipt", json={"operation": "cycle-test-01"})
        if mode == "read"
        else c.post(url, json=proposal())
    )
    assert r.status_code == 409 and newer["action"] not in r.text
    assert counts(app) == before
    assert ok(c.get(url))["items"][0] == newer


def test_cycle_recovery_cannot_substitute_a_newer_identical_receipt(setup):
    app, c, doc, url = setup
    call(c, doc, "baseline")
    original = ok(c.post(url, json=proposal()))
    ok(c.post(close(original)))
    second = ok(c.post(url, json=proposal(operation="repeat-action")))
    with app.state.connect(write=True) as db:
        assert (
            db.execute("""UPDATE agent_ops SET result=(SELECT result FROM agent_ops WHERE tenant='jc' AND op='repeat-action')
                           WHERE tenant='jc' AND op='cycle-test-01'""").rowcount
            == 1
        )
    before = counts(app)
    assert (
        c.post(url + "/receipt", json={"operation": "cycle-test-01"}).status_code == 409
    )
    assert c.post(url, json=proposal()).status_code == 409
    assert (
        ok(c.post(url + "/receipt", json={"operation": "repeat-action"}))["cycle"]
        == second
    )
    assert counts(app) == before
