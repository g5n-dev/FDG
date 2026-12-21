"""A closed experiment is still accountable to its original local observations."""

from copy import deepcopy

import pytest

from fdg.core import dump
from fdg.opt_store import fetch
from tests.support import client_for, fresh_app
from tests.test_experiment_history_closure import control_request
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok


def rename_observation(app, rid, old, new):
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_exposures SET request_id=? WHERE tenant='jc' AND run_id=? AND request_id=?",
                (new, rid, old),
            ).rowcount
            == 1
        )


@pytest.mark.parametrize(
    "change", ["deleted", "replaced", "unchanged", "before_snapshot"]
)
def test_closed_experiment_returns_only_verifiable_results(change):
    app = fresh_app()
    try:
        with client_for(app) as c:
            run = past_observations(app, c)
            rid = run["id"]
            path = URL + "/" + rid
            op = "import-34-operation"
            if change != "before_snapshot":
                run = act(
                    c, run, "feed", items=[control_request(run, 34)], feed_operation=op
                )
            done = act(c, run, "finish")
            assert done["outcome"] == "improved" and not done["proposal"]["published"]
            with app.state.connect() as db:
                original = fetch(db, "jc", rid)
                history = list(
                    map(
                        tuple,
                        db.execute("SELECT * FROM opt_history WHERE run_id=?", (rid,)),
                    )
                )
                row = tuple(
                    db.execute(
                        "SELECT * FROM opt_exposures WHERE run_id=? AND request_id='control-2'",
                        (rid,),
                    ).fetchone()
                )
            if change == "deleted":
                with app.state.connect(write=True) as db:
                    assert (
                        db.execute(
                            "DELETE FROM opt_exposures WHERE run_id=? AND request_id='control-2'",
                            (rid,),
                        ).rowcount
                        == 1
                    )
            elif change != "unchanged":
                rename_observation(app, rid, "control-2", "substitute")
            with client_for(app, tenant="hl") as other:
                assert (
                    ok(other.get(URL))["runs"] == []
                    and other.get(path).status_code == 404
                )
            for role in ("fde", "auditor", "approver"):
                with client_for(app, role) as reader:
                    result = ok(reader.get(path))
                    index = ok(reader.get(URL))
                    assert index["summary"] == {"runs": 1, "active": 0, "waiting": 0}
                    (item,) = index["runs"]
                    assert (
                        item["id"] == rid
                        and item["version"] == result["version"] == done["version"]
                    )
                    assert (
                        result["restore"]["verified"]
                        and "observation_snapshot" not in result
                    )
                    if change == "unchanged":
                        assert result["outcome"] == item["outcome"] == "improved"
                        assert result["proposal"] == done["proposal"]
                        assert reader.get(path + "/observations").status_code == 200
                    else:
                        assert result.get("observation_mismatch") is True
                        assert result["state"] == item["state"] == "restored"
                        assert not item.get("outcome") and not result.get("outcome")
                        assert (
                            not result["metrics"]
                            and "proposal" not in result
                            and "last_batch" not in result
                        )
                        assert reader.get(path + "/observations").status_code == 409
                    if role == "fde" and change != "before_snapshot":
                        assert reader.get(
                            path + "?feed_operation=" + op
                        ).status_code == (200 if change == "unchanged" else 409)
            if change == "deleted":
                with app.state.connect(write=True) as db:
                    db.execute(
                        "INSERT INTO opt_exposures VALUES(?,?,?,?,?,?,?,?,?)", row
                    )
            elif change != "unchanged":
                rename_observation(app, rid, "substitute", "control-2")
            assert ok(c.get(path)) == done
            assert ok(c.get(URL))["runs"][0]["state"] == "pending_promotion"
            with app.state.connect() as db:
                assert fetch(db, "jc", rid) == original
                assert (
                    list(
                        map(
                            tuple,
                            db.execute(
                                "SELECT * FROM opt_history WHERE run_id=?", (rid,)
                            ),
                        )
                    )
                    == history
                )
    finally:
        app.state.tmpdir.cleanup()


def replace_closed_record(app, record):
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=? AND version=?",
                (dump(record), record["id"], record["version"]),
            ).rowcount
            == 1
        )


@pytest.mark.parametrize(
    "field, replacement",
    [
        ("winner.allow", ["CONFIRMED", "PENDING"]),
        ("winner.digest", "another-candidate"),
        ("config.pct", 1),
        ("config.min_users", 100),
        ("restore.at", "2000-01-01T00:00:00+00:00"),
        ("proposal.candidate_digest", "other-winner"),
        ("proposal.environment", "unverified"),
        ("proposal.published", True),
        ("proposal.published", 0),
        ("proposal", None),
        ("outcome", None),
        ("observation_snapshot", None),
    ],
)
def test_proposal_needs_its_original_observation_basis(field, replacement):
    app = fresh_app()
    try:
        with client_for(app) as c:
            run = past_observations(app, c)
            rid = run["id"]
            path = URL + "/" + rid
            op = "observed-basis-39"
            run = act(
                c, run, "feed", items=[control_request(run, 39)], feed_operation=op
            )
            done = act(c, run, "finish")
            assert done["outcome"] == "improved" and not done["proposal"]["published"]
            with app.state.connect() as db:
                original = fetch(db, "jc", rid)
                assert original["observation_snapshot"]
            changed = deepcopy(original)
            group, _, key = field.partition(".")
            if key:
                changed[group][key] = replacement
            else:
                changed[group] = replacement
            replace_closed_record(app, changed)
            for role in ("fde", "auditor", "approver"):
                with client_for(app, role) as reader:
                    detail = ok(reader.get(path))
                    (item,) = ok(reader.get(URL))["runs"]
                    assert (detail["state"], item["state"]) == ("restored", "restored")
                    assert (
                        item["observation_mismatch"] and detail["observation_mismatch"]
                    )
                    assert not detail.get("outcome") and not item.get("outcome")
                    assert "proposal" not in detail and not detail["metrics"]
                    assert detail["history"] == done["history"]
                    assert reader.get(path + "/observations").status_code == 409
            assert c.get(path, params={"feed_operation": op}).status_code == 409
            with app.state.connect() as db:
                assert fetch(db, "jc", rid) == changed
            replace_closed_record(app, original)
            assert ok(c.get(path)) == done
            assert ok(c.get(URL))["runs"][0]["state"] == "pending_promotion"
            assert c.get(path + "/observations").status_code == 200
    finally:
        app.state.tmpdir.cleanup()
