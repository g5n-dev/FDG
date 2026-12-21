"""Evidence follow-up must reconcile with a distinct, independently reviewed snapshot."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from fdg.core import dump, load
from fdg.reviews import summary
from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager, work
from tests.test_reviews import ROOT, ok, publish, submit_all


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with client_for(app) as manager, client_for(app, "owner") as owner:
            yield app, manager, owner
    finally:
        app.state.tmpdir.cleanup()


def change(db, *, change_prompt=False):
    db.execute("""UPDATE samples SET revision=revision+1,
        chat=json_set(chat,'$[0].text','合成补证，原时段保持不变。')
        WHERE tenant='jc' AND id='MC-01'""")
    if change_prompt:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.question','另一道题')
            WHERE tenant='jc' AND id='MC-01'""")


def item(campaign):
    return campaign["items"][0]["id"]


def detail(manager, campaign):
    rows = ok(manager.get(ROOT + "/campaigns"))["items"]
    return next(c["items"][0] for c in rows if c["id"] == campaign["id"])


def decision(campaign):
    return ROOT + "/items/" + item(campaign) + "/decision"


def reconcile(campaign):
    return (
        ROOT
        + "/campaigns/"
        + campaign["id"]
        + "/items/"
        + item(campaign)
        + "/reconcile"
    )


def returned(desk, kind="label"):
    app, manager, owner = desk
    original = publish(manager, kind=kind)
    submit_all(app, original)
    ok(
        owner.post(
            decision(original), json={"action": "return", "reason": "补全前文依据"}
        )
    )
    assert work(manager)["missing_evidence"] == 1
    return original


@pytest.mark.parametrize("disagree", [True, False])
def test_sealed_question_change_leaves_only_an_actionable_evidence_gap(desk, disagree):
    app, manager, owner = desk
    original = publish(manager)
    submit_all(app, original, disagreement=disagree)
    with client_for(app, "arbiter" if disagree else "owner") as reviewer:
        assert ok(reviewer.get(ROOT + "/tasks"))["items"][0]["id"] == item(original)
        with app.state.connect(write=True) as db:
            change(db)
        assert reviewer.get(ROOT + "/items/" + item(original)).status_code == 409
        assert ok(reviewer.get(ROOT + "/tasks"))["items"] == []
    assert detail(manager, original)["question_changed"] is True
    assert not detail(manager, original)["awaiting_arbiter"]
    current = work(manager)
    assert (
        current["conflicts"],
        current["missing_evidence"],
        current["submitted"],
        current["focus"],
    ) == (0, 1, 2, original["id"])
    with app.state.connect() as db:
        assert summary(db, "jc") == dict(
            campaigns=1, submitted=2, pending=0, conflicts=0
        )


@pytest.mark.parametrize("kind", ["label", "rating"])
def test_only_current_accepted_evidence_reconciles_without_rewriting_sealed_history(
    desk, kind
):
    app, manager, owner = desk
    original = returned(desk, kind)
    with app.state.connect(write=True) as db:
        change(db)
    new = publish(manager, kind=kind, experts=["expert3", "expert4"])
    path, body = reconcile(original), {"successor": item(new)}
    assert manager.post(path, json=body).status_code == 409
    submit_all(app, new)
    assert manager.post(path, json=body).status_code == 409
    assert "evidence" not in detail(manager, original)
    assert work(manager)["missing_evidence"] == 1
    ok(
        owner.post(
            decision(new), json={"action": "freeze" if kind == "label" else "accept"}
        )
    )
    proof = detail(manager, original)["evidence"]
    assert proof == dict(
        campaign=new["id"], item=item(new), revision=2, confirmed=False
    )
    assert work(manager)["missing_evidence"] == 1
    with (
        client_for(app, "second-fde") as other,
        client_for(app, tenant="hl") as foreign,
    ):
        for session in other, foreign:
            assert session.post(path, json=body).status_code == 404
    assert owner.post(path, json=body).status_code == 403
    with client_for(app) as retry, ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(lambda c: ok(c.post(path, json=body)), [manager, retry])
        )
    assert results == [{**proof, "confirmed": True}] * 2
    assert detail(manager, original)["state"] == "needs_evidence"
    assert detail(manager, original)["evidence"] == results[0]
    assert work(manager)["focus"] is None
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reconcile'"
            ).fetchone()[0]
            == 1
        )
        assert summary(db, "jc") == dict(
            campaigns=2, submitted=4, pending=0, conflicts=0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (original["id"],)
            ).fetchone()[0]
            == 0
        )
        db.execute(
            "UPDATE samples SET chat=json_set(chat,'$[0].text','材料再次变动') WHERE tenant='jc' AND id='MC-01'"
        )
    assert manager.post(path, json=body).status_code == 409
    assert work(manager)["focus"] == original["id"]
    assert "evidence" not in detail(manager, original)


