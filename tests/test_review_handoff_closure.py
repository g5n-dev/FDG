"""One tenant's partition change cannot validate the wrong dispatch receipt."""

from copy import deepcopy
from datetime import UTC, datetime

import pytest

from tests.support import client_for, fresh_app
from tests.test_review_partition import board, hold_out_family
from tests.test_reviews import ROOT, invitation, ok, plan, sheet


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            db.execute("""INSERT INTO samples
              SELECT 'hl',id,title,turns,score,uncertainty,tags,chat,outputs,trace,meta,revision,created_at
              FROM samples WHERE tenant='jc' AND id='MC-02'""")
        yield app
    finally:
        app.state.tmpdir.cleanup()


def dispatch(app, tenant):
    fde = client_for(app, tenant=tenant)
    form = plan(samples=["MC-01", "MC-02"])
    checked = ok(fde.post(ROOT + "/preview", json=form))
    body = dict(form, operation="review-handoff-09", digest=checked["digest"])
    created = ok(fde.post(ROOT + "/campaigns", json=body))
    (campaign,) = ok(fde.get(ROOT + "/campaigns"))["items"]
    assert created == {"id": campaign["id"]}
    packet = next(p for p in campaign["packets"] if p["count"] == 1)
    expert = client_for(app, packet["expert"], tenant)
    url = invitation(packet)
    claim = ok(expert.post(url + "/claim"))
    draft = sheet(claim)
    saved = ok(expert.put(url + "/draft", json=draft))
    view = ok(expert.get(url + "/surface"))["message"]["createSurface"]
    action = deepcopy(view["components"][-2]["action"]["event"])
    action["context"].update(view["dataModel"]["values"])
    assert action["context"]["revision"] == saved["revision"]
    action.update(
        surfaceId=view["surfaceId"],
        sourceComponentId="seal",
        timestamp=datetime.now(UTC).isoformat(),
    )
    return fde, body, campaign, expert, url, {"version": "1.0", "action": action}


def test_partitioned_campaign_cannot_be_acknowledged_as_a_live_dispatch(scene):
    fde, body, campaign, *_ = dispatch(scene, "jc")
    route = ROOT + "/campaigns"
    assert ok(fde.post(route, json=body)) == {"id": campaign["id"]}
    hold_out_family(scene, "MC-02")
    assert not ok(fde.get(route))["items"]
    replay = fde.post(route, json=body)
    assert replay.status_code == 409 and campaign["id"] not in replay.text
    with scene.state.connect() as db:
        assert db.execute("SELECT count(*) FROM rev_campaigns").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.dispatch'"
            ).fetchone()[0]
            == 1
        )


def test_same_sample_and_operation_keep_invitation_card_and_counts_in_tenant(scene):
    jc, body, original, expert, path, action = dispatch(scene, "jc")
    hl, other_body, other, peer, other_path, valid = dispatch(scene, "hl")
    assert body["operation"] == other_body["operation"]
    assert original["id"] != other["id"] and path != other_path
    assert board(jc) == {"campaigns": 1, "pending": 3, "submitted": 0, "conflicts": 0}
    assert expert.post(other_path + "/surface/actions", json=valid).status_code == 404
    assert peer.post(other_path + "/surface/actions", json=action).status_code == 409
    hold_out_family(scene, "MC-02")
    assert board(jc) == {"campaigns": 0, "pending": 0, "submitted": 0, "conflicts": 0}
    assert not ok(expert.get(ROOT + "/tasks"))["items"]
    for suffix in ("", "/status", "/surface"):
        assert expert.get(path + suffix).status_code == 409
    assert expert.post(path + "/surface/actions", json=action).status_code == 409
    assert (
        expert.post(path + "/surface/reject", json={"code": "catalog"}).status_code
        == 409
    )
    assert (
        expert.post(ROOT + "/locate", json={"token": path.split("/")[-1]}).status_code
        == 404
    )
    assert ok(hl.post(ROOT + "/campaigns", json=other_body)) == {"id": other["id"]}
    receipt = ok(peer.post(other_path + "/surface/actions", json=valid))
    assert receipt["receipt"]["receipt"]
    assert ok(peer.post(other_path + "/surface/actions", json=valid)) == receipt
    assert ok(peer.get(other_path + "/surface"))["receipt"] == receipt["receipt"]
    assert ok(hl.get(ROOT + "/campaigns"))["items"][0]["received"] == 1
    with scene.state.connect() as db:
        assert dict(
            db.execute(
                "SELECT tenant,count(*) FROM rev_packets WHERE receipt IS NOT NULL GROUP BY tenant"
            )
        ) == {"hl": 1}
