"""A result supplement must follow the original sample and its complete snapshot."""

import pytest

from fdg.result_access import set_access
from tests.support import client_for, fresh_app
from tests.test_capabilities import (
    PENDING,
    ROOT,
    TIME,
    commit,
    preview,
    request_body,
    sample,
)
from tests.test_result_evidence_closure import BODY, confirm, graph, ok


@pytest.fixture(params=["jc", "hl"])
def scene(request):
    app = fresh_app()
    tenant = request.param
    try:
        with app.state.connect(write=True) as db:
            set_access(db, tenant, True)
        with (
            client_for(app, "admin", tenant) as admin,
            client_for(app, "fde", tenant) as c,
        ):
            target = ok(admin.post("/api/targets", json=BODY))["id"]

            def row(rid, events):
                return sample(rid, user="预约", environment="test", events=events)

            original = request_body(row("A", []), row("B", [PENDING]), target=target)
            one = commit(c, original)
            two = commit(
                c,
                request_body(
                    row("A", [dict(PENDING, status="CONFIRMED")]), target=target
                ),
            )
            fill = request_body(
                dict(
                    sample_id=one["first_sample"],
                    sample_revision=1,
                    request_id="A",
                    replied_at=TIME,
                    environment="test",
                    events=[PENDING],
                ),
                target=target,
            )
            yield app, tenant, c, original, one, two, fill
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize(
    "fault", ["cross_batch", "missing", "revision", "missing_check"]
)
def test_result_batch_replay_checks_every_original_association(scene, fault):
    app, t, c, original, one, two, fill = scene
    token = preview(c, original)["preview_digest"]
    with app.state.connect(write=True) as db:
        bid = one["id"]
        sid = db.execute(
            "SELECT sample FROM cap_links WHERE tenant=? AND batch=? AND request_id='B'",
            (t, bid),
        ).fetchone()[0]
        if fault == "cross_batch":
            db.execute(
                "UPDATE cap_links SET sample=? WHERE tenant=? AND batch=? AND request_id='A'",
                (two["first_sample"], t, bid),
            )
        elif fault == "missing":
            db.execute(
                "DELETE FROM cap_links WHERE tenant=? AND batch=? AND request_id='B'",
                (t, bid),
            )
        elif fault == "revision":
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant=? AND id=?",
                (t, sid),
            )
        else:
            db.execute(
                "DELETE FROM cap_result_checks WHERE tenant=? AND sample=?", (t, sid)
            )
    response = confirm(c, original, token)
    assert response.status_code == 409, response.text
    batches = {r["id"] for r in ok(c.get(ROOT + "/catalog"))["imports"]}
    assert bid not in batches and two["id"] in batches
    assert graph(c, two["first_sample"])["status_at_reply"] == "CONFIRMED"


def test_supplement_lost_link_is_not_recorded_as_a_success(scene):
    app, t, c, original, one, two, fill = scene
    token = preview(c, fill)["preview_digest"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_links SET sample=? WHERE tenant=? AND batch=? AND request_id='A'",
            (two["first_sample"], t, one["id"]),
        )
    assert confirm(c, fill, token).status_code == 409
    assert "result_check" not in graph(c, one["first_sample"])
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant=? AND action='result.supplement'",
                (t,),
            ).fetchone()[0]
            == 0
        )
        db.execute(
            "UPDATE cap_links SET sample=? WHERE tenant=? AND batch=? AND request_id='A'",
            (one["first_sample"], t, one["id"]),
        )
    result = ok(confirm(c, fill, token))
    assert result["first_sample"] == one["first_sample"] and not result["duplicate"]
    assert ok(confirm(c, fill, token))["duplicate"]
    assert graph(c, one["first_sample"])["false_claim"] is True
    assert graph(c, two["first_sample"])["false_claim"] is False
    assert commit(c, original)["first_sample"] == one["first_sample"]


def test_visible_supplement_never_returns_hidden_sibling_statistics(scene):
    app, t, c, _, one, two, fill = scene
    token = preview(c, fill)["preview_digest"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.holdout',1)
        WHERE tenant=? AND meta ->> '$.snapshot_id'=? AND meta ->> '$.request_id'='B'""",
                (t, one["id"]),
            ).rowcount
            == 1
        )
    assert one["id"] not in str(ok(c.get(ROOT + "/catalog"))["imports"])
    for duplicate in [False, True]:
        receipt = ok(confirm(c, fill, token))
        assert receipt["duplicate"] is duplicate and receipt["id"] == one["id"]
        assert "stats" not in receipt
    assert graph(c, one["first_sample"])["false_claim"] is True
    assert graph(c, two["first_sample"])["false_claim"] is False


def test_unusable_result_batches_do_not_displace_readable_import_history(scene):
    app, t, c, _, _, two, _ = scene
    with app.state.connect(write=True) as db:
        db.executemany(
            """INSERT INTO cap_imports
            SELECT tenant,?,name,target,?,mapping,stats,created_at FROM cap_imports
            WHERE tenant=? AND id=?""",
            [(f"missing-{i}", f"digest-{i}", t, two["id"]) for i in range(50)],
        )
    assert two["id"] in {b["id"] for b in ok(c.get(ROOT + "/catalog"))["imports"]}


def test_result_check_cannot_follow_a_rebound_batch_target(scene):
    app, t, c, _, one, two, _ = scene
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_imports SET target='service' WHERE tenant=? AND id=?",
            (t, one["id"]),
        )
    ids = {b["id"] for b in ok(c.get(ROOT + "/catalog"))["imports"]}
    assert one["id"] not in ids and two["id"] in ids
    assert "result_check" not in graph(c, one["first_sample"])
