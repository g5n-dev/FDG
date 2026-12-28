"""Only a current, fully attributable local observation can support a proposal."""

import pytest

from fdg import opt_store, opt_target
from fdg.core import dump, now
from fdg.opt_rules import BASELINE, assign_arm, decide, fingerprint
from tests.support import client_for, fresh_app
from tests.test_optimization import URL, act, ok, start


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def issue(c, text):
    return ok(
        c.post(
            "/api/cases",
            json={
                "sample_id": "MC-01",
                "title": text,
                "reason": "仅供办理人查阅的合成依据",
            },
        )
    )["id"]


def test_issue_handoff_keeps_identity_through_frozen_checks_and_return(scene):
    app, c = scene
    first, other = issue(c, "第二轮日期未继承"), issue(c, "确认话术需复核")
    ref = {"id": first, "version": 1}
    plan = {"sample_ids": ["MC-01"], "issue": ref, "objective": "dialogue.date"}
    run = start(c, **plan)
    assert run["config"]["issue"] == ref and run["state"] == "handoff"
    assert run["field"] == "dialogue.date" and "gate" not in run
    assert sum(p["result"] == "fail" for p in run["objective_checks"]) == 2
    cases = {i["id"]: i for i in ok(c.get("/api/cases"))}
    assert cases[first]["optimization_runs"] == [{"id": run["id"], "issue_version": 1}]
    assert cases[other]["optimization_runs"] == []
    assert cases[first]["state"] == "new" and cases[first]["version"] == 1
    with client_for(app, "auditor") as audit:
        record = ok(audit.get(URL + "/" + run["id"]))
        assert first not in str(record) and "合成依据" not in str(record)
    with client_for(app, tenant="hl") as second:
        assert second.post(URL, json=plan).status_code in (404, 409, 422)
        assert not ok(second.get(URL))["runs"]
    assert c.post(URL, json={**plan, "sample_ids": ["MC-02"]}).status_code == 409
    assert c.post(URL, json={**plan, "objective": None}).status_code == 422
    ok(
        c.post(
            "/api/cases/" + first,
            json={"version": 1, "state": "diagnosis", "note": "重新核对第二轮"},
        )
    )
    assert c.post(URL, json=plan).status_code == 409
    assert len(ok(c.get(URL))["runs"]) == 1
    assert ok(c.get(URL + "/" + run["id"]))["config"]["issue"] == ref


def test_reopened_issue_invalidates_queued_optimization_without_changing_the_issue(
    scene,
):
    from tests.test_automation import drain

    app, c = scene
    ident = issue(c, "承诺误报")
    plan = {
        "issue": {"id": ident, "version": 1},
        "objective": "reply.success.condition",
    }
    run = ok(
        c.post(
            URL + "/automated-runs",
            json={"operation": "issue-queue-011", "plan": plan, "auto_gate": True},
        )
    )
    assert run["automation"]["status"] == "queued"
    ok(
        c.post(
            "/api/cases/" + ident,
            json={"version": 1, "state": "diagnosis", "note": "收到新证据，更新问题"},
        )
    )
    drain(app)
    record = ok(c.get(URL + "/" + run["id"]))
    assert not record["rounds"] and "gate" not in record
    assert record["automation"]["status"] == "failed"
    assert ok(c.get("/api/cases"))[0]["version"] == 2


