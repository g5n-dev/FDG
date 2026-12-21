"""A held-out family removes the whole affected survey from operational views."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_reviews import ROOT, invitation, ok, publish, sheet, submit_all


@pytest.fixture
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


def hold_out_family(app, sid):
    # Keep the original unmodified. A sibling is enough to isolate its family.
    with app.state.connect(write=True) as db:
        db.execute(
            """INSERT INTO samples
            SELECT tenant,'held-sibling',title,turns,score,uncertainty,tags,chat,outputs,
                   trace,json_set(meta,'$.holdout',1),revision,created_at FROM samples
            WHERE tenant='jc' AND id=?""",
            (sid,),
        )


def board(fde):
    portfolio = ok(fde.get("/api/dashboard"))["portfolio"]
    jc = next(row for row in portfolio if row["id"] == "jc")
    return {key: jc[key] for key in ("campaigns", "submitted", "pending", "conflicts")}


def test_whole_campaign_disappears_without_hiding_other_campaigns_or_tenants(app):
    fde = client_for(app)
    mixed = publish(fde, samples=["MC-01", "MC-02"])
    clean = publish(fde, samples=["LC-07"])
    other = publish(client_for(app, tenant="hl"))
    two = next(p for p in mixed["packets"] if p["count"] == 2)
    one = next(p for p in mixed["packets"] if p["count"] == 1)
    expert = client_for(app, two["expert"])
    peer = client_for(app, one["expert"])
    path = invitation(two)
    doc = ok(expert.post(path + "/claim"))
    assert len(doc["questions"]) == 2
    ok(expert.post(path + "/submit", json=sheet(doc)))
    ok(peer.post(invitation(one) + "/claim"))
    assert board(fde) == dict(campaigns=2, submitted=2, pending=3, conflicts=0)
    assert len(ok(expert.get(ROOT + "/tasks"))["items"]) == 2
    hold_out_family(app, "MC-02")
    assert ok(fde.get(ROOT + "/campaigns"))["items"] == [clean]
    totals = board(fde)
    assert totals == dict(campaigns=1, submitted=0, pending=2, conflicts=0)
    for client, packet in [(expert, two), (peer, one)]:
        tasks = ok(client.get(ROOT + "/tasks"))["items"]
        assert len(tasks) == 1
        assert tasks[0]["token"] in {p["token"] for p in clean["packets"]}
        ok(client.get(invitation(tasks[0])))
        url = invitation(packet)
        assert client.get(url).status_code == 409
        assert client.get(url + "/status").status_code == 409
        assert client.get(url + "/surface").status_code == 409
        assert client.post(url + "/claim").status_code == 409
        assert (
            client.post(ROOT + "/locate", json={"token": packet["token"]}).status_code
            == 404
        )
    assert peer.post(invitation(one) + "/decline").status_code == 409
    assert (
        fde.post(
            f"{ROOT}/campaigns/{mixed['id']}/actions", json={"action": "remind"}
        ).status_code
        == 404
    )
    other_packet = next(p for p in other["packets"] if p["expert"] == two["expert"])
    assert (
        ok(expert.post(ROOT + "/locate", json={"token": other_packet["token"]}))[
            "tenant"
        ]
        == "hl"
    )
    ok(client_for(app, two["expert"], "hl").get(invitation(other_packet)))
    ok(
        client_for(app, "admin").post(
            "/api/members/fde/fde-scope",
            json={"previous": "fde", "role": "fde_summary"},
        )
    )
    assert ok(client_for(app).get(ROOT + "/summary")) == totals


def test_partition_change_hides_review_queues_while_preserving_sealed_answers(app):
    fde, owner, arbiter = (
        client_for(app, name) for name in ("fde", "owner", "arbiter")
    )
    mixed = publish(fde, samples=["MC-01", "MC-02"])
    submit_all(app, mixed, disagreement=True)
    owner_task, arbiter_task = [
        ok(c.get(ROOT + "/tasks"))["items"][0] for c in (owner, arbiter)
    ]
    assert board(fde) == dict(campaigns=1, submitted=3, pending=0, conflicts=1)
    hold_out_family(app, "MC-02")
    for client, task in [(owner, owner_task), (arbiter, arbiter_task)]:
        assert not ok(client.get(ROOT + "/tasks"))["items"]
        assert client.get(ROOT + "/items/" + task["id"]).status_code == 404
    assert board(fde) == dict(campaigns=0, submitted=0, pending=0, conflicts=0)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_slots WHERE answer IS NOT NULL"
            ).fetchone()[0]
            == 3
        )
