"""A shared AI proposal has one case, but each submission needs its own verdict."""

from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy

import pytest

from fdg.core import digest, dump
from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_dashboard_review_closure import add_manager
from tests.test_optimization import ok
from tests.test_surface_confirmation_closure import counts, read, send
from tests.test_surface_scope_closure import propose


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            add_manager(db)
        with client_for(app) as a, client_for(app, "second-fde") as b:
            yield app, a, b, propose(a, "MC-01")
    finally:
        app.state.tmpdir.cleanup()


def check(client, path, request, sample="MC-01"):
    ctx = request["action"]["context"]
    return client.post(
        path + "/receipt",
        json={
            "sample_id": sample,
            "operation_id": ctx["operationId"],
            "reason": ctx["reason"],
        },
    )


def test_shared_surface_receipt_is_specific_to_person_content_and_operation(scene):
    app, a, b, path = scene
    _, first = read(a, path)
    _, other = read(b, path)
    assert ok(check(a, path, first))["status"] == "missing"
    assert counts(app) == (0, 0, 0, 0)
    accepted = ok(send(a, path, first))
    assert send(b, path, other).status_code == 409
    assert send(b, path, first).status_code == 409
    mine = ok(check(a, path, first))
    assert mine["case_id"] == accepted["case_id"] and mine["status"] == "recorded"
    assert mine["sample_id"] == "MC-01" and mine["surface_id"] == path.split("/")[-1]
    theirs = ok(check(b, path, other))
    assert theirs["status"] == "by_other" and theirs["case_id"] == mine["case_id"]
    assert ok(b.get(path))["receipt_origin"] == "other"
    assert "合成复核依据" not in str(theirs) and "operationId" not in str(theirs)
    diff = deepcopy(first)
    diff["action"]["context"]["reason"] += "补充材料"
    assert ok(check(a, path, diff))["status"] == "different"
    assert send(a, path, diff).status_code == 409
    assert check(a, path, first, "MC-02").status_code == 409
    assert counts(app) == (1, 1, 1, 1)


@pytest.mark.parametrize("same_person", [False, True])
def test_racing_confirmations_reconcile_after_restart_without_rewriting(
    scene, same_person
):
    app, a, b, path = scene
    if same_person:
        b = a
    _, first = read(a, path)
    _, second = read(b, path)
    second["action"]["context"]["reason"] = "另一个不同的合成依据"
    users = ["fde", "fde" if same_person else "second-fde"]

    def submit(pair):
        name, body = pair
        with client_for(app, name) as client:
            return send(client, path, body)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(submit, zip(users, [first, second])))
    assert sorted(r.status_code for r in results) == [200, 409]
    winner = next(i for i, r in enumerate(results) if r.status_code == 200)
    with app.state.connect() as db:
        filename = db.execute("PRAGMA database_list").fetchone()["file"]
    restored = create_app(filename, testing=True)
    for i, body in enumerate([first, second]):
        with client_for(restored, users[i]) as client:
            receipt = ok(check(client, path, body))
            assert receipt["case_id"] == results[winner].json()["case_id"]
            assert receipt["status"] == (
                "recorded"
                if i == winner
                else "different"
                if same_person
                else "by_other"
            )
    assert counts(app) == (1, 1, 1, 1)


