"""A15: an operator grant is a separate ceiling; administrators manage source bindings."""

import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from fastapi import HTTPException

from tests.support import client_for, fresh_app
from tests.test_optimization import ok

CAP = "/api/capabilities"
BODY = {"name": "合成只读结果", "kind": "result", "mode": "io"}


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with (
            client_for(app, "admin", "hl") as admin,
            client_for(app, "fde", "hl") as fde,
        ):
            yield app, admin, fde
    finally:
        app.state.tmpdir.cleanup()


def switch(app, enabled):
    from fdg.result_access import set_access

    with app.state.connect(write=True) as db:
        return set_access(db, "hl", enabled)


def catalog(c):
    return ok(c.get(CAP + "/catalog"))["result_access"]


def change(c, source, active):
    return c.post(
        CAP + "/targets/" + source["id"] + "/result-access",
        json={"version": source["version"], "active": active},
    )


@pytest.mark.parametrize("path", ["/api/targets", CAP + "/targets"])
def test_result_grant_is_independent_and_never_escalates_tenant_mode(scene, path):
    app, admin, fde = scene
    payload = (
        BODY
        if path == "/api/targets"
        else {k: v for k, v in BODY.items() if k != "mode"}
    )
    for manager in (admin, client_for(app, "admin", "jc")):
        assert manager.post(path, json=payload).status_code in (403, 409)
    assert not catalog(admin)["granted"]
    first = switch(app, True)
    assert first == switch(app, True)
    assert fde.post(path, json=payload).status_code == 403
    assert admin.post("/api/targets", json=dict(BODY, mode="full")).status_code in (
        403,
        409,
        422,
    )
    source = ok(admin.post(path, json=payload))
    assert source["active"] and source["mode"] == "io"
    assert catalog(admin) == catalog(fde)
    assert catalog(fde)["sources"] == [source]
    assert not catalog(client_for(app, "admin", "jc"))["granted"]
    assert change(fde, source, False).status_code == 403
    assert change(client_for(app, "admin", "jc"), source, False).status_code == 404
    assert ok(admin.get("/api/session"))["user"]["mode"] == "io"
    assert (
        admin.post("/api/targets", json=dict(BODY, kind="business")).status_code == 409
    )
    assert (
        admin.post(
            CAP + "/targets", json={"kind": "business", "name": "业务接入"}
        ).status_code
        == 403
    )
    assert (
        fde.post(
            "/api/optimization/automated-runs",
            json={"operation": "result-grant-01", "plan": {}},
        ).status_code
        == 403
    )


