"""Moving history must retain every visible proposal and its original receipt."""

from fdg.assistant_api import Proposal, create_surface
from fdg.main import create_app
from tests.support import client_for
from tests.test_dashboard_review_closure import add_manager
from tests.test_optimization import ok
from tests.test_surface_confirmation_closure import counts, read, send
from tests.test_surface_scope_closure import propose


def seed_history(db, count, sample="MC-01"):
    # Exercise production proposal generation and audit, without a live provider.
    actor = {"tenant": "jc", "id": "fde", "role": "fde"}
    return [
        create_surface(db, actor, Proposal(sample_id=sample))["id"]
        for _ in range(count)
    ]


def ids(data):
    return [s["id"] for s in data["surfaces"]]


def test_surface_history_ties_restart_and_concurrent_insert_preserve_original_case(
    tmp_path,
):
    path = tmp_path / "cards.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as creator:
        original = propose(creator, "MC-01")
        _, action = read(creator, original)
        case = ok(send(creator, original, action))["case_id"]
        with app.state.connect(write=True) as db:
            add_manager(db)
            seed = seed_history(db, 80)[::-1] + [original.split("/")[-1]]
            db.execute("UPDATE surfaces SET created_at='2026-01-01T00:00:00+00:00'")
        first = ok(creator.get("/api/delegates"))
        assert ids(first) == seed[:40]
        assert first["surface_page"] == {"before": seed[39], "after": None}
        with app.state.connect(write=True) as db:
            latest = seed_history(db, 1)[0]
            db.execute(
                "UPDATE surfaces SET created_at='2026-01-01T00:00:00+00:00' WHERE id=?",
                (latest,),
            )
    resumed = create_app(path, testing=True)
    with client_for(resumed, "second-fde") as peer:

        def page(**query):
            return ok(peer.get("/api/delegates", params=query))

        second = page(surface_before=seed[39])
        last = page(surface_before=second["surface_page"]["before"])
        assert ids(first) + ids(second) + ids(last) == seed
        assert last["surface_page"] == {"before": None, "after": seed[80]}
        assert ids(page(surface_after=seed[80])) == seed[40:80]
        assert ids(page(surface_after=seed[40])) == seed[:40]
        assert ids(page()) == [latest, *seed[:39]]
        assert ok(peer.get(original))["receipt"]["case_id"] == case
        assert ids(page(surface_before=seed[80])) == []
    assert counts(app) == (1, 1, 1, 1)


def test_surface_history_never_uses_hidden_or_cross_workspace_position(tmp_path):
    app = create_app(tmp_path / "held.sqlite3", testing=True)
    api = "/api/delegates"
    with client_for(app) as primary:
        with app.state.connect(write=True) as db:
            seed = seed_history(db, 41)[::-1]
            hidden = seed_history(db, 3, "MC-02")
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-02' AND tenant='jc'"
            )
        first = ok(primary.get(api))
        assert ids(first) == seed[:40]
        assert ids(ok(primary.get(api, params={"surface_before": seed[39]}))) == [
            seed[40]
        ]
        assert (
            primary.get(
                api, params={"surface_before": seed[0], "surface_after": seed[1]}
            ).status_code
            == 422
        )
        assert primary.get(api, params={"surface_after": ""}).status_code == 422
        for side in ("surface_before", "surface_after"):
            assert primary.get(api, params={side: hidden[0]}).status_code == 404
            with client_for(app, tenant="hl") as other:
                assert other.get(api, params={side: seed[0]}).status_code == 404
    with client_for(app, "expert1") as expert:
        assert expert.get(api, params={"surface_after": seed[0]}).status_code == 403
    assert counts(app) == (0, 0, 0, 0)
