"""Exact recovery is a read. A new sample or rule must never substitute a receipt."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import pytest
from tests.support import client_for, fresh_app
from tests.test_compare_surface import API, ACTIONS, action
from tests.test_evaluation_preview_closure import fixture_rule

LOOKUP = API + "/receipt"


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def lookup(client, body):
    return client.get(LOOKUP, params={"surface": body["action"]["surfaceId"]})


def counts(app):
    with app.state.connect() as db:
        return tuple(
            db.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
            for table in (
                "compare_submissions",
                "events WHERE action='compare.review.submit'",
            )
        )


def test_compare_exact_read_reconciles_lost_response_across_two_rule_changes(desk):
    app, c = desk
    old = action(c)
    old["action"]["context"]["reason"] = "  原始依据  "
    first = c.post(ACTIONS, json=old).json()["receipt"]
    with app.state.connect(write=True) as db:
        fixture_rule(db)
    missing = action(c)
    with app.state.connect(write=True) as db:
        fixture_rule(db, field="时刻")
    latest = action(c)
    second = c.post(ACTIONS, json=latest).json()["receipt"]
    assert first != second
    assert c.post(ACTIONS, json=old).status_code == 409
    for body, expected, current in [
        (old, first, False),
        (missing, None, False),
        (latest, second, True),
    ]:
        response = lookup(c, body)
        assert response.status_code == 200
        data = response.json()
        assert data["surface"] == body["action"]["surfaceId"]
        assert data["current"] is current and data["receipt"] == expected
        assert data["submitted"] == (body["action"]["context"] if expected else None)
        assert "gold" not in data and "message" not in data
    assert counts(app) == (2, 2)
    queue = (
        client_for(app, "owner").get("/api/compare-surfaces/pending").json()["items"]
    )
    assert [(r["receipt"], r["stale"]) for r in queue] == [
        (second, False),
        (first, True),
    ]


def test_compare_exact_read_rechecks_visibility_and_preserves_unusable_snapshot(desk):
    app, c = desk
    body = action(c)
    stored = c.post(ACTIONS, json=body).json()["receipt"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1,chat='[]' WHERE id='MC-01' AND tenant='jc'"
        )
    assert c.get(API).status_code == 409
    recovered = lookup(c, body)
    assert recovered.status_code == 200
    assert (
        recovered.json()["current"] is False and recovered.json()["receipt"] == stored
    )
    assert lookup(client_for(app, "owner"), body).status_code == 403
    assert lookup(client_for(app, "expert1"), body).status_code == 403
    assert lookup(client_for(app, tenant="hl"), body).status_code == 404
    assert c.get(LOOKUP, params={"surface": "bad"}).status_code == 422
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-01' AND tenant='jc'"
        )
    denied = lookup(c, body)
    assert denied.status_code == 404 and stored["id"] not in denied.text
    assert counts(app) == (1, 1)


def test_compare_simultaneous_different_drafts_have_one_exact_winner(desk):
    app, c = desk
    one = action(c)
    two = deepcopy(one)
    two["action"]["context"]["reason"] += "  "
    assert lookup(c, one).json()["receipt"] is None
    other = client_for(app)
    with ThreadPoolExecutor(2) as pool:
        responses = list(
            pool.map(
                lambda pair: pair[0].post(ACTIONS, json=pair[1]),
                [(c, one), (other, two)],
            )
        )
    assert sorted(r.status_code for r in responses) == [200, 409]
    index = next(i for i, r in enumerate(responses) if r.status_code == 200)
    for client in [c, other]:
        checked = lookup(client, one).json()
        assert checked["current"] is True
        assert checked["submitted"] == [one, two][index]["action"]["context"]
        assert checked["receipt"] == responses[index].json()["receipt"]
    assert counts(app) == (1, 1)


def test_compare_surface_lookup_is_private_to_the_submitting_fde(desk):
    from tests.test_dashboard_review_closure import add_manager

    app, first = desk
    with app.state.connect(write=True) as db:
        add_manager(db)
    other = client_for(app, "second-fde")
    body = action(first)
    other_body = action(other)
    assert other_body["action"]["surfaceId"] != body["action"]["surfaceId"]
    row = first.post(ACTIONS, json=body).json()["receipt"]
    unseen = lookup(other, body)
    assert unseen.status_code == 200
    assert unseen.json() == {
        "surface": body["action"]["surfaceId"],
        "current": False,
        "submitted": None,
        "receipt": None,
    }
    assert lookup(first, body).json()["receipt"] == row
    assert counts(app) == (1, 1)
