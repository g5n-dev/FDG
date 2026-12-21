"""A frozen date handoff remains historical when the live rubric moves."""

from contextlib import closing
import pytest
from fdg.main import create_app
from tests.support import client_for
from tests.test_evaluation_preview_closure import fixture_rule
from tests.test_experiment_return_closure import issue
from tests.test_optimization import URL, start, ok


@pytest.mark.parametrize("change", ["rule", "case", "sample", "other"])
def test_date_handoff_rechecks_only_bound_versions_after_restart(tmp_path, change):
    path = tmp_path / "feedback.sqlite3"
    app = create_app(path, testing=True)
    with closing(client_for(app)) as c:
        cid = issue(c, "日期继承待核对")
        plan = dict(
            objective="dialogue.date",
            sample_ids=["MC-01"],
            issue={"id": cid, "version": 1},
        )
        old = start(c, **plan)
        url = URL + "/" + old["id"]
        with app.state.connect(write=True) as db:
            if change == "rule":
                fixture_rule(db)
                fixture_rule(db, 2)
            elif change == "sample":
                db.execute(
                    "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
                )
            elif change == "other":
                fixture_rule(db, field="无关字段")
        if change == "case":
            ok(
                c.post(
                    "/api/cases/" + cid,
                    json={
                        "version": 1,
                        "state": "diagnosis",
                        "note": "有新增证据，请检查",
                    },
                )
            )
    app = create_app(path, testing=True)
    with closing(client_for(app)) as c:
        row = ok(c.get(url))
        assert row["objective_checks"] == old["objective_checks"]
        assert row["objective_digest"] == old["objective_digest"]
        assert row["objective_review"]["current"] is (change == "other")
        assert row["objective_review"]["rules"]["日期"] == (
            2 if change == "rule" else 0
        )
        assert row["objective_review"]["issue_changed"] is (change == "case")
        assert row["objective_review"]["sample_changed"] is (change == "sample")
        if change == "rule":
            newer = start(c, **plan)
            assert newer["objective_review"]["current"]
            assert newer["objective_digest"] != old["objective_digest"]
            assert {
                x["rule_revision"]
                for x in newer["objective_checks"]
                if x["field"] == "日期"
            } == {2}
            assert ok(c.get(url))["objective_review"] == row["objective_review"]
        with closing(client_for(app, "auditor")) as audit:
            assert "objective_review" not in ok(audit.get(url))
        with closing(client_for(app, tenant="hl")) as other:
            assert other.get(url).status_code == 404
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            )
        denied = ok(c.get(url))
        assert denied["restricted"] and "objective_review" not in denied
        with app.state.connect() as db:
            assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 0
            assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
