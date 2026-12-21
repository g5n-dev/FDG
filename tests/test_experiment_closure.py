"""Synthetic experiment evidence must survive removing one participant."""

import pytest

from fdg.opt_rules import assign_arm, fingerprint
from fdg.opt_target import conclusion
from tests.support import client_for, fresh_app
from tests.test_optimization import act, start


@pytest.fixture
def experiment():
    app = fresh_app()
    try:
        fde, approver = client_for(app), client_for(app, "approver")
        run = start(fde, pct=50, min_users=30)
        for action in ("search", "gate", "approve", "stage", "verify"):
            run = act(approver if action == "approve" else fde, run, action)
        yield fde, run
    finally:
        app.state.tmpdir.cleanup()


def observe(experiment, ctrl, test):
    fde, run = experiment
    populations = {"control": iter(ctrl), "treatment": iter(test)}
    rows = []
    for i in range(2000):
        user = f"user-{i}"
        arm = assign_arm(run["id"], fingerprint(["jc", run["id"], user]), 50)
        if arm not in populations:
            continue
        events = next(populations[arm], None)
        if events is None:
            del populations[arm]
            if not populations:
                break
            continue
        for status in events:
            rows.append(
                {"user_id": user, "request_id": f"req-{len(rows)}", "status": status}
            )
    assert not populations
    run = act(fde, run, "feed", items=rows)
    if run["state"] == "running":
        run = act(fde, run, "finish")
    assert run["restore"]["verified"] and run["target"]["pct"] == 0
    return run


CONFIRMED = ["CONFIRMED"]
PENDING = ["PENDING"]
MIX = [CONFIRMED] * 60 + [PENDING] * 40


@pytest.mark.parametrize(
    "control,treatment",
    [
        (MIX, [PENDING] * 100),
        (MIX, [CONFIRMED] * 100),
        ([CONFIRMED] * 29 + [PENDING], [CONFIRMED] * 20 + [PENDING] * 10),
        ([CONFIRMED] * 29 + [["REJECTED"] * 20], MIX),
        (MIX, [CONFIRMED] * 10 + [PENDING] * 19),
        ([CONFIRMED] * 100, [CONFIRMED] * 100),
    ],
)
def test_insufficient_support_does_not_generate_proposal(
    experiment, control, treatment
):
    run = observe(experiment, control, treatment)
    assert run["outcome"] == "inconclusive" and run["state"] == "restored"
    assert "proposal" not in run


def test_clear_replicated_gain_and_equal_or_worse_outcome(experiment):
    run = observe(experiment, MIX, MIX)
    assert run["outcome"] == "improved" and run["state"] == "pending_promotion"
    assert run["proposal"]["published"] is False
    stats = run["metrics"]
    same = {"control": stats["control"], "treatment": stats["control"]}
    worse = {"control": stats["treatment"], "treatment": stats["control"]}
    assert conclusion(same, run["config"]) == "inconclusive"
    assert conclusion(worse, run["config"]) == "inconclusive"
    # Keep both opportunity types represented by many users. The apparent
    # gain disappears if the one affected user is removed.
    once = {**stats["control"], "false_claims": 1, "false_claim_rate": 0.01}
    assert conclusion({**stats, "control": once}, run["config"]) == "inconclusive"
    loss = {**stats["treatment"], "valid_confirmations": 59, "lost_confirmations": 1}
    assert (
        conclusion({**stats, "treatment": loss}, run["config"]) == "guardrail_breached"
    )


def test_missing_receipts_stop_before_promotion(experiment):
    run = observe(experiment, MIX, [CONFIRMED] * 60 + [PENDING] * 20 + [[None]] * 20)
    assert run["outcome"] == "guardrail_breached" and run["state"] == "restored"
    assert "proposal" not in run
