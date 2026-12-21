"""Link task eligibility, local reminders, and the isolated Feishu exercise."""

import importlib
import json

import httpx
import pytest

from tests.support import client_for, fresh_app
from tests.test_review_partition import board
from tests.test_reviews import ROOT, invitation, ok, publish, sheet


@pytest.fixture
def bridge():
    probe = importlib.import_module("manual.intent-audit.probe_feishu_depth")
    app = fresh_app()
    try:
        with client_for(app) as fde:
            yield probe, app, fde
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("change", ["revision", "prompt", "cutoff"])
def test_stale_answer_sheet_never_becomes_an_actionable_feishu_invitation(
    bridge, change
):
    mock, app, fde = bridge
    campaign = publish(fde, samples=["MC-01", "MC-02"])
    pair = next(p for p in campaign["packets"] if p["count"] == 2)
    single = next(p for p in campaign["packets"] if p["count"] == 1)
    route = ROOT + "/campaigns/" + campaign["id"] + "/actions"
    assert len(mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)[0]) == 2
    with client_for(app, pair["expert"]) as expert:
        path = invitation(pair)
        before = ok(expert.post(path + "/claim"))
        assert len(before["questions"]) == 2
        with app.state.connect(write=True) as db:
            if change == "revision":
                sql = "revision=revision+1"
            elif change == "prompt":
                sql = "meta=json_set(meta,'$.question','合成新题面')"
            else:
                sql = "meta=json_set(meta,'$.cutoff',0)"
            assert (
                db.execute(
                    "UPDATE samples SET " + sql + " WHERE tenant='jc' AND id='MC-02'"
                ).rowcount
                == 1
            )
        assert expert.get(path + "/status").status_code in (409, 422)
        messages, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
        assert state == "ready"
        assert [m["receive_id"] for m in messages] == [
            mock.MEMBERS[(*mock.CHANNEL, single["expert"])]
        ]
        assert not ok(expert.get(ROOT + "/tasks"))["items"]
        assert (
            expert.post(ROOT + "/locate", json={"token": pair["token"]}).status_code
            == 404
        )
        assert board(fde)["pending"] == 1
        assert ok(fde.post(route, json={"action": "remind"}))["count"] == 1
        observed = mock.current(fde)[0]
        assert (
            observed["effective"] == 1
            and observed["shortfall"] == 2
            and observed["received"] == 0
        )
        stale = next(p for p in observed["packets"] if p["id"] == pair["id"])
        assert (
            stale["status"] == "stale"
            and "token" not in stale
            and not stale["reminder_at"]
        )
        assert (
            ok(fde.post(route, json={"action": "revoke", "packet": pair["id"]}))[
                "count"
            ]
            == 1
        )
    with client_for(app, single["expert"]) as peer:
        original = ok(peer.post(invitation(single) + "/claim"))
        assert ok(peer.post(invitation(single) + "/submit", json=sheet(original)))[
            "receipt"
        ]
    assert mock.current(fde)[0]["received"] == 1 and board(fde)["pending"] == 0
    assert mock.prepare(fde, mock.CHANNEL, mock.MEMBERS) == ([], "ready")


@pytest.mark.parametrize("binding", ["unbound", "ambiguous", "other_workspace"])
def test_binding_error_is_local_to_this_workspace_and_assignee(bridge, binding):
    probe, _, fde = bridge
    publish(fde)
    bindings = probe.MEMBERS.copy()
    if binding == "unbound":
        del bindings[(*probe.CHANNEL, "expert1")]
    elif binding == "ambiguous":
        bindings[(*probe.CHANNEL, "expert4")] = "ou_fixture_1"
    else:
        bindings[("hl", *probe.CHANNEL[1:], "expert4")] = "ou_fixture_1"
    cards, state = probe.prepare(fde, probe.CHANNEL, bindings)
    assert {c["receive_id"] for c in cards} == (
        {"ou_fixture_2"}
        if binding != "other_workspace"
        else {"ou_fixture_1", "ou_fixture_2"}
    )
    assert (
        state
        == {
            "unbound": "unbound_expert",
            "ambiguous": "ambiguous_identity",
            "other_workspace": "ready",
        }[binding]
    )


def test_mock_inquiry_after_membership_loss_and_recovery(bridge):
    probe, app, fde = bridge
    campaign = publish(fde)
    old = next(p for p in campaign["packets"] if p["expert"] == "expert1")
    seen = set()
    assert probe.inquiry(app, seen) == 1
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "DELETE FROM memberships WHERE tenant='jc' AND user_id='expert1'"
            ).rowcount
            == 1
        )
    assert probe.inquiry(app, seen, message="om_retry") == "unbound"
    with app.state.connect(write=True) as db:
        db.execute("INSERT INTO memberships VALUES('jc','expert1','expert')")
    assert probe.inquiry(app, seen, message="om_restored") == 0
    with client_for(app, "expert1") as restored:
        assert restored.post(invitation(old) + "/claim").status_code == 404
    assert board(fde)["pending"] == 1


