"""An FDE may confirm only the proposal, scope and revision they reviewed."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest
from fastapi.testclient import TestClient

from fdg.result_access import set_access
from tests.support import client_for, fresh_app
from tests.test_capabilities import PENDING, TIME, commit, request_body, sample
from tests.test_optimization import ok
from tests.test_result_grant_closure import BODY, change
from tests.test_surface_scope_closure import propose


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as c, client_for(app, "admin") as admin:
            yield app, c, admin
    finally:
        app.state.tmpdir.cleanup()


def read(c, path):
    response = ok(c.get(path))
    spec = response["message"]["createSurface"]
    operation = next(n for n in spec["components"] if n["id"] == "create")["action"][
        "event"
    ]["context"]["operationId"]
    return response, {
        "version": "1.0",
        "action": {
            "name": "createCase",
            "sourceComponentId": "create",
            "surfaceId": spec["surfaceId"],
            "timestamp": TIME,
            "context": {"operationId": operation, "reason": "合成复核依据"},
        },
    }


def send(c, path, body):
    return c.post(path + "/actions", json=body)


def counts(app):
    with app.state.connect() as db:
        return tuple(
            db.execute(
                "SELECT COUNT(*) FROM " + table + " WHERE tenant='jc' " + extra
            ).fetchone()[0]
            for table, extra in (
                ("cases", ""),
                ("case_updates", ""),
                ("agent_ops", "AND caller='surface'"),
                ("events", "AND action='agent.confirm'"),
            )
        )


def stale_then_retry(scene, path, original):
    app, c, _ = scene
    assert send(c, path, original).status_code == 409
    assert counts(app) == (0, 0, 0, 0)
    view, current = read(c, path)
    assert not view["receipt"] and current != original and read(c, path)[1] == current
    assert send(c, path, original).status_code == 409
    assert counts(app) == (0, 0, 0, 0)

    def confirm(_):
        with client_for(app) as other:
            return ok(send(other, path, current))

    with ThreadPoolExecutor(2) as pool:
        one, two = pool.map(confirm, range(2))
    assert one == two == ok(c.get(path))["receipt"]
    case = ok(c.get("/api/cases", params={"id": one["case_id"]}))[0]
    assert case["sample_id"] == view["sample_id"] and case["state"] == "new"
    assert counts(app) == (1, 1, 1, 1)
    return view


@pytest.mark.parametrize("mutation", ["tenant", "target", "rebind", "replace"])
def test_confirmation_rechecks_source_scope_and_binding(scene, mutation):
    app, c, _ = scene
    sid = commit(c, request_body(sample()))["first_sample"]
    path = propose(c, sid)
    view, body = read(c, path)
    assert "已提供对话及业务资料" in str(view)
    with app.state.connect(write=True) as db:
        cur = db.execute(
            {
                "tenant": "UPDATE tenants SET mode='io' WHERE id='jc'",
                "target": "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'",
                "rebind": "UPDATE targets SET config='{}' || ' ' WHERE tenant='jc' AND id='booking'",
                "replace": "UPDATE targets SET created_at='2026-10-10' WHERE tenant='jc' AND id='booking'",
            }[mutation]
        )
        assert cur.rowcount == 1
    new = stale_then_retry(scene, path, body)
    if mutation in {"tenant", "target"}:
        assert "仅可核对输入输出" in str(new)


@pytest.mark.parametrize("event", ["off", "restore", "operator", "fill"])
def test_confirmation_rechecks_result_grant_and_supplement_without_exposing_it(
    scene, event
):
    app, c, admin = scene
    with app.state.connect(write=True) as db:
        set_access(db, "jc", True)
    source = ok(admin.post("/api/targets", json=BODY))
    sid = commit(c, request_body(sample("R7", events=[]), target=source["id"]))[
        "first_sample"
    ]
    path = propose(c, sid)
    first, body = read(c, path)
    if event == "fill":
        fill = request_body(
            {
                "request_id": "R7",
                "sample_id": sid,
                "sample_revision": 1,
                "replied_at": TIME,
                "events": [PENDING],
            },
            target=source["id"],
        )
        assert commit(c, fill)["first_sample"] == sid
    elif event == "operator":
        with app.state.connect(write=True) as db:
            set_access(db, "jc", False)
    else:
        off = ok(change(admin, source, False))
        if event == "restore":
            ok(change(admin, off, True))
    current = stale_then_retry(scene, path, body)
    for view in (first, current):
        assert view["message"]["createSurface"]["dataModel"]["sample"] == {
            "evidence": "证据 · 仅可核对输入输出"
        }
        assert "PENDING" not in str(view) and "grant_version" not in str(view)


@pytest.mark.parametrize("event", ["revoked", "expired"])
def test_withdrawn_proposer_requires_fresh_review_without_reviving_bot(scene, event):
    app, c, _ = scene
    grant = ok(
        c.post(
            "/api/delegates",
            json={"name": "合成委托", "hours": 1, "scopes": ["surface.propose"]},
        )
    )
    with TestClient(app, headers={"Authorization": "Bearer " + grant["key"]}) as bot:
        path = propose(bot, "MC-01")
        view, old = read(c, path)
        assert not view.get("review_notice")
        assert send(bot, path, old).status_code == 403
        if event == "revoked":
            ok(c.delete("/api/delegates/" + grant["id"]))
        else:
            with app.state.connect(write=True) as db:
                db.execute(
                    "UPDATE delegates SET expires='2000-01-01' WHERE id=?",
                    (grant["id"],),
                )
        assert bot.get("/api/agent/tools").status_code == 401
        reviewed = stale_then_retry(scene, path, old)
        assert "原委托已失效" in reviewed["review_notice"]
        assert bot.get("/api/agent/tools").status_code == 401


def test_confirmation_replay_keeps_real_receipt_but_not_stale_access(scene):
    app, c, _ = scene
    sid = commit(c, request_body(sample()))["first_sample"]
    path = propose(c, sid)
    _, old = read(c, path)
    result = ok(send(c, path, old))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE id='booking' AND tenant='jc'")
    assert ok(send(c, path, old)) == result
    changed = deepcopy(old)
    changed["action"]["context"]["reason"] = "不同内容"
    assert send(c, path, changed).status_code == 409
    current, fresh = read(c, path)
    assert current["receipt"] == result and fresh != old
    assert "已提供对话及业务资料" not in str(current)
    assert send(c, path, fresh).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (sid,),
        )
    assert send(c, path, old).status_code == 404
    assert c.get(path).status_code == 404
    assert counts(app) == (1, 1, 1, 1)


def test_unrelated_changes_do_not_block_an_unchanged_card(scene):
    app, c, _ = scene
    sid = commit(c, request_body(sample()))["first_sample"]
    path = propose(c, sid, "title")
    _, body = read(c, path)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
        set_access(db, "hl", True)
    assert read(c, path)[1] == body
    assert ok(send(c, path, body))["case_id"]
    assert counts(app) == (1, 1, 1, 1)


@pytest.mark.parametrize("scope", ["tenant", "target", "replace"])
def test_restore_does_not_reactivate_an_obsolete_confirmation(scene, scope):
    app, c, _ = scene
    sid = commit(c, request_body(sample()))["first_sample"]
    path = propose(c, sid)
    _, original = read(c, path)
    with app.state.connect(write=True) as db:
        if scope == "tenant":
            for mode in ("io", "full"):
                db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))
        elif scope == "target":
            for mode in ("io", "full"):
                db.execute(
                    "UPDATE targets SET mode=? WHERE tenant='jc' AND id='booking'",
                    (mode,),
                )
        else:
            db.execute(
                "INSERT OR REPLACE INTO targets SELECT * FROM targets WHERE tenant='jc' AND id='booking'"
            )
    stale_then_retry(scene, path, original)


def test_legacy_surface_refresh_and_repeated_app_start_are_safe(scene):
    import json
    from pathlib import Path

    from fdg.main import create_app

    app, c, _ = scene
    sid = commit(c, request_body(sample()))["first_sample"]
    path = propose(c, sid)
    _, old = read(c, path)
    # The previous release returned the stored operation unchanged. Recreate
    # that wire message, keeping the persisted proposal intact.
    with app.state.connect(write=True) as db:
        spec = json.loads(
            db.execute(
                "SELECT spec FROM surfaces WHERE tenant='jc' AND sample_id=?", (sid,)
            ).fetchone()[0]
        )
        button = next(
            n for n in spec["createSurface"]["components"] if n["id"] == "create"
        )
        old["action"]["context"]["operationId"] = button["action"]["event"]["context"][
            "operationId"
        ]
        for table in ("targets", "tenants"):
            for event in ("insert", "update"):
                db.execute(f"DROP TRIGGER surface_{table}_{event}")
        db.execute("DROP TABLE surface_generations")
    root = Path(app.state.tmpdir.name) / "test.sqlite3"
    with client_for(create_app(root, testing=True)) as upgraded:
        assert send(upgraded, path, old).status_code == 409
        _, fresh = read(upgraded, path)
        assert fresh != old and counts(app) == (0, 0, 0, 0)
    with client_for(create_app(root, testing=True)) as restarted:
        assert read(restarted, path)[1] == fresh
        assert ok(send(restarted, path, fresh)) == ok(send(restarted, path, fresh))
        assert counts(app) == (1, 1, 1, 1)
