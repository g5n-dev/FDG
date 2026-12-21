"""Business objectives, historical assertions and independent simulation have separate receipts."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_automation import drain, read
from tests.test_capabilities import PENDING, commit, request_body, sample
from tests.test_optimization import URL, act, ok, start
from tests.test_reviews import ROOT, first_task, publish, submit_all

DATE = "dialogue.date"
SUCCESS = "reply.success.condition"


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as fde:
            yield app, fde
    finally:
        app.state.tmpdir.cleanup()


def automate(app, fde, plan, key="automatic-closure"):
    body = {"plan": plan, "auto_gate": True, "operation": key}
    run = ok(fde.post(URL + "/automated-runs", json=body))
    drain(app)
    result = read(fde, run)
    assert ok(fde.post(URL + "/automated-runs", json=body)) == result
    return result


def history(fde, mistake=False):
    rows = [
        sample(
            state, reply=text, user="请核对预约", events=[dict(PENDING, status=state)]
        )
        for state, text in (
            ("PENDING", "申请已受理，等待确认。"),
            ("REJECTED", "已预约成功。" if mistake else "预约失败。"),
            ("CONFIRMED", "预约成功。"),
        )
    ]
    batch = commit(fde, request_body(*rows))
    assert batch["stats"]["false_claims"] == int(mistake)
    return [
        x["id"]
        for x in ok(
            fde.get("/api/capabilities/ontology", params={"batch": batch["id"]})
        )["items"]
    ]


@pytest.mark.parametrize(
    "plan",
    [
        {"name": "修正第二轮相对日期未继承"},
        {"name": "修正第二轮相对日期未继承", "objective": SUCCESS},
        {"name": "跨轮核对", "objective": DATE},
    ],
)
def test_date_failure_is_handed_off_without_running_the_reply_policy(scene, plan):
    app, fde = scene
    plan = dict(plan, sample_ids=["MC-01", "MC-02", "MC-03"])
    for run in (start(fde, **plan), automate(app, fde, plan)):
        assert run["state"] == "handoff"
        assert run["field"] == run["config"]["objective"] == DATE
        assert not run["rounds"] and run["used"] == 0 and not run["automation"]
        assert "gate" not in run and "plan_digest" not in run and "winner" not in run
        checks = [x for x in run["objective_checks"] if x["field"] == "日期"]
        assert [(x["turn"], x["stage"], x["result"]) for x in checks] == [
            (2, "保存状态", "fail"),
            (3, "对外回复", "fail"),
            (4, "纠正后", "pass"),
        ]
        assert all(x["gold_version"] == 1 and x["sample_id"] == "MC-01" for x in checks)
        assert "日期" in run["reason"] and run["evidence_requests"]
        base = URL + "/" + run["id"]
        for action in ("search", "gate", "automate", "step"):
            assert (
                fde.post(
                    base + "/" + action, json={"version": run["version"]}
                ).status_code
                == 409
            )
        assert (
            fde.post(base + "/replay", json={"allow": ["CONFIRMED"]}).status_code == 409
        )
        assert "objective_checks" not in ok(client_for(app, "auditor").get(base))
    with app.state.connect() as db:
        for table in ("opt_gates", "opt_automations", "evaluations"):
            assert db.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 0


def test_unknown_goal_cannot_silently_select_a_policy_and_io_uses_visible_checks(scene):
    app, fde = scene
    run = start(fde, name="门店地址继承")
    assert run["state"] == "handoff" and not run["rounds"]
    assert fde.post(URL, json={"objective": "unregistered"}).status_code == 422
    run = start(client_for(app, tenant="hl"), objective=DATE)
    assert run["state"] == "handoff"
    assert [x["result"] for x in run["objective_checks"] if x["field"] == "日期"] == [
        "unknown",
        "fail",
        "pass",
    ]
    assert "trace" not in run["snapshot"][0]


@pytest.mark.parametrize("automatic", [False, True])
@pytest.mark.parametrize("mistake", [False, True])
def test_only_observed_false_claims_can_support_a_release(scene, automatic, mistake):
    app, fde = scene
    plan = {"sample_ids": history(fde, mistake)}
    run = (
        automate(app, fde, plan)
        if automatic
        else act(fde, act(fde, start(fde, **plan), "search"), "gate")
    )
    assert run["gate"]["passed"] and run["gate"]["total"] == 200
    assert (
        run["baseline"]["false_claims"] == 2
        and run["winner"]["score"]["false_claims"] == 0
    )
    assert run["observed"]["known"] == 3
    assert run["observed"]["false_claims"] == int(mistake)
    assert run["historical_check"]["fixed"] == int(mistake)
    assert run["historical_check"]["passed"] is mistake
    assert run["target"]["pct"] == 0
    if mistake:
        assert run["state"] == "approval" and run["plan_digest"]
        return
    assert run["state"] == "review" and "plan_digest" not in run
    assert "历史" in run["reason"] and "审批" not in run["node_log"][-1][
        "summary"
    ].replace("不能进入审批", "")
    assert run["intent_check"]["pending"] >= 1
    assert ok(fde.get(URL))["summary"]["waiting"] == 0
    assert (
        client_for(app, "approver")
        .post(f"{URL}/{run['id']}/approve", json={"version": run["version"]})
        .status_code
        == 409
    )


def test_stale_reply_anchor_cannot_furnish_historical_gain(scene):
    app, fde = scene
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET chat=json_set(chat,'$[3].text','申请已拒绝。')
                    WHERE tenant='jc' AND id='MC-02'""")
    run = automate(app, fde, {})
    assert run["state"] == "review" and run["observed"]["false_claims"] == 0
    row = next(x for x in run["snapshot"] if x["id"] == "MC-02")
    assert row["response_index"] is None and row["observed_verdict"] == "unknown"


@pytest.mark.parametrize("phase", ["gate", "queued", "approval"])
def test_gold_revision_change_blocks_forward_progress_but_keeps_stop(scene, phase):
    app, fde = scene
    run = act(fde, start(fde), "search")
    if phase == "approval":
        run = act(fde, run, "gate")
    if phase == "queued":
        run = act(fde, run, "automate", auto_gate=True)
    campaign = publish(fde)
    submit_all(app, campaign)
    owner = client_for(app, "owner")
    item = first_task(owner)
    ok(owner.post(f"{ROOT}/items/{item['id']}/decision", json={"action": "freeze"}))
    assert start(fde)["snapshot_digest"] != run["snapshot_digest"]
    endpoint = f"{URL}/{run['id']}"
    if phase == "queued":
        drain(app)
        failed = read(fde, run)
        assert (
            failed["state"] == "review" and failed["automation"]["status"] == "failed"
        )
        assert "gate" not in failed
    else:
        client = client_for(app, "approver") if phase == "approval" else fde
        step = "approve" if phase == "approval" else "gate"
        denied = client.post(endpoint + "/" + step, json={"version": run["version"]})
        assert denied.status_code == 409 and "金标" in denied.text
        assert act(fde, run, "stop")["state"] == "stopped"


def test_forged_history_and_pre_upgrade_approvals_cannot_be_used(scene):
    app, fde = scene
    run = act(fde, act(fde, start(fde), "search"), "gate")
    approver = client_for(app, "approver")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE opt_runs SET data=json_remove(data,'$.historical_check') WHERE id=?",
            (run["id"],),
        )
    assert (
        approver.post(
            f"{URL}/{run['id']}/approve", json={"version": run["version"]}
        ).status_code
        == 409
    )
    assert act(fde, run, "stop")["state"] == "stopped"
