"""Bind alignment decisions to both projected sources, independent of the saved version."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import commit, dialogue_fixture, request_body
from tests.test_compare_surface import ACTIONS, action

API = "/api/comparison"


@pytest.fixture
def pair():
    app = fresh_app()
    try:
        with client_for(app) as c:
            item = dialogue_fixture()
            item["chat"].insert(1, {"role": "event", "turn": 1, "text": "旧号合成回执"})
            sid = commit(c, dict(request_body(item), format="dialogue"))["first_sample"]
            yield app, c, dict(source=sid, other="MC-01")
    finally:
        app.state.tmpdir.cleanup()


def prepare(c, pair):
    current = c.post(API, json=pair)
    assert current.status_code == 200, current.text
    data = current.json()
    return {
        **pair,
        **({"basis": data["basis"]} if "basis" in data else {}),
        "previous": data["version"],
        "anchors": [[0, 0]],
        "save": True,
    }


@pytest.mark.parametrize("column", ["source", "other", "revision"])
def test_original_and_reference_edits_cannot_silently_rebind_positions(pair, column):
    app, c, inputs = pair
    request = prepare(c, inputs)
    sid = inputs["other"] if column == "other" else inputs["source"]
    with app.state.connect(write=True) as db:
        change = (
            "revision=revision+1"
            if column == "revision"
            else "chat=json_set(chat,'$[0].text','新原文，需重新核对')"
        )
        assert (
            db.execute(
                f"UPDATE samples SET {change} WHERE tenant='jc' AND id=?", (sid,)
            ).rowcount
            == 1
        )
    assert c.post(API, json=request).status_code == 409
    assert c.post(API, json=dict(request, save=False)).status_code == 409
    refreshed = prepare(c, inputs)
    assert refreshed["previous"] == 0 and refreshed["basis"] != request["basis"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: c.post(API, json=refreshed), range(2)))
    assert sorted(r.status_code for r in results) == [200, 409]
    history = c.get(API + "/1", params=inputs).json()
    assert history["plan"]["basis"] == refreshed["basis"]
    assert history["stale"] is False
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id=?", (sid,)
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='comparison.save'"
            ).fetchone()[0]
            == 1
        )
    old = c.get(API + "/1", params=inputs).json()
    assert old["stale"] and old["rows"] == history["rows"]


@pytest.mark.parametrize("flip", [False, True])
def test_imported_events_follow_source_scope_on_both_sides_and_in_history(pair, flip):
    app, c, inputs = pair
    if flip:
        inputs = dict(source=inputs["other"], other=inputs["source"])
    sent = prepare(c, inputs)
    assert c.post(API, json=sent).status_code == 200
    prior = c.get(API + "/1", params=inputs)
    assert "旧号合成回执" in prior.text
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    current = c.post(API, json=inputs)
    assert current.status_code == 200 and "旧号合成回执" not in current.text
    assert c.get(API + "/1", params=inputs).status_code == 404
    assert c.post(API, json=dict(sent, previous=1)).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'")
    assert c.get(API + "/1", params=inputs).json() == prior.json()


@pytest.mark.parametrize("change", ["rule", "anchor", "shared"])
def test_pending_compare_rechecks_the_entire_reviewed_source(pair, change):
    app, c, _ = pair
    receipt = c.post(ACTIONS, json=action(c)).json()["receipt"]
    with client_for(app, "owner") as owner:
        url = "/api/compare-surfaces/pending"
        assert not owner.get(url).json()["items"][0]["stale"]
        if change == "rule":
            assert (
                owner.post(
                    "/api/rubrics",
                    json=dict(
                        previous=0,
                        method="exact",
                        field="日期",
                        rationale="合成核对规则",
                    ),
                ).status_code
                == 200
            )
        else:
            index = 2 if change == "anchor" else 0
            with app.state.connect(write=True) as db:
                db.execute(
                    f"UPDATE samples SET chat=json_set(chat,'$[{index}].text','需重新核对') WHERE tenant='jc' AND id='MC-01'"
                )
        (row,) = owner.get(url).json()["items"]
        assert row["stale"] and row["receipt"] == receipt


def test_pending_page_has_stable_cursor_when_another_draft_arrives(pair):
    app, c, _ = pair
    first = c.post(ACTIONS, json=action(c)).json()["receipt"]

    def submit():
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            )
        return c.post(ACTIONS, json=action(c)).json()["receipt"]

    second = submit()
    with client_for(app, "owner") as owner:
        api = "/api/compare-surfaces/pending"
        page = owner.get(api, params={"limit": 1}).json()
        assert [r["receipt"] for r in page["items"]] == [second]
        assert page["before"]
        submit()
        next_page = owner.get(api, params={"limit": 1, "before": page["before"]}).json()
        assert [r["receipt"] for r in next_page["items"]] == [first]
        assert next_page["before"] is None
