"""An FDE can reconcile their own stored, non-blind submissions after the tab is gone."""

from contextlib import closing

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_compare_receipt_closure import counts, desk
from tests.test_compare_surface import ACTIONS, API, action
from tests.test_dashboard_review_closure import add_manager
from tests.test_evaluation_preview_closure import fixture_rule

__all__ = ["desk"]
HISTORY = API + "/history"


def send(c, reason):
    body = action(c)
    body["action"]["context"]["reason"] = reason
    resp = c.post(ACTIONS, json=body)
    assert resp.status_code == 200, resp.text
    return body["action"]["surfaceId"], resp.json()["receipt"]


def history(c, **params):
    response = c.get(HISTORY, params=params)
    assert response.status_code == 200, response.text
    assert "operationId" not in response.text and "submitted" not in response.text
    assert "gold" not in response.text and "trace" not in response.text
    return response.json()


def test_compare_history_resumes_after_restart_and_anchors_expire(desk):
    app, c = desk
    initial = c.get("/api/samples/MC-01").json()["gold"]
    _, first = send(c, "原始依据")
    with app.state.connect(write=True) as db:
        fixture_rule(db)
    missing = action(c)["action"]["surfaceId"]
    with app.state.connect(write=True) as db:
        fixture_rule(db, 2)
    second_surface, second = send(c, "新规则依据")
    restart = create_app(app.state.tmpdir.name + "/test.sqlite3", testing=True)
    with closing(client_for(restart)) as new:
        page = history(new, limit=1)
        assert page["before"] == second_surface
        assert page["items"][0]["receipt"] == second and not page["items"][0]["stale"]
        assert page["items"][0]["source"]["rules"] == {"日期": 2, "时刻": 0}
        with restart.state.connect(write=True) as db:
            fixture_rule(db, 3)
        _, third = send(new, "翻页中插入另一条")
        older = history(new, before=page["before"], limit=1)
        assert len(older["items"]) == 1 and older["before"] is None
        assert older["items"][0]["receipt"] == first and older["items"][0]["stale"]
        assert older["items"][0]["source"]["rules"] == {"日期": 0, "时刻": 0}
        assert new.get(HISTORY, params={"before": missing}).status_code == 409
        assert new.get("/api/samples/MC-01").json()["gold"] == initial
        with restart.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET revision=revision+1,chat='[]' WHERE tenant='jc' AND id='MC-01'"
            )
        assert new.get(API).status_code == 409
        items = history(new)["items"]
        assert [r["receipt"] for r in items] == [third, second, first]
        assert all(
            r["stale"]
            and r["source_revision"] == 1
            and r["source"]["b"] == "往后推一天，还是这个点。"
            for r in items
        )
        assert counts(restart) == (3, 3)


def test_compare_history_is_scoped_to_visible_source_and_original_submitter(desk):
    app, c = desk
    surface, r = send(c, "提交人甲")
    with app.state.connect(write=True) as db:
        add_manager(db)
    with closing(client_for(app, "second-fde")) as other:
        assert history(other) == {"items": [], "before": None}
        _, r2 = send(other, "提交人乙")
        assert other.get(HISTORY, params={"before": surface}).status_code == 409
        assert [i["receipt"] for i in history(other)["items"]] == [r2]
    assert [i["receipt"] for i in history(c)["items"]] == [r]
    assert c.get(HISTORY.replace("MC-01", "MC-02")).status_code == 404
    for role in ("owner", "expert1", "auditor"):
        with closing(client_for(app, role)) as other:
            assert other.get(HISTORY).status_code == 403
    with closing(client_for(app, tenant="hl")) as other:
        assert other.get(HISTORY).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    assert c.get(HISTORY).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',0) WHERE tenant='jc' AND id='MC-01'"
        )
    assert history(c)["items"][0]["receipt"] == r
    assert counts(app) == (2, 2)


@pytest.mark.parametrize("field", ["source", "receipt"])
def test_compare_history_rejects_misbound_records_instead_of_substituting_them(
    desk, field
):
    app, c = desk
    surface, _ = send(c, "正确依据")
    with app.state.connect(write=True) as db:
        change = {
            "source": "content=json_set(content,'$.source.revision',99)",
            "receipt": "receipt=json_set(receipt,'$.reason','错误依据')",
        }[field]
        db.execute(
            "UPDATE compare_submissions SET " + change + " WHERE surface=?", (surface,)
        )
    for path in [API, API + "/receipt?surface=" + surface, HISTORY]:
        answer = c.get(path)
        assert answer.status_code == 409 and "错误依据" not in answer.text
    assert counts(app) == (1, 1)


def test_compare_history_preserves_other_verified_receipts_when_one_is_misbound(desk):
    app, c = desk
    surface, _ = send(c, "一版记录")
    with app.state.connect(write=True) as db:
        fixture_rule(db)
    _, valid = send(c, "二版记录")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE compare_submissions SET receipt=json_set(receipt,'$.reason','错误依据') WHERE surface=?",
            (surface,),
        )
    with closing(client_for(app, "owner")) as owner:
        response = owner.get("/api/compare-surfaces/pending")
        assert response.status_code == 200 and "错误依据" not in response.text
        active, unbound = response.json()["items"]
        assert active["receipt"] == valid
        assert unbound == {
            "sample_id": "MC-01",
            "source_revision": 1,
            "unverified": True,
        }
    assert counts(app) == (2, 2)
