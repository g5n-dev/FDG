"""Intent checks use the frozen development plan, including intermediate candidates."""

import pytest

from fdg import optimization as opt
from fdg.opt_rules import BASELINE, CONFIRM, qualifies, score
from tests.support import client_for, fresh_app

URL = "/api/optimization"


@pytest.fixture
def ops():
    app = fresh_app()
    yield app, client_for(app)
    app.state.tmpdir.cleanup()


def post(client, path="", **body):
    response = client.post(URL + path, json=body)
    assert response.status_code == 200, response.text
    return response.json()


def advance(client, run, action, **body):
    return post(client, f"/{run['id']}/{action}", version=run["version"], **body)


def codes(item):
    return [issue["code"] for issue in item["issues"]]


def test_first_change_need_not_be_the_remaining_error(ops):
    _, client = ops
    initial = post(client)
    assert initial["intent_check"] == {
        "total": 0,
        "flagged": 0,
        "flagged_rounds": [],
        "items": [],
    }
    run = advance(client, initial, "step")
    first = run["intent_check"]
    assert first["total"] == first["flagged"] == 2
    assert first["flagged_rounds"] == [1]
    assert run["rounds"][0]["candidates"][0]["first"] == "MC-01"
    for index, expected in enumerate(["MC-02", "MC-01"], 1):
        item = first["items"][index - 1]
        assert (item["round"], item["candidate"], item["status"]) == (
            1,
            index,
            "improving",
        )
        assert codes(item) == ["excess_errors"]
        assert (item["issues"][0]["actual"], item["issues"][0]["expected"]) == (1, 0)
        assert [(e["id"], e["verdict"]) for e in item["evidence"]] == [
            (expected, "false_claim")
        ]
    run = advance(client, run, "search")
    result = run["intent_check"]
    assert result["total"] == 3 and result["flagged"] == 2
    assert result["flagged_rounds"] == [1]
    assert result["items"][:2] == first["items"]
    winner = result["items"][-1]
    assert winner["round"] == 2 and winner["candidate"] == 1
    assert (
        winner["status"] == "passed" and not winner["issues"] and not winner["evidence"]
    )
    assert advance(client, run, "gate")["intent_check"] == result


def test_background_gate_failure_belongs_only_to_the_selected_candidate(ops):
    app, client = ops
    run = advance(client, post(client, max_errors=1), "automate", auto_gate=True)
    assert opt.run_automation_once(app.state.connect)
    path = URL + "/" + run["id"]
    dev = client.get(path).json()["intent_check"]
    assert dev["flagged"] == 0 and dev["total"] == 2
    assert opt.run_automation_once(app.state.connect)
    result = client.get(path).json()
    assert result["state"] == "review"
    report = result["intent_check"]
    assert report["flagged_rounds"] == [1] and report["flagged"] == 1
    for item, candidate in zip(
        report["items"], result["rounds"][0]["candidates"], strict=True
    ):
        assert candidate["qualified"]
        if candidate["digest"] == result["winner"]["digest"]:
            assert item["status"] == "gate_failed" and codes(item) == ["gate_failed"]
        else:
            assert item["status"] == "passed" and not item["issues"]
    assert "GS-07" not in str(report)
    assert not opt.run_automation_once(app.state.connect)


def test_multiple_reasons_and_sandbox_match_frozen_custom_policy(ops):
    _, client = ops
    flow = client.get(URL + "/plans/catalog").json()["default"]
    nodes = flow["nodes"]
    for node in nodes:
        if node["use"] == "optimizer.generate@1":
            node.update(
                use="optimizer.rules@1",
                params={"rules": [{"when": BASELINE, "then": "withhold"}]},
            )
    nodes.insert(-2, {"use": "replay.require_gain@1", "params": {"min_count": 3}})
    workflow = post(client, "/plans/save", **flow)
    run = post(client, workflow_id=workflow["id"])
    trial = post(client, f"/{run['id']}/replay", allow=[])
    item = trial["intent_check"]
    assert item["status"] == "regression"
    assert set(codes(item)) == {"confirmation_loss", "min_gain"}
    assert [(e["id"], e["verdict"]) for e in item["evidence"]] == [("MC-03", "lost")]
    assert not trial["qualified"] and "修复" in trial["reason"]
    saved = advance(client, run, "search")
    assert saved["state"] == "review"
    assert saved["intent_check"]["items"] == [dict(item, round=1, candidate=1)]
    assert saved["used"] == 3


def test_no_gain_and_nonzero_threshold(ops):
    _, client = ops
    run = post(client, max_errors=2)
    path = f"/{run['id']}/replay"
    same = post(client, path, allow=BASELINE)
    assert not same["qualified"]
    assert same["intent_check"]["status"] == "no_gain"
    assert codes(same["intent_check"]) == ["no_improvement"]
    improved = post(client, path, allow=["CONFIRMED", "PENDING"])
    assert improved["qualified"] and improved["intent_check"]["status"] == "passed"
    assert not improved["intent_check"]["issues"]
    assert client.get(URL + "/" + run["id"]).json()["intent_check"]["total"] == 0


@pytest.mark.parametrize(
    "plan", [{"sample_ids": ["LC-07"]}, {"sample_ids": ["MC-03"]}, {"max_replays": 1}]
)
def test_no_completed_round_is_not_counted_as_a_failed_iteration(ops, plan):
    _, client = ops
    run = post(client, **plan)
    if run["state"] == "ready":
        run = advance(client, run, "search")
    assert run["intent_check"]["total"] == 0
    assert not run["intent_check"]["items"]


