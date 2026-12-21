"""Offline, same SQLite database across isolated FDG processes and reviewers."""

import json
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from importlib import import_module
from multiprocessing import get_context

import httpx
import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_reviews import ROOT, invitation, ok, publish, sheet

mock = import_module("manual.intent-audit.probe_feishu_depth")


def _inquire(path):
    return mock.inquiry(create_app(path, testing=True), set(), message="om_concurrent")


def test_inquiry_is_single_use_across_workers_and_restart(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    first = create_app(path, testing=True)
    with client_for(first) as fde:
        campaign = publish(fde)
    with ProcessPoolExecutor(2, mp_context=get_context("spawn")) as pool:
        results = list(pool.map(_inquire, [path, path]))
    assert sorted(results, key=str) == [1, "duplicate"]
    assert _inquire(path) == "duplicate"
    restarted = create_app(path, testing=True)
    assert mock.inquiry(restarted, set(), message=" ") == "ignored"
    assert mock.inquiry(restarted, set(), message="om_new") == 1
    with client_for(restarted) as fde:
        assert mock.current(fde) == [campaign]
    with restarted.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE status='invited'"
            ).fetchone()[0]
            == 2
        )


def test_failed_inquiry_is_not_consumed_and_reassignment_rechecks_current_expert(
    tmp_path, monkeypatch
):
    path = tmp_path / "synthetic.sqlite3"
    first = create_app(path, testing=True)
    with client_for(first) as fde:
        campaign = publish(fde)
        (old,) = (p for p in campaign["packets"] if p["expert"] == "expert1")
        original = mock.client_for
        with monkeypatch.context() as m:

            def unavailable(*args, **kwargs):
                raise TimeoutError("simulated unavailable")

            m.setattr(mock, "client_for", unavailable)
            with pytest.raises(TimeoutError):
                mock.inquiry(first, set())
        assert mock.client_for is original
        assert mock.inquiry(first, set()) == 1
        ok(
            fde.post(
                ROOT + "/campaigns/" + campaign["id"] + "/actions",
                json={"action": "reassign", "packet": old["id"], "expert": "expert3"},
            )
        )
    restarted = create_app(path, testing=True)
    assert mock.inquiry(restarted, set()) == "duplicate"
    assert mock.inquiry(restarted, set(), message="om_fresh") == 0
    assert (
        mock.inquiry(restarted, set(), message="om_next", recipient="ou_fixture_3") == 1
    )


@pytest.mark.parametrize("other", ["withdraw", "reassign", "submit"])
def test_confirmation_cannot_follow_a_changed_assignment(tmp_path, other):
    path = tmp_path / "synthetic.sqlite3"
    first = create_app(path, testing=True)
    second = create_app(path, testing=True)
    with client_for(first) as fde, client_for(second) as peer:
        campaign = publish(fde)
        old = campaign["packets"][0]
        route = ROOT + "/campaigns/" + campaign["id"] + "/actions"
        action = {
            "action": "revoke",
            "expected": {p["id"]: p["status"] for p in campaign["packets"]},
        }
        if other == "withdraw":
            action = {
                "action": "reassign",
                "expert": "expert3",
                "packet": old["id"],
                "expected": {old["id"]: old["status"]},
            }
            ok(peer.post(route, json={"action": "revoke", "packet": old["id"]}))
        if other == "reassign":
            ok(
                peer.post(
                    route,
                    json={
                        "action": "reassign",
                        "expert": "expert3",
                        "packet": old["id"],
                    },
                )
            )
        if other == "submit":
            with client_for(second, old["expert"]) as expert:
                url = invitation(old)
                doc = ok(expert.post(url + "/claim"))
                assert ok(expert.post(url + "/submit", json=sheet(doc)))["receipt"]
        updated = mock.current(peer)[0]
        assert fde.post(route, json=action).status_code == 409
        assert mock.current(peer) == [updated]
        if other == "withdraw":
            action["expected"] = {old["id"]: "revoked"}
            assert ok(fde.post(route, json=action))["count"] == 1
        else:
            action["expected"] = {
                p["id"]: p["status"]
                for p in updated["packets"]
                if p["status"] == "invited"
            }
            assert ok(fde.post(route, json=action))["count"] == len(action["expected"])
        assert mock.current(fde)[0]["received"] == int(other == "submit")


def test_simultaneous_bulk_withdraw_and_reassignment_have_one_winner(tmp_path):
    path = tmp_path / "synthetic.sqlite3"
    first = create_app(path, testing=True)
    second = create_app(path, testing=True)
    with client_for(first) as fde, client_for(second) as peer:
        campaign = publish(fde)
        old = campaign["packets"][0]
        route = ROOT + "/campaigns/" + campaign["id"] + "/actions"
        actions = [
            {
                "action": "revoke",
                "expected": {p["id"]: p["status"] for p in campaign["packets"]},
            },
            {
                "action": "reassign",
                "packet": old["id"],
                "expert": "expert3",
                "expected": {old["id"]: old["status"]},
            },
        ]
        with ThreadPoolExecutor(2) as pool:
            codes = list(
                pool.map(
                    lambda a: a[0].post(route, json=a[1]).status_code,
                    zip([fde, peer], actions),
                )
            )
        assert sorted(codes) == [200, 409]
        current = mock.current(fde)[0]
        assert current["effective_packets"] == (0 if codes[0] == 200 else 2)
        assert (
            len(mock.prepare(peer, mock.CHANNEL, mock.MEMBERS)[0])
            == current["effective_packets"]
        )


