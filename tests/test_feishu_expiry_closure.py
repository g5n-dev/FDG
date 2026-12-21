"""A historical receipt does not make a closed campaign a live delivery target."""

from importlib import import_module

import httpx
import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_reviews import ROOT, invitation, ok, publish, sheet

mock = import_module("manual.intent-audit.probe_feishu_depth")


def plan(fde):
    return mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)


def test_expired_partial_campaign_neither_blocks_nor_receives_new_invitations(tmp_path):
    path = tmp_path / "temporary.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as fde:
        old = publish(fde)
        original, _ = plan(fde)
        assert len(original) == 2
        first, second = old["packets"]
        with client_for(app, first["expert"]) as expert:
            url = invitation(first)
            body = sheet(ok(expert.post(url + "/claim")))
            receipt = ok(expert.post(url + "/submit", json=body))
        assert len(plan(fde)[0]) == 1
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE rev_campaigns SET expires_at='2020-01-01T00:00:00+00:00' WHERE tenant='jc' AND id=?",
                (old["id"],),
            )
        assert plan(fde) == ([], "ready")
        new = publish(fde, experts=["expert3", "expert4"])
        independent = publish(fde, samples=["LC-07"], experts=["expert5", "expert6"])
        assert new["items"][0]["sample"] == old["items"][0]["sample"] == "MC-01"
        assert new["items"][0]["revision"] == old["items"][0]["revision"] == 1
        assert independent["required"] == new["required"] == 2
        cards, state = plan(fde)
        assert (state, len(cards)) == ("ready", 4)
        assert {card["receive_id"] for card in cards} == {
            mock.MEMBERS[(*mock.CHANNEL, p["expert"])]
            for c in [new, independent]
            for p in c["packets"]
        }
        assert not {r["uuid"] for r in original} & {r["uuid"] for r in cards}
        # Simulate overlapping open activities. The real conflict must still block.
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE rev_campaigns SET expires_at=? WHERE tenant='jc' AND id=?",
                (old["expires_at"], old["id"]),
            )
        assert plan(fde) == ([], "conflicting_campaigns")
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE rev_campaigns SET expires_at='2020-01-01T00:00:00+00:00' WHERE tenant='jc' AND id=?",
                (old["id"],),
            )
    app = create_app(path, testing=True)
    with client_for(app) as fde:
        assert plan(fde) == (cards, "ready")

        def unexpected(request):
            pytest.fail("Expired card reached the transport")

        for original_card in original:
            assert (
                mock.mock_attempt(
                    fde,
                    mock.CHANNEL,
                    mock.MEMBERS,
                    original_card,
                    httpx.MockTransport(unexpected),
                )
                == "inactive"
            )
        dashboard = ok(fde.get("/api/dashboard"))["review_work"]
        assert dashboard["pending"] == 4 and dashboard["submitted"] == 1
    with client_for(app, first["expert"]) as expert:
        proof = ok(expert.post(url + "/receipt-check", json=body))
        assert proof == {
            "submission": "matched",
            "receipt": {**receipt, "expires_at": "2020-01-01T00:00:00+00:00"},
        }
    with client_for(app, second["expert"]) as expert:
        assert expert.get(invitation(second)).status_code == 404
        assert ok(expert.get(ROOT + "/tasks"))["items"][0]["status"] == "expired"
    for i in range(1, 7):
        assert mock.inquiry(
            app, set(), recipient=f"ou_fixture_{i}", message=f"om_expiry_{i}"
        ) == int(i > 2)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.submit'"
            ).fetchone()[0]
            == 1
        )


def test_withdrawn_partial_campaign_keeps_receipt_but_not_a_reminder(tmp_path):
    app = create_app(tmp_path / "withdraw.sqlite3", testing=True)
    with client_for(app) as fde:
        old = publish(fde)
        original, _ = plan(fde)
        first, second = old["packets"]
        with client_for(app, first["expert"]) as expert:
            url = invitation(first)
            body = sheet(ok(expert.post(url + "/claim")))
            receipt = ok(expert.post(url + "/submit", json=body))
        route = ROOT + "/campaigns/" + old["id"] + "/actions"
        assert (
            ok(
                fde.post(
                    route,
                    json={"action": "revoke", "expected": {second["id"]: "invited"}},
                )
            )["count"]
            == 1
        )
        assert plan(fde) == ([], "ready")
        new = publish(fde, experts=["expert3", "expert4"])
        assert [i["sample"] for i in new["items"]] == [
            i["sample"] for i in old["items"]
        ]
        current, state = plan(fde)
        assert state == "ready" and len(current) == 2
        assert {row["receive_id"] for row in current} == {
            "ou_fixture_3",
            "ou_fixture_4",
        }
        assert not {row["uuid"] for row in current} & {row["uuid"] for row in original}
        assert (
            len(
                [
                    c
                    for c in mock.current(fde)
                    if c["id"] == old["id"] and c["received"] == 1 and c["revoked_at"]
                ]
            )
            == 1
        )
    with client_for(app, first["expert"]) as expert:
        assert ok(expert.post(url + "/receipt-check", json=body)) == {
            "submission": "matched",
            "receipt": receipt,
        }
    with client_for(app, second["expert"]) as expert:
        assert expert.get(invitation(second)).status_code == 404
