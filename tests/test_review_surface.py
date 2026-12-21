"""A2UI review projections are derived from the authenticated individual's saved sheet."""

from copy import deepcopy
from datetime import datetime, timezone
from uuid import uuid4

import pytest

from fdg.core import dump
from tests.support import fresh_app, client_for
from tests.test_cross_flow import launch, assessment, ok


@pytest.fixture
def app():
    a = fresh_app()
    yield a
    a.state.tmpdir.cleanup()


def setup(app, kind="label"):
    fde = client_for(app)
    if kind == "label":
        campaign = launch(fde)
    else:
        plan = {
            "title": "独立评审",
            "samples": ["MC-01"],
            "kind": "rating",
            "experts": ["expert3", "expert4"],
        }
        preview = ok(fde.post("/api/reviews/preview", json=plan))
        created = ok(
            fde.post(
                "/api/reviews/campaigns",
                json={**plan, "digest": preview["digest"], "operation": str(uuid4())},
            )
        )
        campaign = next(
            c
            for c in ok(fde.get("/api/reviews/campaigns"))["items"]
            if c["id"] == created["id"]
        )
    packet = campaign["packets"][0]
    expert = client_for(app, packet["expert"])
    path = "/api/reviews/invite/" + packet["token"]
    assert expert.get(path + "/surface").status_code == 409
    claimed = ok(expert.post(path + "/claim"))
    q = claimed["questions"][0]
    answer = assessment(q, "周六")
    if kind == "rating":
        answer.pop("expected")
        answer.update(preference="left", scores=[5, 5, 4, 2, 2, 2])
    answer["reason"] = "仅依据用户原文，请勿调取其他答案"
    draft = ok(
        expert.put(
            path + "/draft",
            json={"answers": {q["id"]: answer}, "revision": claimed["revision"]},
        )
    )
    message = ok(expert.get(path + "/surface"))["message"]
    surface = message["createSurface"]
    assert surface["sendDataModel"] is False
    ev = deepcopy(surface["components"][-2]["action"]["event"])
    ev["context"].update(surface["dataModel"]["values"])
    assert ev["context"]["revision"] == draft["revision"]
    body = {
        "version": "1.0",
        "action": {
            **ev,
            "sourceComponentId": "seal",
            "surfaceId": surface["surfaceId"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
        },
    }
    return expert, path, body, message, packet


def test_review_projection_actor_and_replay_after_tenant_switch(app):
    expert, path, body, message, packet = setup(app)
    encoded = dump(message)
    for secret in [
        packet["token"],
        "expert1",
        "expert2",
        "MC-01",
        "周日",
        "我要的是",
        "request_id",
        "gold",
        "trace",
        "flipped",
    ]:
        assert secret not in encoded
    other = client_for(app, "expert2" if packet["expert"] == "expert1" else "expert1")
    assert other.get(path + "/surface").status_code == 404
    assert other.post(path + "/surface/actions", json=body).status_code == 404
    bad = deepcopy(body)
    bad["action"]["context"]["gold"] = "伪造"
    assert expert.post(path + "/surface/actions", json=bad).status_code == 422
    assert ok(expert.get(path))["status"] == "started"
    body["action"]["context"]["field0"] = "周日"
    response = ok(expert.post(path + "/surface/actions", json=body))
    r = response["receipt"]
    assert (
        r["status"] == "submitted"
        and r["revision"] == body["action"]["context"]["revision"] + 1
    )
    assert ok(expert.post(path + "/surface/actions", json=body)) == response
    old = deepcopy(body)
    old["action"]["context"]["field0"] = "周一"
    assert expert.post(path + "/surface/actions", json=old).status_code == 409
    for t in ["hl", "jc"]:
        state = ok(expert.post("/api/switch", json={"tenant": t}))
        expert.headers.update({"X-CSRF-Token": state["csrf"], "X-Tenant": t})
        if t == "hl":
            assert expert.get(path + "/surface").status_code == 404
            assert expert.post(path + "/surface/actions", json=body).status_code == 404
        else:
            assert ok(expert.get(path + "/surface")) == {"receipt": r}
    with app.state.connect() as db:
        answer = db.execute(
            "SELECT answer FROM rev_slots s JOIN rev_packets p ON p.id=s.packet AND p.tenant=s.tenant WHERE p.token=?",
            (packet["token"],),
        ).fetchone()[0]
        assert "周日" in answer
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.surface.submit'"
            ).fetchone()[0]
            == 1
        )


def test_rating_and_label_have_distinct_minimal_projections(app):
    _, _, _, label, _ = setup(app)
    expert, path, body, rating, packet = setup(app, "rating")
    assert "匿名评审" not in dump(label)
    assert "匿名评审" in dump(rating)
    assert rating["createSurface"]["dataModel"]["values"] == {}
    assert not any(
        k in dump(rating)
        for k in ["gold", "trace", "flipped", "expert", "周日", packet["token"]]
    )
    assert (
        ok(expert.post(path + "/surface/actions", json=body))["receipt"]["status"]
        == "submitted"
    )
    fde = client_for(app)
    prop = ok(
        fde.post(
            "/api/agent/invoke",
            json={
                "tool": "surface.propose",
                "operation_id": "cross_views",
                "arguments": {"sample_id": "MC-01", "fields": ["/sample/title"]},
            },
        )
    )
    sid = "/api/surfaces/" + prop["id"]
    model = ok(fde.get(sid))["message"]["createSurface"]["dataModel"]
    assert set(model["sample"]) == {"title"}
    assert "匿名评审" not in dump(model) and "周日" not in dump(model)
    assert expert.get(sid).status_code == 403