def test_inflight_reassignment_cannot_be_counted_or_marked_as_delivered(
    tmp_path, monkeypatch
):
    path = tmp_path / "synthetic.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as fde:
        c = publish(fde)
        p = next(packet for packet in c["packets"] if packet["expert"] == "expert1")
        original = mock.client_for

        def changing_client(*args):
            expert = original(*args)
            read = expert.get

            def switch(path, *args, **kwargs):
                response = read(path, *args, **kwargs)
                if path.endswith("/status"):
                    assert ok(response)["status"] == "invited"
                    payload = {
                        "action": "reassign",
                        "packet": p["id"],
                        "expert": "expert3",
                    }
                    assert (
                        ok(
                            fde.post(
                                ROOT + "/campaigns/" + c["id"] + "/actions",
                                json=payload,
                            )
                        )["count"]
                        == 1
                    )
                return response

            expert.get = switch
            return expert

        with monkeypatch.context() as m:
            m.setattr(mock, "client_for", changing_client)
            assert mock.inquiry(app, set()) == "changed"
        assert mock.inquiry(app, set()) == 0
        assert mock.inquiry(app, set()) == "duplicate"


def test_distinct_mock_databases_with_equal_stems_are_independent(tmp_path):
    apps = [
        create_app(tmp_path / name, testing=True)
        for name in ["workspace.db", "workspace.sqlite3"]
    ]
    with client_for(apps[0]) as fde:
        publish(fde)
    seen = set()
    assert mock.inquiry(apps[0], seen) == 1
    assert mock.inquiry(apps[1], seen) == 0
    assert mock.inquiry(apps[0], set()) == "duplicate"


@pytest.mark.parametrize("change", ["unlink", "ambiguous", "rebind", "other_workspace"])
def test_inquiry_rechecks_contact_before_consuming_message(
    tmp_path, monkeypatch, change
):
    path = tmp_path / "synthetic.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as fde:
        publish(fde)
    before = mock.MEMBERS.copy()
    after = before.copy()
    recipient = before[(*mock.CHANNEL, "expert1")]
    if change in ("unlink", "rebind"):
        del after[(*mock.CHANNEL, "expert1")]
    if change in ("ambiguous", "rebind"):
        after[(*mock.CHANNEL, "expert3")] = recipient
    if change == "other_workspace":
        after[("hl", *mock.CHANNEL[1:], "expert3")] = recipient
    real_read = mock._current_invitations
    reads = []

    def refresh(*args):
        waiting = real_read(*args)
        reads.append(len(waiting))
        monkeypatch.setattr(mock, "MEMBERS", after)
        return waiting

    seen = set()
    with monkeypatch.context() as patch:
        patch.setattr(mock, "_current_invitations", refresh)
        reply = mock.inquiry(app, seen, recipient=recipient)
    assert reads == [1]
    restarted = create_app(path, testing=True)
    if change == "other_workspace":
        assert reply == 1
    else:
        assert reply == ("changed" if change == "rebind" else "unbound")
        assert not seen
        if change != "rebind":
            assert mock.inquiry(restarted, seen, recipient=recipient) == "unbound"
            monkeypatch.setattr(mock, "MEMBERS", before)
        assert mock.inquiry(restarted, seen, recipient=recipient) == int(
            change != "rebind"
        )
    assert mock.inquiry(restarted, set(), recipient=recipient) == "duplicate"
    assert len(seen) == 1


@pytest.mark.parametrize("failure", [httpx.ReadError, httpx.RemoteProtocolError])
def test_interrupted_mock_reply_and_restart_do_not_create_a_submission(
    tmp_path, failure
):
    path = tmp_path / "synthetic.sqlite3"
    app = create_app(path, testing=True)
    calls = []
    accepted = {}

    def endpoint(request):
        body = json.loads(request.content)
        calls.append(body)
        message = accepted.setdefault(body["uuid"], "om_once")
        if len(calls) == 1:
            raise failure("lost reply after acceptance", request=request)
        return httpx.Response(200, json={"code": 0, "data": {"message_id": message}})

    def attempt(fde, card):
        return mock.mock_attempt(
            fde, mock.CHANNEL, mock.MEMBERS, card, httpx.MockTransport(endpoint)
        )

    with client_for(app) as fde:
        campaign = publish(fde)
        target = next(p for p in campaign["packets"] if p["expert"] == "expert1")
        cards, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
        assert state == "ready"
        card = next(c for c in cards if c["receive_id"] == "ou_fixture_1")
        assert attempt(fde, card) == "unknown"
        assert calls == [card] and mock.current(fde)[0]["received"] == 0

    restarted = create_app(path, testing=True)
    with client_for(restarted) as fde, client_for(restarted, "expert1") as expert:
        assert attempt(fde, card) == "accepted"
        assert mock.current(fde)[0]["received"] == 0
        url = invitation(target)
        body = sheet(ok(expert.post(url + "/claim")))
        submitted = ok(expert.post(url + "/submit", json=body))
        assert (
            submitted["receipt"]
            and ok(expert.post(url + "/submit", json=body)) == submitted
        )
        assert attempt(fde, card) == "inactive"
        assert calls == [card, card] and len(accepted) == 1
        assert mock.current(fde)[0]["received"] == 1
        assert mock.inquiry(restarted, set()) == 0