def test_mock_replay_rechecks_a_withdrawn_invitation(bridge, monkeypatch):
    probe, _, fde = bridge
    campaign = publish(fde)
    calls = []
    original = httpx.MockTransport.handle_request

    def record(transport, request):
        response = original(transport, request)
        card = json.loads(request.content)
        calls.append(card["receive_id"])
        if len(calls) == 1:
            target = next(
                p
                for p in campaign["packets"]
                if probe.MEMBERS[(*probe.CHANNEL, p["expert"])] == calls[0]
            )
            path = ROOT + "/campaigns/" + campaign["id"] + "/actions"
            assert (
                ok(fde.post(path, json={"action": "revoke", "packet": target["id"]}))[
                    "count"
                ]
                == 1
            )
        return response

    monkeypatch.setattr(httpx.MockTransport, "handle_request", record)
    result = probe.dry_run(fde)
    assert calls.count(calls[0]) == 1
    assert len(calls) == result["simulated_attempts"] == 3
    assert result["distinct_mock_messages"] == 2


@pytest.mark.parametrize(
    "change",
    ["unchanged", "withdraw", "reassign", "unlink", "rebind", "submit", "revision"],
)
def test_mock_accepted_timeout_revalidates_every_retry(bridge, change):
    probe, app, fde = bridge
    campaign = publish(fde)
    target = next(p for p in campaign["packets"] if p["expert"] == "expert1")
    bindings = probe.MEMBERS.copy()
    card = next(
        c
        for c in probe.prepare(fde, probe.CHANNEL, bindings)[0]
        if c["receive_id"] == "ou_fixture_1"
    )
    calls, receipts = [], {}

    def endpoint(request):
        body = json.loads(request.content)
        assert body == card
        calls.append(body["uuid"])
        accepted = receipts.setdefault(body["uuid"], "om_only")
        if len(calls) == 1:
            raise httpx.ReadTimeout("accepted, no response", request=request)
        return httpx.Response(200, json={"code": 0, "data": {"message_id": accepted}})

    def attempt():
        return probe.mock_attempt(
            fde, probe.CHANNEL, bindings, card, httpx.MockTransport(endpoint)
        )

    assert attempt() == "unknown"
    assert probe.current(fde)[0]["received"] == 0 and len(calls) == 1
    if change in ("withdraw", "reassign"):
        path = ROOT + "/campaigns/" + campaign["id"] + "/actions"
        payload = {"action": "revoke", "packet": target["id"]}
        if change == "reassign":
            payload.update(action="reassign", expert="expert3")
        assert ok(fde.post(path, json=payload))["count"] == 1
    elif change == "unlink":
        del bindings[(*probe.CHANNEL, "expert1")]
    elif change == "rebind":
        bindings[(*probe.CHANNEL, "expert1")] = "ou_rebound"
    elif change == "submit":
        with client_for(app, "expert1") as expert:
            form = ok(expert.post(invitation(target) + "/claim"))
            data = sheet(form)
            submitted = ok(expert.post(invitation(target) + "/submit", json=data))
            assert submitted["receipt"] and submitted == ok(
                expert.post(invitation(target) + "/submit", json=data)
            )
    elif change == "revision":
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
                ).rowcount
                == 1
            )
    assert attempt() == ("accepted" if change == "unchanged" else "inactive")
    assert len(receipts) == 1 and len(calls) == (2 if change == "unchanged" else 1)
    assert probe.current(fde)[0]["received"] == int(change == "submit")


def test_mock_acknowledgement_must_never_stand_in_for_an_answer(bridge):
    probe, _, fde = bridge
    publish(fde)
    cards, state = probe.prepare(fde, probe.CHANNEL, probe.MEMBERS)
    assert state == "ready" and len(cards) == 2
    with pytest.raises(ValueError, match="MockTransport"):
        probe.mock_attempt(fde, probe.CHANNEL, probe.MEMBERS, cards[0], None)

    responses = [
        (httpx.Response(503), "unknown"),
        (httpx.Response(200, content=b"{"), "unknown"),
        (
            httpx.Response(
                200, json={"code": False, "data": {"message_id": "om_invalid"}}
            ),
            "unknown",
        ),
        (httpx.Response(200, json={"code": 0, "data": {"message_id": " "}}), "unknown"),
        (httpx.Response(200, json={"code": 1001}), "rejected"),
        (
            httpx.Response(
                200, json={"code": 0, "data": {"message_id": "om_confirmed"}}
            ),
            "accepted",
        ),
    ]
    seen = []

    def reply(request):
        index = len(seen)
        seen.append(json.loads(request.content))
        return responses[index][0]

    for _, outcome in responses:
        result = probe.mock_attempt(
            fde, probe.CHANNEL, probe.MEMBERS, cards[0], httpx.MockTransport(reply)
        )
        assert result == outcome
    assert seen == [cards[0]] * len(responses)
    assert probe.current(fde)[0]["received"] == 0 and board(fde)["pending"] == 2
    assert probe.prepare(fde, probe.CHANNEL, probe.MEMBERS) == (cards, "ready")
