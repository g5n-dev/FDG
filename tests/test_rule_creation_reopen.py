"""Manual receipt lookup after closing the page never needs the draft."""

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_optimization import URL, ok


def test_operation_only_receipt_scoped_to_manual_actor_tenant_and_restart():
    app = fresh_app()
    receipt = URL + "/creation-receipt"
    operation = "manual-recover-test"
    read = {"operation": operation, "recover": True}
    body = {
        "operation": operation,
        "name": "原任务",
        "sample_ids": ["MC-01"],
        "objective": "dialogue.date",
    }
    missing = {"operation": operation, "run_id": None}
    try:
        with client_for(app) as c:
            assert ok(c.post(receipt, json=read)) == missing
            run = ok(c.post(URL, json=body))
            assert run["state"] == "handoff"
        restored = create_app(app.state.tmpdir.name + "/test.sqlite3", testing=True)
        with client_for(restored) as c:
            saved = dict(missing, run_id=run["id"])
            assert ok(c.post(receipt, json=read)) == saved
            assert c.post(receipt, json=dict(read, name="错误配置")).status_code == 422
            assert c.post(URL, json=read).status_code == 422
            for path in (URL, receipt):
                assert (
                    c.post(path, json=dict(body, name="另一项任务")).status_code == 409
                )
        with client_for(restored, tenant="hl") as other:
            assert ok(other.post(receipt, json=read)) == missing
        with client_for(restored, "auditor") as auditor:
            assert auditor.post(receipt, json=read).status_code == 403
        with app.state.connect(write=True) as db:
            assert (
                db.execute("UPDATE opt_run_requests SET actor='another-fde'").rowcount
                == 1
            )
        with client_for(restored) as c:
            assert ok(c.post(receipt, json=read)) == missing
        with app.state.connect() as db:
            assert db.execute("SELECT count(*) FROM opt_history").fetchone()[0] == 1
            assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0
    finally:
        app.state.tmpdir.cleanup()


def test_untyped_receipt_still_requires_matching_full_plan():
    app = fresh_app()
    receipt = URL + "/creation-receipt"
    op = "manual-legacy-test"
    body = {
        "operation": op,
        "name": "历史手动建单",
        "sample_ids": ["MC-01"],
        "objective": "dialogue.date",
    }
    try:
        with client_for(app) as c:
            run = ok(c.post(URL, json=body))
            with app.state.connect(write=True) as db:
                assert (
                    db.execute(
                        "UPDATE opt_run_requests SET digest=substr(digest,-64)"
                    ).rowcount
                    == 1
                )
            assert (
                c.post(receipt, json={"operation": op, "recover": True}).status_code
                == 409
            )
            assert ok(c.post(receipt, json=body))["run_id"] == run["id"]
            assert ok(c.post(URL, json=body))["id"] == run["id"]
            assert c.post(URL, json=dict(body, name="另一项")).status_code == 409
            assert len(ok(c.get(URL))["runs"]) == 1
    finally:
        app.state.tmpdir.cleanup()
