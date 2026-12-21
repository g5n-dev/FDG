"""Only a deliberate second operation may create another issue for one sample."""

from concurrent.futures import ThreadPoolExecutor
import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_dashboard_review_closure import add_manager
from tests.test_measurement import ok

API = "/api/cases"
LOOKUP = API + "/creation-receipt"
BODY = dict(
    sample_id="MC-01",
    title="核实原定日期",
    reason="核对改期后仍保存的日期",
    sample_revision=1,
    operation_id="manual-report-24",
)
KEY = {k: BODY[k] for k in ("sample_id", "operation_id")}


@pytest.fixture()
def desk(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    app = create_app(path, testing=True)
    with app.state.connect(write=True) as db:
        add_manager(db)
    with client_for(app) as c:
        yield app, c, path


def test_manual_case_retries_bind_actor_source_revision_and_distinct_intents(desk):
    app, c, path = desk
    assert ok(c.post(LOOKUP, json=KEY))["id"] is None
    assert not ok(c.get(API))
    saved = ok(c.post(API, json=BODY))
    assert (
        saved["sample_revision"] == 1 and saved["operation_id"] == KEY["operation_id"]
    )
    assert ok(c.post(API, json=BODY)) == saved
    assert ok(c.post(LOOKUP, json=KEY)) == saved
    for change in [
        {"title": "核对另一笔"},
        {"sample_revision": 2},
        {"sample_id": "MC-02"},
    ]:
        assert c.post(API, json={**BODY, **change}).status_code == 409
    assert (
        c.post(
            API, json={k: v for k, v in BODY.items() if k != "sample_revision"}
        ).status_code
        == 422
    )
    assert c.post(LOOKUP, json={**KEY, "sample_id": "MC-02"}).status_code in (404, 409)
    with client_for(app, "second-fde") as peer:
        assert ok(peer.post(LOOKUP, json=KEY))["id"] is None
    with client_for(app, "expert1") as expert:
        assert expert.post(LOOKUP, json=KEY).status_code == 403
    with client_for(app, tenant="hl") as other:
        assert saved["id"] not in other.post(LOOKUP, json=KEY).text
    second = ok(c.post(API, json={**BODY, "operation_id": "manual-other-24"}))
    assert second["id"] != saved["id"]
    legacy = {
        k: v for k, v in BODY.items() if k not in ("sample_revision", "operation_id")
    }
    third = ok(c.post(API, json=legacy))
    assert list(third) == ["id"] and third["id"] not in (second["id"], saved["id"])
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    reopened = create_app(path, testing=True)
    with client_for(reopened) as restored:
        assert ok(restored.post(LOOKUP, json=KEY)) == saved
        assert ok(restored.post(API, json=BODY)) == saved
        assert (
            restored.post(
                API, json={**BODY, "operation_id": "stale-report-24"}
            ).status_code
            == 409
        )
        with reopened.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            )
        for endpoint, payload in [(API, BODY), (LOOKUP, KEY)]:
            hidden = restored.post(endpoint, json=payload)
            assert hidden.status_code == 404 and saved["id"] not in hidden.text
        assert ok(restored.get(API)) == []
        with reopened.state.connect() as db:
            assert (
                db.execute("SELECT count(*) FROM cases WHERE tenant='jc'").fetchone()[0]
                == 3
            )
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='case.create'"
                ).fetchone()[0]
                == 3
            )
            assert (
                db.execute(
                    "SELECT count(*) FROM case_updates WHERE tenant='jc'"
                ).fetchone()[0]
                == 3
            )
            result = db.execute(
                "SELECT result FROM agent_ops WHERE op=?", (KEY["operation_id"],)
            ).fetchone()[0]
            assert BODY["title"] not in result and BODY["reason"] not in result


def test_manual_case_concurrent_submit_has_one_case_history_and_open_count(desk):
    _, c, path = desk
    with (
        client_for(create_app(path, testing=True)) as other,
        ThreadPoolExecutor(2) as pool,
    ):
        first, second = pool.map(
            lambda client: ok(client.post(API, json=BODY)), [c, other]
        )
    assert first == second and first["id"] == ok(c.post(LOOKUP, json=KEY))["id"]
    [case] = ok(c.get(API))
    assert case["id"] == first["id"] and len(case["history"]) == 1
    assert (
        next(x for x in ok(c.get("/api/dashboard"))["portfolio"] if x["id"] == "jc")[
            "open"
        ]
        == 1
    )


def test_reentered_case_receipt_checks_exact_draft_without_echoing_evidence(desk):
    app, c, _ = desk
    draft = {k: v for k, v in BODY.items() if k != "operation_id"}
    probe = {**KEY, "draft": draft}
    assert ok(c.post(LOOKUP, json=probe)) == {**KEY, "id": None}
    saved = ok(c.post(API, json=BODY))
    assert ok(c.post(LOOKUP, json=KEY)) == saved
    for delta in [{}, {"title": "补款"}, {"reason": "退款"}, {"sample_revision": 2}]:
        response = ok(c.post(LOOKUP, json={**KEY, "draft": {**draft, **delta}}))
        assert response == {**saved, "draft_matches": not delta}
    with app.state.connect(write=True) as db:
        db.execute("UPDATE samples SET revision=2 WHERE tenant='jc' AND id='MC-01'")
    assert ok(c.post(LOOKUP, json=probe)) == {**saved, "draft_matches": True}
    with client_for(app, "expert1") as expert:
        assert expert.post(LOOKUP, json=probe).status_code == 403
    with client_for(app, "second-fde") as peer:
        assert ok(peer.post(LOOKUP, json=probe)) == {**KEY, "id": None}
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.create'"
            ).fetchone()[0]
            == 1
        )
