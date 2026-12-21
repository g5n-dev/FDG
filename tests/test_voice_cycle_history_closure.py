"""Stable cursor pagination keeps the live retest separate from frozen pages."""

from contextlib import closing

from tests.support import client_for
from tests.test_voice_correction_chain import change_scope
from tests.test_voice_cycles import (
    call,
    close,
    cycles,
    ok,
    project,
    proposal,
)
from tests.test_voice_cycles import setup as cycle_setup

setup = cycle_setup


def test_cycle_history_cursor_survives_rollover_without_offset_drift(setup):
    app, c, doc, url = setup
    call(c, doc, "baseline")
    ids = []
    for i in range(6):
        row = ok(c.post(url, json=proposal(operation=f"cycle-slot-{i}")))
        ids.append(row["id"])
        if i < 5:
            ok(c.post(close(row)))
    first = ok(c.get(url, params={"limit": 2}))
    assert first.get("before") == ids[4]
    ok(c.post(close(row)))
    latest = ok(c.post(url, json=proposal(operation="another-live-cycle")))
    cursor = first["before"]
    seen = first["items"][:]
    with app.state.connect() as db:
        count = db.execute("SELECT count(*) FROM events").fetchone()[0]
    for idx in [2, 0]:
        page = ok(c.get(url, params={"limit": 2, "before": cursor}))
        assert page["active_cycle"] == latest
        assert not any(r["active"] for r in page["items"])
        seen.extend(page["items"])
        cursor = page.get("before")
        assert cursor == (ids[idx] if idx else None)
    assert [r["id"] for r in seen] == ids[::-1]
    assert ok(c.get(url))["items"][0] == latest
    assert ok(c.get(url, params={"offset": 1, "limit": 1}))["items"][0]["id"] == ids[-1]
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == count


def test_cycle_history_cursor_checks_project_version_role_and_current_scope(setup):
    app, c, doc, url = setup
    call(c, doc, "baseline")
    old = ok(c.post(url, json=proposal()))
    ok(c.post(close(old)))
    current = ok(c.post(url, json=proposal(operation="cycle-current")))
    query = {"before": current["id"]}
    other = project(
        c, name="独立项目", operation="next-project-01", contract_no="VC-02"
    )
    assert c.get(cycles(other), params=query).status_code == 409
    assert c.get(url, params={"before": "cycle_missing"}).status_code == 409
    assert c.get(url, params={**query, "offset": 1}).status_code == 422
    assert c.get(url, params={"before": "bad"}).status_code == 422
    assert c.get(cycles({**doc, "version": 2}), params=query).status_code == 404
    body = {
        k: v
        for k, v in doc.items()
        if k not in {"project_id", "version", "actor", "created_at", "demo"}
    }
    revised = ok(
        c.post(
            url.rsplit("/", 2)[0],
            json={**body, "operation": "history-version-2", "previous": 1},
        )
    )
    assert revised["version"] == 2
    assert c.get(cycles(revised), params=query).status_code == 409
    assert ok(c.get(cycles(revised)))["items"] == []
    for role, tenant, code in [("owner", "jc", 403), ("fde", "hl", 404)]:
        with closing(client_for(app, role, tenant)) as viewer:
            assert viewer.get(url, params=query).status_code == code
    change_scope(app, "io")
    masked = ok(c.get(url, params=query))
    assert masked["scope_restricted"] and len(masked["items"]) == 1
    for row in [masked["active_cycle"], *masked["items"]]:
        assert row["restricted"] and row["status"] == "unknown"
        assert row["observation"] is row["baseline"] is None
    change_scope(app, "full")
    restored = ok(c.get(url, params=query))
    assert restored["active_cycle"] == current
    assert restored["items"][0]["id"] == old["id"]
    assert restored["items"][0]["baseline"] == old["baseline"]
    assert restored["items"][0]["status"] == "unknown"
    assert restored["active_cycle"]["status"] == "collecting"
    closed = ok(c.post(close(current)))
    assert closed["status"] == "unknown" and not closed["active"]
    assert (
        ok(c.post(url + "/receipt", json={"cycle_id": current["id"]}))["cycle"]
        == closed
    )
