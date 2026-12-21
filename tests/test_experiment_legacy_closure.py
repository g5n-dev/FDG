"""Old completed experiments have no row snapshot, but their saved policy and clock still apply."""

from contextlib import closing
from datetime import datetime, timedelta

import pytest

from fdg import opt_target
from fdg.core import dump
from fdg.main import create_app
from fdg.opt_rules import assign_arm
from fdg.opt_store import fetch
from tests.support import client_for
from tests.test_experiment_history_closure import control_request
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import URL, act, ok

OPERATION = "legacy-observed-36"


def old_experiment(app):
    with closing(client_for(app)) as user:
        run = past_observations(app, user)
        run = act(
            user,
            run,
            "feed",
            items=[control_request(run, 36)],
            feed_operation=OPERATION,
        )
        closed = act(user, run, "finish")
        assert closed["outcome"] == "improved" and closed["restore"]["verified"]
    rid = closed["id"]
    with app.state.connect(write=True) as db:
        record = fetch(db, "jc", rid)
        assert record.pop("observation_snapshot")
        db.execute(
            "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=?",
            (dump(record), rid),
        )
    return record


def change_row(app, record, field, value):
    assert field in {"policy_digest", "at", "status", "subject_hash"}
    rid = record["id"]
    with app.state.connect(write=True) as db:
        locator = " WHERE tenant='jc' AND run_id=? AND request_id='control-2'"
        old = db.execute("SELECT * FROM opt_exposures" + locator, (rid,)).fetchone()
        assert (
            db.execute(
                f"UPDATE opt_exposures SET {field}=?" + locator, (value, rid)
            ).rowcount
            == 1
        )
        assert opt_target.metrics(db, "jc", rid) == record["metrics"]
    return old[field]


@pytest.mark.parametrize(
    "scenario",
    ["wrong_policy", "after_restore", "before_start", "wrong_status", "wrong_group"],
)
def test_closed_legacy_proposal_requires_consistent_rows(
    tmp_path, monkeypatch, scenario
):
    path = tmp_path / "legacy.sqlite3"
    app = create_app(path, testing=True)
    record = old_experiment(app)
    rid = record["id"]
    url = URL + "/" + rid
    verified = record["verified"]
    start = datetime.fromisoformat(verified["at"])
    end = datetime.fromisoformat(record["restore"]["at"])
    # A valid historical experiment remains readable after its old lease expires.
    future = (
        datetime.fromisoformat(verified["expires"]) + timedelta(days=2)
    ).isoformat()
    monkeypatch.setattr(opt_target, "now", lambda: future)
    wrong_user = next(
        str(i) for i in range(1000) if assign_arm(rid, str(i), 50) == "treatment"
    )
    field, replacement = {
        "wrong_policy": ("policy_digest", record["winner"]["digest"]),
        "after_restore": ("at", (end + timedelta(seconds=1)).isoformat()),
        "before_start": ("at", (start - timedelta(seconds=1)).isoformat()),
        "wrong_status": ("status", "PENDING"),
        "wrong_group": ("subject_hash", wrong_user),
    }[scenario]
    with closing(client_for(app)) as user:
        original = ok(user.get(url))
        assert (
            original["outcome"] == "improved" and not original["proposal"]["published"]
        )
    old = change_row(app, record, field, replacement)
    restarted = create_app(path, testing=True)
    for role in ("fde", "auditor", "approver"):
        with closing(client_for(restarted, role)) as user:
            result = ok(user.get(url))
            (item,) = ok(user.get(URL))["runs"]
            assert (result.get("outcome"), item.get("outcome")) == (None, None)
            assert result["state"] == item["state"] == "restored"
            assert result["observation_mismatch"] and item["observation_mismatch"]
            assert not result["metrics"] and "proposal" not in result
            assert (
                result["restore"] == record["restore"]
                and result["history"] == original["history"]
            )
            assert user.get(url + "/observations").status_code == 409
            if role == "fde":
                assert (
                    user.get(url, params={"feed_operation": OPERATION}).status_code
                    == 409
                )
    with closing(client_for(restarted, tenant="hl")) as peer:
        assert peer.get(url).status_code == 404 and not ok(peer.get(URL))["runs"]
    assert change_row(restarted, record, field, old) == replacement
    with closing(client_for(restarted)) as user:
        assert ok(user.get(url)) == original
        assert (
            ok(user.get(url, params={"feed_operation": OPERATION}))["feed_receipt"]
            == record["last_batch"]
        )
        assert ok(user.get(URL))["runs"][0]["outcome"] == "improved"
    with restarted.state.connect() as db:
        assert fetch(db, "jc", rid) == record