def past_observations(app, c, *, source="imported"):
    # Construct an already-observed fixture. No approval, staging or traffic API is called.
    run = act(c, act(c, start(c, pct=50, min_users=10), "search"), "gate")
    assert run["state"] == "approval" and run["historical_check"]["passed"]
    with app.state.connect(write=True) as db:
        r = opt_store.fetch(db, "jc", run["id"])
        expiry = opt_target.deadline(3600)
        ts = now()
        r.update(
            state="running",
            stage={
                "operation_id": "synthetic-observation",
                "accepted": ts,
                "traffic": 0,
            },
            approved_by="approver",
            approval={
                "actor": "approver",
                "at": ts,
                "plan_digest": r["plan_digest"],
                "decision": "approve",
            },
            verified={"digest": r["winner"]["digest"], "at": ts, "expires": expiry},
        )
        db.execute(
            "UPDATE opt_runs SET state=?,data=? WHERE tenant='jc' AND id=?",
            ("running", dump(r), r["id"]),
        )
        db.execute(
            "INSERT INTO opt_targets VALUES(?,?,?,?,?,?,?,?)",
            (
                "jc",
                r["id"],
                dump(BASELINE),
                dump(r["winner"]["allow"]),
                r["winner"]["digest"],
                50,
                expiry,
                r["stage"]["operation_id"],
            ),
        )
        for arm, policy in (("control", BASELINE), ("treatment", r["winner"]["allow"])):
            for i in range(30):
                key = f"{arm}-{i}"
                subject = next(
                    h
                    for j in range(1000)
                    if assign_arm(r["id"], (h := fingerprint([key, j])), 50) == arm
                )
                status = "PENDING" if i % 2 else "CONFIRMED"
                db.execute(
                    "INSERT INTO opt_exposures VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        "jc",
                        r["id"],
                        key,
                        subject,
                        arm,
                        status,
                        decide(status, policy)["verdict"],
                        fingerprint(policy),
                        now(),
                    ),
                )
        # Give all 60 historic rows their own batch and independent audit receipt.
        r["last_batch"] = dict(
            source=source, new=60, duplicates=0, at=ts, version=r["version"] + 1
        )
        r["metrics"] = opt_target.metrics(db, "jc", r["id"])
        opt_store.persist(
            db, {"id": r["created_by"], "tenant": "jc", "role": "fde"}, r, "feed"
        )
    return ok(c.get(URL + "/" + r["id"]))


@pytest.mark.parametrize(
    "change",
    ["sample", "policy", "verdict", "arm", "missing_review", "wrong_lease", "none"],
)
def test_finish_cannot_credit_changed_sources_or_wrong_observation_versions(
    scene, change
):
    app, c = scene
    r = past_observations(app, c)
    with app.state.connect(write=True) as db:
        if change == "sample":
            assert (
                db.execute(
                    "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
                ).rowcount
                == 1
            )
        elif change in ("missing_review", "wrong_lease"):
            stored = opt_store.fetch(db, "jc", r["id"])
            if change == "missing_review":
                stored.pop("approval")
            else:
                stored["verified"]["expires"] = opt_target.deadline(7200)
            assert (
                db.execute(
                    "UPDATE opt_runs SET data=? WHERE tenant='jc' AND id=?",
                    (dump(stored), r["id"]),
                ).rowcount
                == 1
            )
        elif change == "arm":
            assert (
                db.execute(
                    "UPDATE opt_exposures SET subject_hash=(SELECT subject_hash FROM opt_exposures WHERE run_id=? AND request_id='control-1') WHERE run_id=? AND request_id='treatment-1'",
                    (r["id"], r["id"]),
                ).rowcount
                == 1
            )
        elif change == "policy":
            assert (
                db.execute(
                    "UPDATE opt_exposures SET policy_digest='old' WHERE run_id=? AND request_id='treatment-1'",
                    (r["id"],),
                ).rowcount
                == 1
            )
        elif change == "verdict":
            assert (
                db.execute(
                    "UPDATE opt_exposures SET verdict='withheld' WHERE run_id=? AND request_id='control-1'",
                    (r["id"],),
                ).rowcount
                == 1
            )
    result = act(c, r, "finish")
    assert result["restore"]["verified"] and result["target"]["pct"] == 0
    if change == "none":
        assert result["outcome"] == "improved" and not result["proposal"]["published"]
    else:
        assert result["state"] == "restored" and result["outcome"] == "interrupted", (
            result["outcome"]
        )
        assert "proposal" not in result and "依据" in result["reason"]
        assert result["excluded_observations"] == 60
    assert ok(c.get(URL + "/" + r["id"]))["outcome"] == result["outcome"]
    assert (
        c.post(
            URL + "/" + r["id"] + "/finish", json={"version": r["version"]}
        ).status_code
        == 409
    )


def test_late_observation_after_evidence_change_is_not_consumed(scene):
    app, c = scene
    run = past_observations(app, c)
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    result = act(
        c,
        run,
        "feed",
        items=[
            {"request_id": "late-local", "user_id": "synthetic", "status": "PENDING"}
        ],
    )
    assert result["state"] == "restored" and result["outcome"] == "interrupted"
    assert result["restore"]["verified"] and not result["target"]["pct"]
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_exposures WHERE run_id=?", (run["id"],)
            ).fetchone()[0]
            == 60
        )