@pytest.mark.parametrize(
    "variation",
    [
        "other_creator",
        "other_prompt",
        "no_new_evidence",
        "other_kind",
        "hidden_only",
        "remove_only",
        "spaces_only",
        "different_request",
    ],
)
def test_unrelated_or_identical_recheck_cannot_erase_a_returned_task(desk, variation):
    app, manager, owner = desk
    original = returned(desk)
    with app.state.connect(write=True) as db:
        if variation in {
            "hidden_only",
            "remove_only",
            "spaces_only",
            "different_request",
        }:
            chat = load(
                db.execute(
                    "SELECT chat FROM samples WHERE tenant='jc' AND id='MC-01'"
                ).fetchone()[0]
            )
            if variation == "hidden_only":
                chat.insert(0, dict(turn=1, role="system", text="非盲评材料"))
            elif variation == "remove_only":
                chat.pop(0)
            elif variation == "different_request":
                chat[2]["text"] = "这次预约取消。"
            else:
                chat[0]["text"] += "   "
            db.execute(
                "UPDATE samples SET chat=?,revision=revision+1 WHERE tenant='jc' AND id='MC-01'",
                (dump(chat),),
            )
        elif variation == "no_new_evidence":
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            )
        else:
            change(db, change_prompt=variation == "other_prompt")
    rating = variation == "other_kind"
    with client_for(app, "second-fde") as other:
        new = publish(
            other if variation == "other_creator" else manager,
            kind="rating" if rating else "label",
            experts=["expert3", "expert4"],
        )
    submit_all(app, new)
    ok(owner.post(decision(new), json={"action": "accept" if rating else "freeze"}))
    assert "evidence" not in detail(manager, original)
    assert (
        manager.post(reconcile(original), json={"successor": item(new)}).status_code
        == 409
    )
    assert work(manager)["focus"] == original["id"]


def test_returned_item_offers_a_verifiable_successor_after_independent_review(desk):
    app, manager, owner = desk
    old = returned(desk)
    with app.state.connect(write=True) as db:
        change(db)
    revised = publish(manager, experts=["expert3", "expert4"])
    submit_all(app, revised)
    ok(owner.post(decision(revised), json={"action": "freeze"}))
    assert work(manager)["missing_evidence"] == 1
    assert detail(manager, old).get("evidence", {}).get("item") == item(revised)
    assert "补全前文依据" not in str(detail(manager, old))


def test_evidence_preview_is_bound_to_the_original_question_and_current_visible_material(
    desk,
):
    from tests.test_reviews import plan

    app, manager, owner = desk
    original = returned(desk)
    body = plan(evidence_for=item(original), experts=["expert3", "expert4"])
    assert manager.post(ROOT + "/preview", json=body).status_code == 409
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    assert manager.post(ROOT + "/preview", json=body).status_code == 409
    with app.state.connect(write=True) as db:
        change(db)
    with client_for(app, "second-fde") as other:
        assert other.post(ROOT + "/preview", json=body).status_code == 404
    for attr in (
        {"kind": "rating"},
        {"samples": ["MC-02"]},
        {"samples": ["MC-01", "MC-02"]},
    ):
        assert manager.post(ROOT + "/preview", json={**body, **attr}).status_code == 409
    preview = ok(manager.post(ROOT + "/preview", json=body))
    verified = {
        **body,
        "digest": preview["digest"],
        "operation": "evidence-accepted-once",
    }
    assert (
        manager.post(
            ROOT + "/campaigns", json={**verified, "evidence_for": None}
        ).status_code
        == 409
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET chat=json_set(chat,'$[0].text','证据再修订') WHERE tenant='jc' AND id='MC-01'"
        )
    assert manager.post(ROOT + "/campaigns", json=verified).status_code == 409
    assert work(manager)["campaigns"] == 1
    new = publish(manager, **body)
    assert new["items"][0]["revision"] == 3
    assert work(manager)["pending"] == 2 and work(manager)["missing_evidence"] == 1
