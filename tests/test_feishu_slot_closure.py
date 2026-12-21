"""Only effective question slots can quarantine invitation mock delivery."""

import importlib
import httpx
import pytest
from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager, work
from tests.test_reviews import ROOT, ok, publish

mock = importlib.import_module("manual.intent-audit.probe_feishu_depth")


def cards(manager):
    return mock.prepare(manager, mock.CHANNEL, mock.MEMBERS)


@pytest.fixture
def managers():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with client_for(app) as first, client_for(app, "second-fde") as second:
            yield app, first, second
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("same_creator", [True, False])
def test_reissued_question_never_quarantines_the_rest_of_a_sheet(
    managers, same_creator
):
    app, first, second = managers
    owner = first if same_creator else second
    old = publish(first, samples=["MC-01", "MC-02"])
    pair, single = sorted(old["packets"], key=lambda p: -p["count"])
    route = ROOT + "/campaigns/" + old["id"] + "/actions"
    assert (
        ok(first.post(route, json={"action": "revoke", "packet": pair["id"]}))["count"]
        == 1
    )
    (remaining,), state = cards(first)
    assert state == "ready"
    new = publish(owner, samples=["MC-02"], experts=["expert3"])
    planned, state = cards(first)
    assert state == "ready" and remaining in planned
    assert len(planned) == 1 + int(same_creator)
    assert len(cards(owner)[0]) == 1 + int(same_creator)
    assert work(first)["shortfall"] == 1
    own = {c["id"]: c for c in mock.current(first)}
    assert (new["id"] in own) == same_creator
    previous = own[old["id"]]
    assert previous["shortfall"] == 1
    assert remaining["receive_id"] == mock.MEMBERS[(*mock.CHANNEL, single["expert"])]
    assert [i["sample"] for i in previous["items"] if i.get("displaced")] == ["MC-02"]
    assert not any(
        p.get("displaced") for p in previous["packets"] if p["id"] != pair["id"]
    )
    rescue = next(p for p in previous["packets"] if p["id"] == pair["id"])
    assert rescue["recoverable_items"] == [old["items"][0]["id"]]
    assert mock.inquiry(app, set(), recipient="ou_fixture_3") == 1
    overlap = {
        "action": "reassign",
        "packet": pair["id"],
        "expert": "expert4",
        "expected": {pair["id"]: "revoked"},
    }
    assert first.post(route, json=overlap).status_code == 409
    assert (
        ok(
            first.post(
                route, json={**overlap, "retained_items": rescue["recoverable_items"]}
            )
        )["count"]
        == 1
    )
    assert work(first)["shortfall"] == 0
    assert len(cards(first)[0]) == 2 + int(same_creator)
    assert mock.inquiry(app, set(), recipient="ou_fixture_4", message="om_rescue") == 1


def test_restored_overlap_across_managers_must_block_mock_retries(managers):
    app, first, second = managers
    old = publish(first)
    before, state = cards(first)
    assert state == "ready" and len(before) == 2

    def expiry(stamp):
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE rev_campaigns SET expires_at=? WHERE tenant='jc' AND id=?",
                    (stamp, old["id"]),
                ).rowcount
                == 1
            )

    expired = "2020-01-01T00:00:00+00:00"
    expiry(expired)
    current = publish(second, experts=["expert3", "expert4"])
    newer, state = cards(second)
    assert state == "ready" and len(newer) == 2
    expiry(old["expires_at"])
    for manager, expected, target in [(first, before, old), (second, newer, current)]:
        assert [c["id"] for c in mock.current(manager)] == [target["id"]]
        assert cards(manager) == ([], "conflicting_campaigns")
        assert (
            mock.mock_attempt(
                manager,
                mock.CHANNEL,
                mock.MEMBERS,
                expected[0],
                httpx.MockTransport(
                    lambda request: pytest.fail("overlapping delivery")
                ),
            )
            == "inactive"
        )
    expiry(expired)
    assert cards(first) == ([], "ready") and cards(second) == (newer, "ready")


@pytest.mark.parametrize("mixed", [True, False])
def test_partially_replaced_v1_cannot_claim_the_next_version(managers, mixed):
    from tests.test_review_split_closure import change
    from tests.test_reviews import plan

    app, first, second = managers
    original = publish(first, samples=["MC-01", "MC-02"] if mixed else ["MC-02"])
    target = next(i for i in original["items"] if i["sample"] == "MC-02")
    packet = max(original["packets"], key=lambda p: p["count"])

    def withdraw(manager, c, p):
        assert (
            ok(
                manager.post(
                    ROOT + "/campaigns/" + c["id"] + "/actions",
                    json={"action": "revoke", "packet": p["id"]},
                )
            )["count"]
            == 1
        )

    withdraw(first, original, packet)
    last = publish(second, samples=["MC-02"], experts=["expert3"])
    for revision in (2, 3):
        change(app, "MC-02")
        withdraw(second, last, last["packets"][0])
        authority = (
            {"reissue_item": target["id"]} if mixed else {"reissue_for": original["id"]}
        )
        body = plan(samples=["MC-02"], experts=["expert4"], **authority)
        assert first.post(ROOT + "/preview", json=body).status_code == 409
        last = publish(
            second, samples=["MC-02"], experts=["expert3"], reissue_for=last["id"]
        )
        assert last["items"][0]["revision"] == revision
        assert work(first)["shortfall"] == int(mixed)
        assert work(second)["shortfall"] == 0 and work(second)["pending"] == 1
        assert len(cards(second)[0]) == 1 and len(cards(first)[0]) == int(mixed)


def test_missing_cross_manager_check_cannot_authorize_a_mock_retry(
    managers, monkeypatch
):
    _, manager, _ = managers
    campaign = publish(manager)
    planned, state = cards(manager)
    assert state == "ready" and len(planned) == 2
    campaign.pop("delivery_conflict", None)
    monkeypatch.setattr(mock, "current", lambda _: [campaign])
    assert cards(manager) == ([], "eligibility_unknown")
    assert (
        mock.mock_attempt(
            manager,
            mock.CHANNEL,
            mock.MEMBERS,
            planned[0],
            httpx.MockTransport(lambda request: pytest.fail("unchecked delivery")),
        )
        == "inactive"
    )
