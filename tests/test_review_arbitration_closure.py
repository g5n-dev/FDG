"""Partial multi-question receipts must not allow stale or repeated arbitration."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import work
from tests.test_reviews import ROOT, answer, invitation, ok, publish, sheet


@pytest.fixture
def mixed():
    app = fresh_app()
    try:
        with client_for(app) as manager, client_for(app, "owner") as owner:
            campaign = publish(manager, samples=["MC-01", "MC-02"])
            disputed, ready = [x["id"] for x in campaign["items"]]
            for i, packet in enumerate(campaign["packets"]):
                with client_for(app, packet["expert"]) as expert:
                    path = invitation(packet)
                    doc = ok(expert.post(path + "/claim"))
                    body = sheet(doc, "周六" if i else "周日")
                    receipt = ok(expert.post(path + "/submit", json=body))
                    assert ok(expert.post(path + "/submit", json=body)) == receipt
                state = work(manager)
                if not i:
                    assert (
                        state["pending"],
                        state["submitted"],
                        state["conflicts"],
                    ) == (1, 2, 0)
                    assert [
                        r["id"] for r in ok(owner.get(ROOT + "/tasks"))["items"]
                    ] == [ready]
                    ok(
                        owner.post(
                            f"{ROOT}/items/{ready}/decision",
                            json={"action": "return", "reason": "第二题补充凭证"},
                        )
                    )
            state = work(manager)
            assert (
                state["submitted"],
                state["pending"],
                state["missing_evidence"],
                state["conflicts"],
            ) == (3, 0, 1, 1)
            yield app, manager, campaign["id"], disputed
    finally:
        app.state.tmpdir.cleanup()


def test_return_from_old_blind_screen_cannot_discard_another_device_judgment(mixed):
    app, manager, cid, iid = mixed
    url = f"{ROOT}/items/{iid}"
    with client_for(app, "arbiter") as first, client_for(app, "arbiter") as other:
        old = ok(first.get(url))
        assert "answers" not in old
        ok(
            other.post(
                url + "/decision",
                json={"action": "independent", "answer": answer(old["question"])},
            )
        )
        stale = {
            "action": "return",
            "reason": "旧窗口未见分歧",
            "review_version": old["review_version"],
        }
        assert first.post(url + "/decision", json=stale).status_code == 409
        latest = ok(first.get(url))
        assert latest["review_version"] != old["review_version"]
        assert latest["state"] == "arbitrating" and len(latest["answers"]) == 2
        assert work(manager)["conflicts"] == 1
        assert (
            first.post(
                url + "/decision", json={"action": "return", "reason": "无阶段的旧请求"}
            ).status_code
            == 409
        )
        confirmed = {
            **stale,
            "reason": "重新核对后仍需补证",
            "review_version": latest["review_version"],
        }
        assert ok(first.post(url + "/decision", json=confirmed)) == {
            "state": "needs_evidence"
        }
        assert first.post(url + "/decision", json=confirmed).status_code == 404
        assert (
            work(manager)["missing_evidence"] == 2 and work(manager)["conflicts"] == 0
        )
        with app.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE tenant='jc' AND action='reviews.return'"
                ).fetchone()[0]
                == 2
            )
            assert (
                db.execute(
                    "SELECT count(*) FROM gold WHERE source=?", (cid,)
                ).fetchone()[0]
                == 0
            )


@pytest.mark.parametrize("exposed", [True, False])
def test_reassigned_arbiter_who_saw_answers_cannot_return_as_blind(mixed, exposed):
    app, manager, cid, iid = mixed
    url = f"{ROOT}/items/{iid}"
    assign = f"{ROOT}/campaigns/{cid}/items/{iid}/assign-arbiter"
    with client_for(app, "arbiter") as first:
        old = ok(first.get(url))
        if exposed:
            ok(
                first.post(
                    url + "/decision",
                    json={"action": "independent", "answer": answer(old["question"])},
                )
            )
            assert len(ok(first.get(url))["answers"]) == 2
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM memberships WHERE tenant='jc' AND user_id='arbiter'")
        db.execute(
            "INSERT INTO users SELECT 'backup','backup','候补',password_hash,1 FROM users WHERE id='arbiter'"
        )
        db.execute("INSERT INTO memberships VALUES('jc','backup','arbiter')")
    assert ok(manager.post(assign))["revision"] == 1
    with client_for(app, "backup") as backup:
        assert "answers" not in ok(backup.get(url))
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM memberships WHERE tenant='jc' AND user_id='backup'")
        db.execute("INSERT INTO memberships VALUES('jc','arbiter','arbiter')")
    if exposed:
        assert manager.post(assign).status_code == 409
        with client_for(app, "arbiter") as original:
            assert not ok(original.get(ROOT + "/tasks"))["items"]
        assert work(manager)["conflicts"] == 1
        with app.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM rev_arbiter_history WHERE item=?", (iid,)
                ).fetchone()[0]
                == 1
            )
    else:
        assert ok(manager.post(assign))["revision"] == 2
        with client_for(app, "arbiter") as original:
            fresh = ok(original.get(url))
            assert "answers" not in fresh and fresh.get("review_version") != old.get(
                "review_version"
            )
            body = {
                "action": "independent",
                "answer": answer(old["question"]),
                "review_version": old["review_version"],
            }
            assert (
                original.post(
                    url + "/decision",
                    json={"action": "independent", "answer": body["answer"]},
                ).status_code
                == 409
            )
            assert original.post(url + "/decision", json=body).status_code == 409
            assert (
                ok(
                    original.post(
                        url + "/decision",
                        json={**body, "review_version": fresh["review_version"]},
                    )
                )["state"]
                == "arbitrating"
            )


def test_legacy_exposed_reassignment_waits_for_a_different_arbiter(mixed):
    app, manager, cid, iid = mixed
    path = f"{ROOT}/items/{iid}"
    with app.state.connect(write=True) as db:
        # Prior releases could reassign a sealed arbiter after another member left.
        db.execute(
            "INSERT INTO rev_arbiter_history VALUES('jc',?,1,'backup','arbiter','{}','2026-01-01')",
            (iid,),
        )
        db.execute(
            "INSERT INTO rev_arbiter_history VALUES('jc',?,2,'arbiter','backup',NULL,'2026-01-02')",
            (iid,),
        )
        db.execute(
            "INSERT INTO users SELECT 'third','third','新仲裁员',password_hash,1 FROM users WHERE id='arbiter'"
        )
        db.execute("INSERT INTO memberships VALUES('jc','third','arbiter')")
    with client_for(app, "arbiter") as former:
        assert former.get(path).status_code == 404
        assert not ok(former.get(ROOT + "/tasks"))["items"]
    campaign = ok(manager.get(ROOT + "/campaigns"))["items"][0]
    assert campaign["items"][0]["awaiting_arbiter"]
    assert (
        ok(manager.post(f"{ROOT}/campaigns/{cid}/items/{iid}/assign-arbiter"))[
            "revision"
        ]
        == 3
    )
    with client_for(app, "third") as successor:
        view = ok(successor.get(path))
        assert "answers" not in view and "independent" not in view


def test_owner_return_after_resolution_preserves_both_reasons_through_upgrade(mixed):
    from fdg.reviews import init

    app, manager, cid, iid = mixed
    url = f"{ROOT}/items/{iid}"
    # Simulate the previous schema after a first return and before arbitration.
    with app.state.connect() as db:
        if any(
            c[1] == "return_reason" for c in db.execute("PRAGMA table_info(rev_items)")
        ):
            db.execute("ALTER TABLE rev_items DROP COLUMN return_reason")
        init(db)
        init(db)
    reason = "核对原话，顺延一天且时刻不变。"
    returned = "仍缺原始预约日期，请提交依据。"
    with client_for(app, "arbiter") as arbiter, client_for(app, "owner") as owner:
        blind = ok(arbiter.get(url))
        body = {
            "action": "independent",
            "review_version": blind["review_version"],
            "answer": answer(blind["question"]),
        }
        ok(arbiter.post(url + "/decision", json=body))
        step = ok(arbiter.get(url))
        resolve = {
            **body,
            "action": "resolve",
            "reason": reason,
            "review_version": step["review_version"],
        }
        assert (
            ok(arbiter.post(url + "/decision", json=resolve))["state"] == "adjudicated"
        )
        review = ok(owner.get(url))
        assert review["decision_reason"] == reason and review["decision"] == body[
            "answer"
        ] | {"outcome": "answer"}
        action = {
            "action": "return",
            "reason": returned,
            "review_version": review["review_version"],
        }
        assert (
            ok(owner.post(url + "/decision", json=action))["state"] == "needs_evidence"
        )
        assert owner.post(url + "/decision", json=action).status_code == 404
    assert work(manager)["missing_evidence"] == 2
    visible = ok(manager.get(ROOT + "/campaigns"))
    assert reason not in str(visible) and returned not in str(visible)
    with app.state.connect() as db:
        init(db)
        decision = db.execute(
            "SELECT * FROM rev_items WHERE tenant='jc' AND id=?", (iid,)
        ).fetchone()
        assert decision["decision_reason"] == reason
        assert decision["return_reason"] == returned
        assert (
            db.execute(
                "SELECT return_reason FROM rev_items WHERE tenant='jc' AND campaign=? AND sample='MC-02'",
                (cid,),
            ).fetchone()[0]
            == "第二题补充凭证"
        )
        assert (
            db.execute("SELECT count(*) FROM gold WHERE source=?", (cid,)).fetchone()[0]
            == 0
        )
