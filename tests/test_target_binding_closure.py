"""Registration retries must preserve a single source and its original permissions."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from fdg.main import create_app
from fdg.result_access import set_access
from tests.support import client_for, fresh_app
from tests.test_reviews import ok

BIND = "/api/capabilities/targets"
TARGET = "/api/targets"
RECEIPT = TARGET + "/receipt"
KEY = {"operation_id": "source-handoff-2026"}
REQUEST = dict(KEY, name="同名回执", kind="business")


def count(app, tenant="jc"):
    with app.state.connect() as db:
        return tuple(
            db.execute(
                """SELECT count(DISTINCT t.id),count(e.id) FROM targets t
            LEFT JOIN events e ON t.tenant=e.tenant AND t.id=e.resource
            AND e.action IN ('target.bind','target.create')
            WHERE t.tenant=? AND t.name='同名回执'""",
                (tenant,),
            ).fetchone()
        )


@pytest.fixture
def app():
    instance = fresh_app()
    try:
        yield instance
    finally:
        instance.state.tmpdir.cleanup()


@pytest.mark.parametrize(
    "kind,mode", [("business", "full"), ("service", "io"), ("result", "io")]
)
def test_target_operation_crosses_entry_points_once_and_survives_restart(
    app, kind, mode
):
    with app.state.connect(write=True) as db:
        set_access(db, "jc", True)
    payload = dict(REQUEST, kind=kind)
    barrier = Barrier(2)

    def bind(path):
        with client_for(app, "admin") as admin:
            barrier.wait(timeout=8)
            return ok(
                admin.post(
                    path, json=payload if path == BIND else dict(payload, mode=mode)
                )
            )

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(bind, [BIND, TARGET])
    assert first["id"] == second["id"] and count(app) == (1, 1)
    assert first["operation_id"] == second["operation_id"] == KEY["operation_id"]
    restarted = create_app(app.state.tmpdir.name + "/test.sqlite3", testing=True)
    with client_for(restarted, "admin") as c:
        receipt = ok(c.post(RECEIPT, json=KEY))
        assert receipt["status"] == "recorded" and receipt["id"] == first["id"]
        assert (
            receipt["mode"],
            receipt["kind"],
            receipt["tenant"],
            receipt["actor"],
        ) == (mode, kind, "jc", "admin")
        for change in [
            {"kind": "service" if kind != "service" else "business"},
            {"name": "另一家"},
        ]:
            assert c.post(BIND, json=payload | change).status_code == 409
        assert ok(c.post(BIND, json=payload))["id"] == first["id"]
        other = ok(
            c.post(BIND, json=dict(payload, operation_id="independent-change-01"))
        )
        assert other["id"] != first["id"] and count(app) == (2, 2)
        assert {x["id"] for x in ok(c.get("/api/workspace"))["targets"]} == {
            x["id"] for x in ok(c.get("/api/capabilities/catalog"))["targets"]
        }


def test_target_receipt_is_scoped_and_cannot_restore_replaced_source(app):
    with app.state.connect(write=True) as db:
        set_access(db, "hl", True)
    with (
        client_for(app, "admin") as jc,
        client_for(app, "admin", "hl") as hl,
        client_for(app) as fde,
    ):
        assert fde.post(RECEIPT, json=KEY).status_code == 403
        assert fde.post(BIND, json=REQUEST).status_code == 403
        assert ok(jc.post(RECEIPT, json=KEY))["status"] == "missing"
        record = ok(jc.post(BIND, json=REQUEST))
        assert ok(hl.post(RECEIPT, json=KEY))["status"] == "missing"
        assert hl.post(BIND, json=REQUEST).status_code == 403
        limited = dict(REQUEST, kind="result")
        source = ok(hl.post(BIND, json=limited))
        assert source["id"] != record["id"] and source["active"]
        for enabled in [False, True]:
            with app.state.connect(write=True) as db:
                set_access(db, "hl", enabled)
            stale = ok(hl.post(RECEIPT, json=KEY))
            assert stale["status"] == "changed" and stale["id"] == source["id"]
            assert hl.post(BIND, json=limited).status_code == 409
            assert not ok(hl.get("/api/capabilities/catalog"))["result_access"][
                "sources"
            ][0]["active"]
            assert count(app, "hl") == (1, 1)
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET config=? WHERE tenant='jc' AND id=?",
                ('{"changed":true}', record["id"]),
            )
        assert ok(jc.post(RECEIPT, json=KEY))["status"] == "changed"
        assert jc.post(BIND, json=REQUEST).status_code == 409
        assert count(app) == (1, 1)


def test_target_receipt_and_binding_roll_back_together_and_preserve_old_callers(app):
    with client_for(app, "admin") as admin:
        for invalid in ["", None, " ", "?"]:
            assert (
                admin.post(BIND, json=dict(REQUEST, operation_id=invalid)).status_code
                == 422
            )
        with app.state.connect(write=True) as db:
            db.execute("""CREATE TRIGGER fail_receipt BEFORE INSERT ON target_operations
                 BEGIN SELECT RAISE(ABORT,'test receipt failure'); END""")
        assert admin.post(BIND, json=REQUEST).status_code == 409
        assert count(app) == (0, 0)
        assert ok(admin.post(RECEIPT, json=KEY))["status"] == "missing"
        with app.state.connect(write=True) as db:
            db.execute("DROP TRIGGER fail_receipt")
        ok(admin.post(BIND, json=REQUEST))
        legacy = {"name": REQUEST["name"], "kind": "service"}
        assert (
            ok(admin.post(TARGET, json=dict(legacy, mode="io")))["id"]
            != ok(admin.post(BIND, json=legacy))["id"]
        )
        assert count(app) == (3, 3)