def test_protection_checks_report_all_relevant_reasons():
    from fdg.opt_rules import score_issues

    rows = [{"status": "PENDING"}, {"status": "CONFIRMED"}]
    before = score(rows, BASELINE)
    changed = dict(score(rows, CONFIRM), known=1, unknown=1)
    assert not qualifies(before, changed, 0)
    assert {x["code"] for x in score_issues(before, changed, 0)} == {
        "known_changed",
        "unknown_increased",
    }
    empty = score([], BASELINE)
    assert [x["code"] for x in score_issues(empty, empty, 0)] == ["no_evidence"]


def test_old_run_uses_its_own_frozen_rules_without_rewriting(ops):
    app, client = ops
    flow = client.get(URL + "/plans/catalog").json()["default"]
    flow["nodes"].insert(
        -2, {"use": "replay.require_gain@1", "params": {"min_count": 3}}
    )
    ref = post(client, "/plans/save", **flow)
    run = advance(
        client, post(client, workflow_id=ref["id"], strategy="strict"), "search"
    )
    expected = run["intent_check"]
    assert codes(expected["items"][0]) == ["min_gain"]
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE opt_runs SET data=json_remove(data,'$.rounds[0].candidates[0].issues')
                      WHERE tenant='jc' AND id=?""",
            (run["id"],),
        )
    flow["nodes"][-3]["params"]["min_count"] = 1
    post(client, "/plans/save", parent=ref["id"], **flow)
    loaded = client.get(URL + "/" + run["id"]).json()
    assert loaded["intent_check"] == expected
    assert "issues" not in loaded["rounds"][0]["candidates"][0]
    assert loaded["version"] == run["version"]


def test_both_first_round_repairs_share_one_replay_and_keep_their_own_evidence(ops):
    app, client = ops
    run = advance(client, post(client, max_replays=9), "step")
    original = run["rounds"][0]["candidates"]
    assert run["intent_check"]["pending"] == 2
    assert run["intent_check"]["repairs"] == []
    run = advance(client, run, "automate", auto_gate=True)
    assert opt.run_automation_once(app.state.connect)
    path = URL + "/" + run["id"]
    dev = client.get(path).json()
    assert dev["state"] == "candidate" and "gate" not in dev
    assert dev["rounds"][0]["candidates"] == original
    assert dev["used"] == 9 and dev["rounds"][1]["used"] == 3
    (repaired,) = dev["rounds"][1]["candidates"]
    assert repaired["allow"] == CONFIRM and repaired["qualified"]
    assert repaired["parents"] == [c["digest"] for c in original]
    assert repaired["parent"] == original[0]["digest"]
    checks = dev["intent_check"]
    assert checks["pending"] == 0 and checks["flagged"] == 2
    assert checks["repairs"] == [
        {
            "round": 1,
            "candidate": i,
            "by_round": 2,
            "by_candidate": 1,
            "removed": [state],
            "before": 1,
            "after": 0,
        }
        for i, state in enumerate(["REJECTED", "PENDING"], 1)
    ]
    for old, fix in zip(original, checks["repairs"], strict=True):
        allow = [x for x in old["allow"] if x not in fix["removed"]]
        assert allow == repaired["allow"]
        assert (
            old["score"]["valid_confirmations"]
            == repaired["score"]["valid_confirmations"]
            == 1
        )
        assert old["score"]["unknown"] == repaired["score"]["unknown"] == 1
    assert opt.run_automation_once(app.state.connect)
    assert not opt.run_automation_once(app.state.connect)
    final = client.get(path).json()
    assert final["gate"]["passed"] and final["intent_check"] == checks
    assert final["state"] == "approval" and final["target"]["pct"] == 0
    summary = client.get(URL).json()["runs"][0]["intent_summary"]
    assert summary["pending"] == 0 and summary["repairs"] == checks["repairs"]
    assert "MC-0" not in str(summary)
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 1


@pytest.mark.parametrize("limits", [{"max_rounds": 1}, {"max_replays": 8}])
def test_unreplayed_or_unqualified_patch_never_clears_a_candidate(ops, limits):
    _, client = ops
    stopped = advance(client, post(client, **limits), "search")
    assert stopped["state"] == "review" and stopped["used"] == 6
    assert stopped["intent_check"]["pending"] == 2
    assert not stopped["intent_check"]["repairs"]
    flow = client.get(URL + "/plans/catalog").json()["default"]
    flow["nodes"].insert(
        -2, {"use": "replay.require_gain@1", "params": {"min_count": 3}}
    )
    ref = post(client, "/plans/save", **flow)
    constrained = advance(client, post(client, workflow_id=ref["id"]), "search")
    assert constrained["intent_check"]["pending"] == 3
    assert not constrained["intent_check"]["repairs"]


def test_legacy_equivalent_patch_and_negative_controls(ops):
    from copy import deepcopy

    from fdg.opt_intent import summary

    _, client = ops
    run = advance(client, post(client), "search")
    rounds = deepcopy(run["rounds"])
    winner = rounds[1]["candidates"][0]
    winner.pop("parents", None)
    assert summary(rounds, None)["pending"] == 0
    assert summary(rounds, winner["digest"])["pending"] == 3
    winner["parents"] = [rounds[0]["candidates"][0]["digest"]]
    assert summary(rounds, None)["pending"] == 1
    winner["score"]["valid_confirmations"] = 0
    assert summary(rounds, None)["pending"] == 2
