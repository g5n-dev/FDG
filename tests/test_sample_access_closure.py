"""Access to an imported trace can change after the original evaluation."""

import pytest
from tests.support import fresh_app, client_for

PATH = "/api/samples/MC-01"
BASE = {"sample_revision": 1, "gold_version": 1, "operation_id": "access-check-1"}


def bind(db):
    db.execute("""UPDATE samples SET
        meta=json_set(meta,'$.target_id','booking','$.source_mode','full','$.reason','TRACE-REASON'),
        chat=json_insert(chat,'$[#]',json('{"turn":4,"role":"event","text":"TRACE-HIDDEN"}'))
        WHERE tenant='jc' AND id='MC-01'""")


@pytest.mark.parametrize("restriction", ["tenant", "target"])
def test_sample_rechecks_scope_on_detail_list_history_preview_and_retry(restriction):
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            bind(db)
        c = client_for(app)
        assert client_for(app, "expert1").get(PATH).status_code == 403
        assert "TRACE-HIDDEN" not in client_for(app, tenant="hl").get(PATH).text
        full = c.post(PATH + "/evaluate", json=BASE).json()
        io = c.post(
            PATH + "/evaluate",
            json={**BASE, "operation_id": "io-access-check", "mode": "io"},
        ).json()
        pairs = {"left": full["id"], "right": io["id"]}
        assert c.get("/api/evaluations/compare", params=pairs).status_code == 200
        assert "TRACE-HIDDEN" in c.get(PATH).text
        with app.state.connect(write=True) as db:
            if restriction == "tenant":
                db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
            else:
                db.execute(
                    "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
                )
        response = c.get(PATH)
        assert response.status_code == 200
        for token in ("TRACE-HIDDEN", "TRACE-REASON", "PENDING", full["id"]):
            assert token not in response.text
        detail = response.json()
        assert detail["sample"]["trace"] == {}
        assert detail["sample"]["meta"]["source_mode"] == "io"
        assert [r["id"] for r in detail["history"]] == [io["id"]]
        for data in [
            c.get("/api/dashboard").json()["samples"],
            c.get("/api/samples?filter=missing").json(),
        ]:
            row = next(x for x in data if x["id"] == "MC-01")
            assert row["meta"]["status"] == "UNKNOWN" and "TRACE-REASON" not in str(row)
        for endpoint in ["/evaluate", "/evaluate/preview"]:
            assert c.post(PATH + endpoint, json=BASE).status_code == 403
        assert c.get("/api/evaluations/compare", params=pairs).status_code == 403
        assert (
            c.post(PATH + "/evaluate/preview", json={**BASE, "mode": "io"}).json()[
                "report"
            ]["known"]
            == 2
        )
        with app.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
            db.execute(
                "UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'"
            )
        assert c.post(PATH + "/evaluate", json=BASE).json() == full
        assert "TRACE-HIDDEN" in c.get(PATH).text
    finally:
        app.state.tmpdir.cleanup()


def test_delegate_rechecks_target_before_replaying_frozen_report():
    from fastapi.testclient import TestClient
    from tests.test_agent_batch_preflight import EVAL, command

    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            bind(db)
        c = client_for(app)
        grant = c.post(
            "/api/delegates",
            json={"name": "回执重试", "hours": 1, "scopes": ["evaluation.run"]},
        ).json()
        bot = TestClient(app, headers={"Authorization": "Bearer " + grant["key"]})
        req = command("evaluation.run", "delegate-retry", **EVAL)
        first = bot.post("/api/agent/invoke", json=req)
        assert first.status_code == 200 and first.json()["known"] == 3
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
            )
        replay = bot.post("/api/agent/invoke", json=req)
        assert replay.status_code == 403 and first.json()["id"] not in replay.text
        assert (
            bot.post("/api/agent/batch", json={"operations": [req]}).status_code == 403
        )
        io = command("evaluation.run", "delegate-visible", mode="io", **EVAL)
        assert bot.post("/api/agent/invoke", json=io).json()["known"] == 2
    finally:
        app.state.tmpdir.cleanup()