def test_older_surface_receipt_uses_original_case_history_not_new_access_or_order(
    scene,
):
    app, a, _, path = scene
    _, req = read(a, path)
    ctx = req["action"]["context"]
    req["action"]["context"] = {
        "reason": ctx["reason"],
        "operationId": ctx["operationId"],
    }
    created = ok(send(a, path, req))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    _, current = read(a, path)
    assert ok(check(a, path, req))["status"] == "recorded"
    assert ok(check(a, path, current))["status"] == "different"
    with client_for(app, tenant="hl") as other, client_for(app, "expert1") as expert:
        assert check(other, path, req).status_code == 404
        assert check(expert, path, req).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'"
        )
    assert a.get(path).status_code == 409
    old = ok(check(a, path, req))
    assert (
        old["status"] == "recorded"
        and old["source_revision"] == 1
        and old["case_id"] == created["case_id"]
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    assert check(a, path, req).status_code == 404


@pytest.mark.parametrize("damage", ["case", "note", "actor", "audit", "receipt"])
def test_disconnected_surface_receipt_never_claims_a_successful_handoff(scene, damage):
    app, a, _, path = scene
    _, req = read(a, path)
    ok(send(a, path, req))
    with app.state.connect(write=True) as db:
        db.execute(
            {
                "case": "UPDATE cases SET sample_id='MC-02' WHERE tenant='jc'",
                "note": "UPDATE case_updates SET note='错误依据' WHERE tenant='jc'",
                "actor": "UPDATE case_updates SET actor='second-fde' WHERE tenant='jc'",
                "audit": "DELETE FROM events WHERE action='agent.confirm' AND tenant='jc'",
                "receipt": "UPDATE agent_ops SET result=json_set(result,'$.message.updateDataModel.value.id','wrong') WHERE caller='surface'",
            }[damage]
        )
    assert a.get(path).status_code == 409
    assert check(a, path, req).status_code == 409
    assert send(a, path, req).status_code == 409
    assert counts(app)[:3] == (1, 1, 1)


def test_receipt_accepts_the_normalized_case_reason_and_legacy_spacing(scene):
    app, a, _, path = scene
    _, req = read(a, path)
    ctx = req["action"]["context"]
    original = ctx["reason"]
    ctx["reason"] = "  " + original + "\n"
    accepted = ok(send(a, path, req))
    assert ok(check(a, path, req))["status"] == "recorded"
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT reason FROM cases WHERE id=?", (accepted["case_id"],)
            ).fetchone()[0]
            == original
        )
    clean = deepcopy(req)
    clean["action"]["context"]["reason"] = original
    assert ok(check(a, path, clean))["status"] == "recorded"
    assert ok(send(a, path, clean)) == accepted
    # Pre-upgrade clients stored the exact untrimmed context in their write fingerprint.
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE agent_ops SET payload=? WHERE tenant='jc' AND caller='surface' AND op=?",
                (digest(dump(ctx)), path.split("/")[-1]),
            ).rowcount
            == 1
        )
    assert ok(check(a, path, req))["status"] == "recorded"
    assert ok(send(a, path, req)) == accepted
    assert counts(app) == (1, 1, 1, 1)


def test_matching_operation_cannot_confirm_two_rewritten_reason_copies(scene):
    app, a, _, path = scene
    _, req = read(a, path)
    cid = ok(send(a, path, req))["case_id"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE cases SET reason='迁移后的其他依据' WHERE id=?", (cid,)
            ).rowcount
            == 1
        )
        assert (
            db.execute(
                "UPDATE case_updates SET note='迁移后的其他依据' WHERE case_id=? AND version=1",
                (cid,),
            ).rowcount
            == 1
        )
    assert check(a, path, req).status_code == 409
    assert send(a, path, req).status_code == 409
    assert counts(app) == (1, 1, 1, 1)


@pytest.mark.parametrize("saved", [False, True])
def test_stale_card_read_returns_only_visible_verified_history(scene, saved):
    app, owner, peer, path = scene
    _, body = read(owner, path)
    case = ok(send(owner, path, body))["case_id"] if saved else None
    ident = path.split("/")[-1]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=2 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    for actor in (owner, peer):
        res = actor.get(path)
        assert res.status_code == 409
        assert res.json()["detail"] == dict(
            message="来源已更新，请重新生成界面。",
            kind="surface_revision_changed",
            surface_id=ident,
            sample_id="MC-01",
            source_revision=1,
            current_revision=2,
            case_id=case,
        )
        assert send(actor, path, body).status_code == 409
    with client_for(app, tenant="hl") as other, client_for(app, "expert1") as expert:
        for actor, status in [(other, 404), (expert, 403)]:
            res = actor.get(path)
            assert res.status_code == status and ident not in res.text
    if saved:
        with app.state.connect(write=True) as db:
            db.execute(
                "DELETE FROM events WHERE action='agent.confirm' AND resource=?",
                (ident,),
            )
        damaged = owner.get(path)
        assert (
            damaged.status_code == 409
            and case not in damaged.text
            and "surface_revision_changed" not in damaged.text
        )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    hidden = owner.get(path)
    assert hidden.status_code == 404 and ident not in hidden.text
