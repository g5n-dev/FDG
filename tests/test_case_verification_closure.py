"""The assertion behind an issue must survive retries, clock skew and staff handoff."""

import pytest
from fastapi.testclient import TestClient

from fdg import workbench
from tests.support import client_for, fresh_app
from tests.test_measurement import BASE, RUN, SAMPLE, ok
from tests.test_sample_access_closure import bind
from tests.test_service_closure import form, go, issue


@pytest.fixture()
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            bind(db)
            db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),
                meta=replace(meta,'周六','周日') WHERE tenant='jc' AND id='MC-01'""")
        with client_for(app) as c, TestClient(app) as visitor:
            yield app, c, visitor
    finally:
        app.state.tmpdir.cleanup()


def open_case(c):
    cid = ok(
        c.post(
            "/api/cases",
            json={"sample_id": "MC-01", "title": "核对日期", "reason": "合成记录"},
        )
    )["id"]
    ok(go(c, cid, 1, "diagnosis"))
    ok(go(c, cid, 2, "verification"))
    return cid


def read(c, cid):
    return ok(c.get("/api/cases", params={"id": cid}))[0]


def close(c, cid, version, report):
    return c.post(
        "/api/cases/" + cid,
        json={
            "state": "closed",
            "version": version,
            "note": "完整复验",
            "evaluation_id": report,
        },
    )


@pytest.mark.parametrize("boundary", ["new", "reopened", "followup"])
@pytest.mark.parametrize("backwards", [False, True])
def test_same_tick_or_rewound_clock_does_not_reuse_prior_check(
    desk, monkeypatch, boundary, backwards
):
    _app, c, visitor = desk
    tick = ["2026-11-08T02:01:00+00:00"]
    monkeypatch.setattr(workbench, "now", lambda: tick[0])
    if boundary == "followup":
        ok(visitor.post(issue(c), json=form()))
        cid = ok(c.get("/api/cases"))[0]["id"]
        ok(go(c, cid, 1, "diagnosis"))
        ok(go(c, cid, 2, "verification"))
    if boundary == "reopened":
        cid = open_case(c)
    first = ok(c.post(RUN, json=BASE))
    if backwards:
        tick[0] = "2026-11-08T02:00:00+00:00"
    if boundary == "new":
        cid = open_case(c)
        version = 3
    elif boundary == "reopened":
        ok(go(c, cid, 3, "closed"))
        ok(go(c, cid, 4, "diagnosis"))
        ok(go(c, cid, 5, "verification"))
        version = 6
    else:
        ok(visitor.post(issue(c), json=form(comment="追加核实另一时点")))
        ok(go(c, cid, 4, "verification"))
        version = 5
    assert go(c, cid, version, "closed").status_code == 409, (
        "上轮或建单前的报告被用来结束本次核查"
    )
    assert read(c, cid)["state"] == "verification"
    if backwards:
        tick[0] = "2026-11-08T01:59:00+00:00"
    second = ok(c.post(RUN, json=BASE))
    assert [r["id"] for r in ok(c.get(SAMPLE))["history"]][:2] == [
        second["id"],
        first["id"],
    ]
    assert [r["id"] for r in ok(c.get("/api/insights"))["runs"]][:2] == [
        second["id"],
        first["id"],
    ]
    ok(go(c, cid, version, "closed"))
    assert read(c, cid)["history"][0]["evaluation_id"] == second["id"]


def test_bound_recheck_and_its_closure_receipt_belong_to_one_case(desk):
    app, c, _ = desk
    a, b = open_case(c), open_case(c)
    order = {"id": a, "version": 3}
    request = {**BASE, "issue": order, "operation_id": "original-issue-13"}
    report = ok(c.post(RUN, json=request))
    assert ok(c.post(RUN, json=request)) == report
    assert read(c, a)["verification"]["id"] == report["id"]
    assert read(c, b)["verification"] is None
    assert go(c, b, 3, "closed").status_code == 409
    newer = ok(c.post(RUN, json={**BASE, "issue": order}))
    assert close(c, a, 3, report["id"]).status_code == 409
    assert close(c, a, 3, None).status_code == 409
    assert read(c, a)["version"] == 3
    ok(close(c, a, 3, newer["id"]))
    assert read(c, a)["history"][0]["evaluation_id"] == newer["id"]
    assert c.post(RUN, json={**BASE, "issue": order}).status_code == 409
    assert c.post(RUN + "/preview", json={**BASE, "issue": order}).status_code == 409
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.closed' AND resource=? AND json_extract(detail,'$.evaluation_id')=?",
                (a, newer["id"]),
            ).fetchone()[0]
            == 1
        )
    assert ok(c.post(RUN, json=request)) == report
    assert go(c, b, 3, "closed").status_code == 409


@pytest.mark.parametrize("scope", ["target", "tenant"])
def test_history_insights_and_dashboard_count_the_same_visible_reports(desk, scope):
    app, c, _ = desk
    cid = open_case(c)
    io = ok(c.post(RUN, json={**BASE, "mode": "io"}))
    full = ok(c.post(RUN, json=BASE))

    def assert_visible(expected):
        assert [r["id"] for r in ok(c.get(SAMPLE))["history"]] == expected
        assert [r["id"] for r in ok(c.get("/api/insights"))["runs"]] == expected
        portfolio = ok(c.get("/api/dashboard"))["portfolio"]
        assert next(x["evaluations"] for x in portfolio if x["id"] == "jc") == len(
            expected
        )

    assert_visible([full["id"], io["id"]])
    sql = (
        "UPDATE targets SET mode=? WHERE tenant='jc' AND id='booking'"
        if scope == "target"
        else "UPDATE tenants SET mode=? WHERE id='jc'"
    )
    with app.state.connect(write=True) as db:
        db.execute(sql, ("io",))
    assert_visible([io["id"]])
    assert full["id"] not in str(read(c, cid))
    assert go(c, cid, 3, "closed").status_code in (403, 409)
    with app.state.connect(write=True) as db:
        db.execute(sql, ("full",))
    assert_visible([full["id"], io["id"]])
    ok(close(c, cid, 3, full["id"]))
    with app.state.connect(write=True) as db:
        db.execute(sql, ("io",))
    assert full["id"] not in str(read(c, cid))


def test_unassigned_pass_does_not_discharge_two_distinct_requests(desk):
    _, c, _ = desk
    first, second = open_case(c), open_case(c)
    wrong = ok(c.post(RUN, json=BASE))
    assert wrong["report"]["passed"] == 3
    assert go(c, first, 3, "closed").status_code == 409, (
        "同一份无归属的报告错误结束并行诉求"
    )
    assert go(c, second, 3, "closed").status_code == 409
    specific = ok(c.post(RUN, json={**BASE, "issue": {"id": first, "version": 3}}))
    ok(close(c, first, 3, specific["id"]))
    assert go(c, second, 3, "closed").status_code == 409
    assert read(c, second)["verification"] is None
    # After the first case has closed, a new assessment only has one possible destination.
    later = ok(c.post(RUN, json=BASE))
    ok(close(c, second, 3, later["id"]))


def test_new_case_cannot_steal_an_earlier_unambiguous_report(desk):
    _, c, _ = desk
    first = open_case(c)
    prior = ok(c.post(RUN, json=BASE))
    second = open_case(c)
    assert read(c, second)["verification"] is None
    ok(close(c, first, 3, prior["id"]))
    assert go(c, second, 3, "closed").status_code == 409


def test_recheck_against_an_old_gold_stays_historical_and_cannot_close(desk):
    app, c, _ = desk
    cid = open_case(c)
    args = {**BASE, "issue": {"id": cid, "version": 3}}
    saved = ok(c.post(RUN, json=args))
    with app.state.connect(write=True) as db:
        db.execute("""INSERT INTO gold SELECT 'r13-revision-2',tenant,sample_id,2,expectation,evidence,source,created_at
                 FROM gold WHERE tenant='jc' AND sample_id='MC-01' AND revision=1""")
    assert read(c, cid)["verification"] is None
    assert close(c, cid, 3, saved["id"]).status_code == 409
    assert c.post(RUN, json=args).status_code == 409
    assert c.post(RUN + "/preview", json=args).status_code == 409
    assert ok(c.post(RUN, json=BASE))["report"]["gold"] == 1
    assert go(c, cid, 3, "closed").status_code == 409
    newer = ok(c.post(RUN, json={**args, "gold_version": 2}))
    assert close(c, cid, 3, saved["id"]).status_code == 409
    ok(close(c, cid, 3, newer["id"]))
    assert [row["gold_version"] for row in ok(c.get(SAMPLE))["history"]] == [2, 1, 1]
