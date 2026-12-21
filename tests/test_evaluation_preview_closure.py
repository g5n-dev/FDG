"""A formal evaluation must honour the exact preview the operator checked."""

from fdg.core import dump
from tests.test_case_verification_closure import close, desk, open_case, read
from tests.test_measurement import BASE, RUN, ok

__all__ = ["desk"]


def fixture_rule(db, revision=1, field="日期"):
    db.execute(
        "INSERT INTO series VALUES('jc',?,'rubric','owner',?,?,?)",
        (
            "rubric:" + field,
            revision,
            dump({"field": field, "method": "exact"}),
            "2026-12-19T21:00:00+00:00",
        ),
    )


def test_new_rule_after_preview_cannot_silently_supply_case_verification(desk):
    app, c, _ = desk
    cid = open_case(c)
    body = dict(BASE, issue={"id": cid, "version": 3})
    draft = ok(c.post(RUN + "/preview", json=body))
    assert draft["report"]["passed"] == 3
    with app.state.connect(write=True) as db:
        fixture_rule(db)
    request = dict(
        body, operation_id="preview-op-27", preview_digest=draft["preview_digest"]
    )
    assert c.post(RUN, json=request).status_code == 409
    assert not read(c, cid).get("verification")
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM agent_ops WHERE op='preview-op-27'"
            ).fetchone()[0]
            == 0
        )
    current = ok(c.post(RUN + "/preview", json=body))
    assert current["report"]["passed"] == draft["report"]["passed"]
    assert current["preview_digest"] != draft["preview_digest"]
    request["preview_digest"] = current["preview_digest"]
    result = ok(c.post(RUN, json=request))
    assert result["report"] == current["report"]
    assert read(c, cid)["verification"]["id"] == result["id"]
    with app.state.connect(write=True) as db:
        fixture_rule(db, 2)
    assert ok(c.post(RUN, json=request)) == result
    assert (
        c.post(RUN, json=dict(request, operation_id="new-attempt")).status_code == 409
    )
    assert read(c, cid)["verification"]["id"] == result["id"]
    assert close(c, cid, 3, result["id"]).status_code == 409
    assert read(c, cid)["state"] == "verification"
    assert len(ok(c.get("/api/insights"))["runs"]) == 1


def test_preview_tracks_selected_fields_and_observations_only(desk):
    app, c, _ = desk
    body = dict(BASE, fields=["时刻"])
    draft = ok(c.post(RUN + "/preview", json=body))
    with app.state.connect(write=True) as db:
        fixture_rule(db)
    request = dict(body, preview_digest=draft["preview_digest"])
    assert ok(c.post(RUN, json=request))["report"] == draft["report"]
    assert c.post(RUN, json=dict(request, fields=["日期"])).status_code == 409
    assert c.post(RUN, json=dict(request, mode="io")).status_code == 409
    assert c.post(RUN, json=dict(request, preview_digest="")).status_code == 422
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE gold SET expectation=json_set(expectation,'$.时刻','另一时刻')
                      WHERE tenant='jc' AND sample_id='MC-01'""")
    assert c.post(RUN, json=request).status_code == 409
    assert len(ok(c.get("/api/insights"))["runs"]) == 1


def test_direct_runs_keep_existing_operation_identity(desk):
    _, c, _ = desk
    direct = dict(BASE, operation_id="direct-27")
    one = ok(c.post(RUN, json=direct))
    assert ok(c.post(RUN, json=direct)) == one
    assert one["report"] == ok(c.post(RUN + "/preview", json=BASE))["report"]
    assert len(ok(c.get("/api/insights"))["runs"]) == 1