def test_result_revocation_regrant_version_and_old_bindings_fail_closed(scene):
    app, admin, fde = scene
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO targets VALUES('hl','legacy','旧绑定','result','io','{}','2020-01-01')"""
        )
    switch(app, True)
    old = catalog(admin)["sources"][0]
    assert not old["active"]
    source = ok(change(admin, old, True))
    assert source["active"]
    from fdg.result_access import require_source

    actor = {"tenant": "hl", "role": "fde"}
    with app.state.connect() as db:
        assert require_source(db, actor, "legacy") == source
        for u in (
            dict(actor, role="admin"),
            dict(actor, is_agent=True),
            dict(actor, role="expert"),
        ):
            with pytest.raises(HTTPException):
                require_source(db, u, "legacy")
    off = ok(change(admin, source, False))
    assert not off["active"] and source["version"] < off["version"]
    assert change(admin, source, True).status_code == 409
    assert ok(change(admin, off, False)) == off
    on = ok(change(admin, off, True))
    assert on["grant_version"] != source["grant_version"]
    switch(app, False)
    assert not catalog(fde)["sources"][0]["active"]
    assert change(admin, on, True).status_code in (403, 409)
    switch(app, True)
    paused = catalog(admin)["sources"][0]
    assert not paused["active"] and paused["version"] > on["version"]
    assert change(admin, on, True).status_code == 409
    restored = ok(change(admin, paused, True))
    assert restored["grant_version"] != on["grant_version"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET config='{}',created_at='replacement' WHERE id='legacy'"
        )
        with pytest.raises(HTTPException):
            require_source(db, actor, "legacy")
    assert not catalog(admin)["sources"][0]["active"]


def test_operator_cli_uses_only_an_explicit_existing_workspace(scene, tmp_path):
    app, admin, _ = scene
    tool = Path(__file__).resolve().parents[1] / "scripts/result_access.py"

    def run(path, tenant, cmd):
        return subprocess.run(
            [
                sys.executable,
                "-B",
                str(tool),
                cmd,
                "--db",
                str(path),
                "--tenant",
                tenant,
            ],
            check=False,
            capture_output=True,
            text=True,
        )

    missing = tmp_path / "missing.sqlite3"
    assert run(missing, "hl", "grant").returncode != 0 and not missing.exists()
    wrong = tmp_path / "unrelated.sqlite3"
    with sqlite3.connect(wrong) as db:
        db.execute("CREATE TABLE unrelated(name TEXT)")
    assert run(wrong, "hl", "grant").returncode != 0
    with sqlite3.connect(wrong) as db:
        assert list(db.execute("SELECT name FROM sqlite_master")) == [("unrelated",)]
    dbfile = Path(app.state.tmpdir.name) / "test.sqlite3"
    redirect = tmp_path / "other.sqlite3"
    redirect.symlink_to(dbfile)
    assert run(redirect, "hl", "grant").returncode != 0
    assert run(dbfile, "bad-tenant", "grant").returncode != 0
    assert not catalog(admin)["granted"]
    before = json.loads(run(dbfile, "hl", "status").stdout)
    assert before["tenant"] == "hl" and before["mode"] == "io"
    assert not before["granted"] and before["grant_version"] == 0
    assert run(dbfile, "hl", "grant").returncode == 0
    assert catalog(admin)["granted"]
    assert json.loads(run(dbfile, "hl", "status").stdout)["grant_version"] == 1
    assert run(dbfile, "hl", "revoke").returncode == 0
    assert not catalog(admin)["granted"]


def test_retry_of_source_toggle_is_idempotent_without_reviving_a_later_revision(scene):
    app, admin, fde = scene
    switch(app, True)
    first = ok(admin.post("/api/targets", json=BODY))
    second = ok(change(admin, first, False))
    assert ok(change(admin, first, False)) == second
    third = ok(change(admin, second, True))
    assert ok(change(admin, second, True)) == third
    assert change(admin, first, False).status_code == 409
    assert catalog(fde)["sources"] == [third]
    with app.state.connect() as db:
        events = list(
            db.execute(
                "SELECT action FROM events WHERE tenant='hl' AND resource=? AND action LIKE 'result.%' ORDER BY id",
                (first["id"],),
            )
        )
        assert [e[0] for e in events] == [
            "result.enable",
            "result.disable",
            "result.enable",
        ]
    switch(app, False)
    switch(app, True)
    assert change(admin, second, True).status_code == 409
    assert not catalog(fde)["sources"][0]["active"]


def test_omitted_source_must_not_fall_back_to_first_active_result(scene):
    from fdg.result_access import require_source

    app, admin, _ = scene
    switch(app, True)
    source = ok(admin.post("/api/targets", json=BODY))
    actor = {"tenant": "hl", "role": "fde"}
    with app.state.connect() as db:
        assert require_source(db, actor, source["id"]) == source
        with pytest.raises(HTTPException) as err:
            require_source(db, actor, None)
        assert err.value.status_code == 404


@pytest.mark.parametrize("tenant", ["jc", "hl"])
def test_result_replacement_only_enables_the_installation_actually_reviewed(tenant):
    from fdg.result_access import set_access
    from tests.test_capabilities import PENDING, commit, preview
    from tests.test_result_evidence_closure import data, graph, confirm

    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            set_access(db, tenant, True)
        with (
            client_for(app, "admin", tenant) as admin,
            client_for(app, "fde", tenant) as fde,
        ):
            first = ok(admin.post("/api/targets", json=BODY))
            payload = data(
                first,
                events=[dict(PENDING, source_event_id="SAME-59", source_revision=1)],
            )
            old = commit(fde, payload)
            digest = preview(fde, payload)["preview_digest"]

            def replace(stamp):
                with app.state.connect(write=True) as db:
                    assert (
                        db.execute(
                            "UPDATE targets SET created_at=? WHERE tenant=? AND id=?",
                            (stamp, tenant, first["id"]),
                        ).rowcount
                        == 1
                    )
                return catalog(admin)["sources"][0]

            def enable(view):
                return admin.post(
                    CAP + "/targets/" + view["id"] + "/result-access",
                    json=dict(
                        active=True,
                        version=view["version"],
                        grant_version=view["grant_version"],
                    ),
                )

            reviewed = replace("2031-01-01")
            current = replace("2032-01-01")
            assert not reviewed["active"] and not current["active"]
            assert reviewed["grant_version"] != current["grant_version"]
            assert change(admin, reviewed, True).status_code == 409
            assert enable(reviewed).status_code == 409
            assert catalog(fde)["sources"] == [current]
            assert fde.post(CAP + "/imports/preview", json=payload).status_code == 403
            assert "result_check" not in graph(fde, old["first_sample"])
            revised = ok(enable(current))
            assert revised["active"] and ok(enable(current)) == revised
            assert enable(reviewed).status_code == 409
            assert confirm(fde, payload, digest).status_code == 409
            fresh = commit(fde, payload)
            assert fresh["id"] != old["id"]
            assert "result_check" not in graph(fde, old["first_sample"])
            assert graph(fde, fresh["first_sample"])["status_at_reply"] == "PENDING"
            history = ok(
                fde.get(CAP + "/catalog", params={"import_target": first["id"]})
            )
            assert [row["id"] for row in history["imports"]] == [fresh["id"]]
            stale = ok(fde.get(CAP + "/catalog", params={"before_import": old["id"]}))
            assert stale["imports_stale"] and not stale["imports"]
            with app.state.connect() as db:
                assert (
                    db.execute(
                        "SELECT count(*) FROM events WHERE tenant=? AND resource=? AND action='result.enable'",
                        (tenant, first["id"]),
                    ).fetchone()[0]
                    == 2
                )
    finally:
        app.state.tmpdir.cleanup()
