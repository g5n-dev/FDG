"""Read-only replay is bound to one stored report, even after newer runs."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_measurement import BASE, RUN, SAMPLE, ok
from tests.test_sample_access_closure import bind


@pytest.fixture
def desk():
    app = fresh_app()
    try:
        with app.state.connect(write=True) as db:
            bind(db)
        with client_for(app) as fde:
            yield app, fde
    finally:
        app.state.tmpdir.cleanup()


def url(run):
    return SAMPLE + "/evaluations/" + run["id"] + "/recompute"


def test_recompute_exact_partial_past_history_without_writing_or_counting_twice(desk):
    app, c = desk
    body = {**BASE, "fields": ["时刻"], "mode": "io", "operation_id": "R18-retry"}
    run = ok(c.post(RUN, json=body))
    assert ok(c.post(RUN, json=body)) == run
    for _ in range(26):
        ok(c.post(RUN, json=BASE))
    assert run["id"] not in str(ok(c.get(SAMPLE))["history"])
    before = ok(c.get("/api/insights"))
    assert len(before["runs"]) == 27
    for _ in range(2):
        check = ok(c.post(url(run)))
        assert check["source_id"] == run["id"] and check["same"] and check["draft"]
        assert check["report"] == run["report"] and check["report"]["partial"]
    assert before == ok(c.get("/api/insights"))
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='evaluation.run'"
            ).fetchone()[0]
            == 27
        )
    assert (
        next(
            t["evaluations"]
            for t in ok(c.get("/api/dashboard"))["portfolio"]
            if t["id"] == "jc"
        )
        == 27
    )


@pytest.mark.parametrize(
    "change", ["source", "gold", "rule", "facts", "target", "missing"]
)
def test_recompute_refuses_changed_basis_and_invisible_reports(desk, change):
    app, c = desk
    run = ok(c.post(RUN, json=BASE))
    io = ok(c.post(RUN, json={**BASE, "mode": "io"}))
    assert c.post(url(run).replace("MC-01", "MC-02")).status_code == 404
    with client_for(app, tenant="hl") as other, client_for(app, "expert1") as expert:
        assert other.post(url(run)).status_code == 404
        assert expert.post(url(run)).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            {
                "source": "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'",
                "gold": "UPDATE gold SET expectation=json_set(expectation,'$.日期','周一') WHERE tenant='jc' AND sample_id='MC-01'",
                "rule": """INSERT INTO series VALUES('jc','rubric:日期','rubric','owner',1,'{"field":"日期","method":"exact"}','2026-01-01')""",
                "facts": "UPDATE samples SET trace=replace(trace,'周六','周日') WHERE tenant='jc' AND id='MC-01'",
                "target": "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'",
                "missing": "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'",
            }[change]
        )
    response = c.post(url(run))
    assert response.status_code == {"target": 403, "missing": 404}.get(change, 409)
    if change == "target":
        assert ok(c.post(url(io)))["same"]
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 2


def test_zero_judged_and_fault_recovery_never_rewrite_an_old_report(desk, monkeypatch):
    _, c = desk

    def fault(*args):
        raise RuntimeError("simulated fault")

    with monkeypatch.context() as scope:
        scope.setattr("fdg.trajectory.matches", fault)
        run = ok(c.post(RUN, json=BASE))
        assert run["report"]["pass_rate"] is None
        assert run["report"]["errors"] == 3 and run["report"]["known"] == 0
        assert ok(c.post(url(run)))["same"]
    fresh = ok(c.post(url(run)))
    assert fresh["same"] is False and fresh["report"]["errors"] == 0
    assert fresh["report"]["passed"] == 1 and fresh["report"]["known"] == 3
    assert ok(c.get("/api/insights"))["runs"][0]["report"] == run["report"]


@pytest.mark.parametrize("stored", ["null", "[]", "{}", '{"mode":"io","gold":1}'])
def test_incomplete_migrated_report_is_not_recomputed_under_guessed_defaults(
    desk, stored
):
    app, c = desk
    run = ok(c.post(RUN, json=BASE))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE evaluations SET report=? WHERE id=?", (stored, run["id"]))
    assert c.post(url(run)).status_code == 409
    with app.state.connect() as db:
        assert db.execute("SELECT report FROM evaluations").fetchone()[0] == stored
