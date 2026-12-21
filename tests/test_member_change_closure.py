"""Confirm against a specific membership, even if the same person returns."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_reviews import ok
from tests.test_summary_role import REDUCE, RESTORE, SCOPE


def member(c, who="fde"):
    people = ok(c.get("/api/workspace"))["members"]
    return next(x for x in people if x["id"] == who)


def condition(row):
    return {"If-Match": '"' + row["version"] + '"'}


def test_membership_change_round_trip_does_not_reactivate_old_confirmation():
    app = fresh_app()
    try:
        with (
            client_for(app, "admin") as viewer,
            client_for(app, "admin") as peer,
            client_for(app, "admin", "hl") as other,
        ):
            old = member(viewer)
            local = member(other)
            ok(peer.post(SCOPE, json=REDUCE))
            ok(peer.post(SCOPE, json=RESTORE))
            fresh = member(viewer)
            assert old["role"] == fresh["role"] == local["role"] == "fde"
            assert len({row["version"] for row in [old, fresh, local]}) == 3
            with client_for(app) as fde, client_for(app, "fde", "hl") as fde_other:
                for obsolete in [old, local, member(viewer, "expert1")]:
                    assert (
                        viewer.post(
                            SCOPE, json=REDUCE, headers=condition(obsolete)
                        ).status_code
                        == 412
                    )
                    assert (
                        viewer.delete(
                            "/api/members/fde", headers=condition(obsolete)
                        ).status_code
                        == 412
                    )
                assert member(viewer) == fresh and member(other) == local
                assert ok(fde.get("/api/session"))["user"]["role"] == "fde"
                assert ok(fde_other.get("/api/session"))["user"]["role"] == "fde"
                ok(peer.delete("/api/members/expert1"))
                assert member(viewer) == fresh
                ok(viewer.post(SCOPE, json=REDUCE, headers=condition(fresh)))
                assert fde.get("/api/session").status_code == 401
                assert ok(fde_other.get("/api/session"))["user"]["role"] == "fde"
            with app.state.connect() as db:
                assert (
                    db.execute(
                        "SELECT count(*) FROM events WHERE tenant='jc' AND action='member.fde_scope'"
                    ).fetchone()[0]
                    == 3
                )
    finally:
        app.state.tmpdir.cleanup()


def test_concurrent_scope_and_removal_consume_one_roster_version(tmp_path):
    path = tmp_path / "handoff.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app, "admin") as a, client_for(app, "admin") as b:
        before = member(a)
        headers = condition(before)
        gate = Barrier(2)

        def change(removal):
            gate.wait(timeout=5)
            if removal:
                return a.delete("/api/members/fde", headers=headers).status_code
            return b.post(SCOPE, json=REDUCE, headers=headers).status_code

        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(change, [False, True]))
        assert sorted(results) == [200, 412]
        if results[1] == 200:
            ok(
                a.post(
                    "/api/members", json=dict(username="fde", existing=True, role="fde")
                )
            )
        newer = member(a)
        assert newer["version"] != before["version"]
    restarted = create_app(path, testing=True)
    with client_for(restarted, "admin") as c:
        assert member(c) == newer
        assert c.delete("/api/members/fde", headers=headers).status_code == 412
        ok(c.delete("/api/members/fde", headers=condition(newer)))
        assert c.delete("/api/members/fde", headers=condition(newer)).status_code == 412
