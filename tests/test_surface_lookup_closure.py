"""A saved card number must identify only one visible proposal after login."""

from fdg.main import create_app
from tests.support import client_for
from tests.test_optimization import ok
from tests.test_surface_confirmation_closure import counts, read, send
from tests.test_surface_history_closure import ids, seed_history
from tests.test_surface_scope_closure import propose


def test_exact_card_number_after_restart_is_scoped_and_read_only(tmp_path):
    path = tmp_path / "lookup.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as author:
        url = propose(author, "MC-01")
        card = url.rsplit("/", 1)[1]
        _, action = read(author, url)
        case = ok(send(author, url, action))["case_id"]
        with app.state.connect(write=True) as db:
            others = seed_history(db, 41)
            db.execute("UPDATE surfaces SET created_at='2026-01-01T00:00:00+00:00'")
            db.execute("UPDATE samples SET revision=2 WHERE tenant='jc' AND id='MC-01'")
    app = create_app(path, testing=True)
    api = "/api/delegates"
    query = {"surface_id": card}
    with client_for(app) as peer:
        assert card not in ids(ok(peer.get(api)))
        found = ok(peer.get(api, params=query))
        assert ids(found) == [card]
        assert found["surface_page"] == {"before": None, "after": None}
        assert found["surfaces"][0]["source_revision"] == 1
        assert "spec" not in found["surfaces"][0]
        assert ids(ok(peer.get(api, params={"surface_id": card[:-1]}))) == []
        for name in ("surface_before", "surface_after"):
            assert peer.get(api, params={**query, name: others[0]}).status_code == 422
        assert peer.get(api, params={"surface_id": ""}).status_code == 422
        old = peer.get(url)
        assert old.status_code == 409 and old.json()["detail"]["case_id"] == case
        assert send(peer, url, action).status_code == 409
        with client_for(app, tenant="hl") as other:
            assert ids(ok(other.get(api, params=query))) == []
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            )
        assert ids(ok(peer.get(api, params=query))) == []
    with client_for(app, "expert1") as expert:
        assert expert.get(api, params=query).status_code == 403
    assert counts(app) == (1, 1, 1, 1)
