"""A missing original gold owner must leave a visible, non-transferable work item."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager, work
from tests.test_member_change_closure import condition, member
from tests.test_review_partition import board, hold_out_family
from tests.test_reviews import ROOT, invitation, ok, publish, sheet, submit_all


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
            db.execute("""INSERT INTO users SELECT 'owner2','owner2','后备负责人',password_hash,1
                          FROM users WHERE id='owner'""")
        with client_for(app) as manager, client_for(app, "admin") as admin:
            yield app, manager, admin
    finally:
        app.state.tmpdir.cleanup()


def grant(admin, person):
    ok(
        admin.post(
            "/api/members", json={"username": person, "role": "owner", "existing": True}
        )
    )


def remove(admin):
    ok(admin.delete("/api/members/owner", headers=condition(member(admin, "owner"))))


def tasks(c):
    return [x["id"] for x in ok(c.get(ROOT + "/tasks"))["items"]]


def blocked(c):
    cards = ok(c.get(ROOT + "/campaigns"))["items"]
    stats = work(c)
    waiting = [i["id"] for card in cards for i in card["items"] if i["awaiting_owner"]]
    assert stats["awaiting_owner"] == len(waiting)
    assert bool(stats["owner_focus"]) == bool(waiting)
    return waiting, stats


@pytest.mark.parametrize("when", ["before_second_receipt", "after_sealing"])
@pytest.mark.parametrize("kind", ["label", "rating"])
def test_original_owner_absence_and_restore_keep_receipts_and_no_auto_transfer(
    desk, when, kind
):
    app, manager, admin = desk
    campaign = publish(manager, kind=kind)
    item = campaign["items"][0]["id"]
    url = ROOT + "/items/" + item
    with client_for(app, "owner") as prior:
        for index, packet in enumerate(campaign["packets"]):
            if index == 1 and when == "before_second_receipt":
                remove(admin)
                waiting, stats = blocked(manager)
                assert not waiting and stats["pending"] == 1
            with client_for(app, packet["expert"]) as expert:
                path = invitation(packet)
                body = sheet(ok(expert.post(path + "/claim")))
                receipt = ok(expert.post(path + "/submit", json=body))
                assert (
                    receipt["receipt"]
                    and ok(expert.post(path + "/submit", json=body)) == receipt
                )
        if when == "after_sealing":
            assert tasks(prior) == [item]
            remove(admin)
        assert prior.get(url).status_code == 401
    grant(admin, "owner2")
    with client_for(app, "owner2") as backup:
        assert tasks(backup) == [] and backup.get(url).status_code == 404
        waiting, stats = blocked(manager)
        assert (
            waiting == [item]
            and stats["owner_focus"] == stats["focus"] == campaign["id"]
        )
        assert (
            stats["pending"]
            == stats["shortfall"]
            == stats["conflicts"]
            == stats["missing_evidence"]
            == 0
        )
        assert stats["submitted"] == 2
        assert board(manager) == {
            "campaigns": 1,
            "pending": 0,
            "submitted": 2,
            "conflicts": 0,
        }
        card = ok(manager.get(ROOT + "/campaigns"))["items"][0]
        assert (
            "owner" not in card
            and "owner" not in card["items"][0]
            and card["items"][0]["state"] == "ready"
        )
        with (
            client_for(app, "second-fde") as colleague,
            client_for(app, "owner", "hl") as other,
        ):
            assert blocked(colleague)[0] == [] and not work(colleague)["focus"]
            assert tasks(other) == [] and other.get(url).status_code == 404
        grant(admin, "owner")
        with client_for(app, "owner") as restored:
            assert tasks(restored) == [item] and tasks(backup) == []
            assert restored.get(url).status_code == 200
            waiting, stats = blocked(manager)
            assert not waiting and stats["owner_focus"] is stats["focus"] is None
            assert stats["submitted"] == 2
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE tenant='jc' AND status='submitted'"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM rev_items WHERE tenant='jc' AND state='ready'"
            ).fetchone()[0]
            == 1
        )


def test_owner_focus_is_separate_from_live_collection_conflict_and_stale_source(desk):
    app, manager, _ = desk
    sealed = publish(manager, samples=["MC-01", "MC-02"], hours=12)
    submit_all(app, sealed)
    first, second = [item["id"] for item in sealed["items"]]
    active = publish(manager, samples=["LC-07"], hours=36)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE users SET active=0 WHERE id='owner'")
    waiting, stats = blocked(manager)
    assert waiting == [first, second] and stats["submitted"] == 3
    assert stats["owner_focus"] == sealed["id"] and stats["focus"] == active["id"]
    assert stats["pending"] == 2
    submit_all(app, active, disagreement=True)
    waiting, stats = blocked(manager)
    assert waiting == [first, second] and stats["missing_evidence"] == 1
    assert stats["owner_focus"] == sealed["id"] and stats["focus"] == active["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    waiting, stats = blocked(manager)
    assert (
        waiting == [second]
        and stats["missing_evidence"] == 2
        and stats["submitted"] == 5
    )
    hold_out_family(app, "MC-01")
    waiting, stats = blocked(manager)
    assert (
        not waiting and stats["owner_focus"] is None and stats["focus"] == active["id"]
    )
    assert stats["missing_evidence"] == 1 and stats["submitted"] == 2


def test_dispute_needs_arbiter_before_owner_even_when_membership_is_missing(desk):
    app, manager, admin = desk
    campaign = publish(manager)
    submit_all(app, campaign, disagreement=True)
    remove(admin)
    waiting, stats = blocked(manager)
    assert (
        not waiting
        and stats["owner_focus"] is None
        and stats["focus"] == campaign["id"]
    )
    assert stats["conflicts"] == 1 and stats["submitted"] == 2
    with client_for(app, "arbiter") as arbiter:
        assert tasks(arbiter) == [campaign["items"][0]["id"]]


@pytest.mark.parametrize("prior", ["replaced", "submitted"])
@pytest.mark.parametrize("role", ["owner", "arbiter"])
def test_sealed_question_never_hides_historical_reviewer_conflicts(desk, role, prior):
    app, manager, admin = desk
    campaign = publish(manager)
    item = campaign["items"][0]["id"]
    submit_all(app, campaign, disagreement=role == "arbiter")
    # Model a legacy import. Modern membership changes cannot swap these roles.
    with app.state.connect(write=True) as db:
        if prior == "replaced":
            db.execute(
                """INSERT INTO rev_packets(tenant,id,campaign,expert,token,status,updated_at)
                VALUES ('jc','historical',?,?,'historical','replaced','2025-01-01')""",
                (campaign["id"], role),
            )
            db.execute(
                "INSERT INTO rev_slots VALUES('jc','historical',?,1,0,NULL)", (item,)
            )
        else:
            assert (
                db.execute(
                    """UPDATE rev_packets SET expert=? WHERE tenant='jc' AND campaign=?
                AND expert='expert1' AND status='submitted'""",
                    (role, campaign["id"]),
                ).rowcount
                == 1
            )
    ok(admin.delete("/api/members/" + role, headers=condition(member(admin, role))))
    ok(
        admin.post(
            "/api/members", json={"username": role, "role": role, "existing": True}
        )
    )
    with client_for(app, role) as reviewer:
        assert tasks(reviewer) == []
        assert reviewer.get(ROOT + "/items/" + item).status_code == 404
    detail = ok(manager.get(ROOT + "/campaigns"))["items"][0]
    row = detail["items"][0]
    assert row["awaiting_" + role] and row["independence_conflict"]
    assert all(p.get("expert") != role for p in detail["packets"])
    assert sum(p["name"] == "历史指派" for p in detail["packets"]) == 1
    assert "owner" not in row and "arbiter" not in row and "answers" not in row
    blocked_ids, stats = blocked(manager)
    assert blocked_ids == ([item] if role == "owner" else [])
    assert stats["submitted"] == 2 and stats["focus"] == campaign["id"]
    assert stats["pending"] == stats["missing_evidence"] == 0
    assert stats["conflicts"] == (1 if role == "arbiter" else 0)
    if role == "arbiter":
        path = f"{ROOT}/campaigns/{campaign['id']}/items/{item}/assign-arbiter"
        rejected = manager.post(path)
        assert rejected.status_code == 409 and "添加独立仲裁员" in rejected.text
    with app.state.connect(write=True) as db:
        assert db.execute("SELECT count(*) FROM rev_arbiter_history").fetchone()[0] == 0
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    stale = ok(manager.get(ROOT + "/campaigns"))["items"][0]["items"][0]
    assert stale["question_changed"] and not stale["awaiting_" + role]
    assert not stale.get("independence_conflict")
    assert work(manager)["missing_evidence"] == 1
