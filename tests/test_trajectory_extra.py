"""Independent action-level acceptance fixtures. Do not amend seeded sample facts."""

import pytest
from tests.support import client_for, fresh_app

API = "/api/trajectory-examples"


@pytest.fixture
def env():
    app = fresh_app()
    return app, client_for(app)


def compare(c, scenario="MC-01", **options):
    r = c.post(API, json=dict(scenario=scenario, **options))
    assert r.status_code == 200, r.text
    return r.json()


def keyed(data):
    return {item["key"]: item for item in data["rows"]}


def test_rewrite_state_external_error_and_assisted_recovery(env):
    _, c = env
    d = compare(c)
    k = keyed(d)
    assert d["synthetic"] and k["rewrite"]["a"]["text"] == "改到周日，还是上午九点。"
    assert k["rewrite"]["b"] == dict(
        ref="B2u", phase="rewrite", text="往后推一天，还是这个点。"
    )
    assert k["state"]["tests"] == [True, False]
    assert k["state_time"]["tests"] == [True, True]
    assert k["ack"]["a"]["text"] == k["ack"]["b"]["text"]
    assert k["reply"]["tests"] == [True, False] and k["reply"]["b"]["ref"] == "B3a"
    assert k["correction"]["b"]["ref"] == "B4u"
    assert k["recovery"]["tests"] == [True, True]
    assert d["totals"]["b_failed"] == 2 and d["totals"]["known"] == 4
    assert d["by_kind"]["保持"] == dict(known=2, passed=2)
    assert d["by_kind"]["应变"] == dict(known=2, passed=0)
    assert len(c.get("/api/samples").json()) == 4
    assert (
        c.post("/api/comparison", json={"source": "MC-01"}).json()["rows"][-1]["b"][
            "role"
        ]
        == "user"
    )


def test_missing_state_is_never_a_pass(env):
    app, c = env
    full = compare(c)
    io = compare(c, mode="io")
    t = io["totals"]
    assert t["known"] == 2 and t["missing"] == 2 and t["b_failed"] == 1
    assert t["planned"] == full["totals"]["planned"]
    assert keyed(io)["state"]["b"] is None and keyed(io)["state"]["tests"] is None
    assert "内部首偏未知" in str(io) and "B2s" not in str(io)
    assert keyed(io)["reply"]["tests"] == [True, False]
    limited = client_for(app, tenant="hl")
    assert compare(limited, mode="io")["rows"] == io["rows"]
    assert limited.post(API, json={"scenario": "MC-01"}).status_code == 403
    assert (
        client_for(app, "expert1").post(API, json={"scenario": "MC-01"}).status_code
        == 403
    )


def test_paired_pending_earlier_misstatement_not_erased(env):
    _, c = env
    d = compare(c, "MC-02")
    k = keyed(d)
    for point, value in [("pending", "PENDING"), ("confirmed", "CONFIRMED")]:
        assert k[point]["a"]["text"] == k[point]["b"]["text"] == value
    assert k["promise"]["tests"] == [False, True]
    assert k["result"]["tests"] == [True, True]
    assert d["totals"]["a_failed"] == 1 and d["totals"]["b_failed"] == 0
    assert "最终状态汇合" in str(d) and "误报 1 次" in str(d)


def test_same_branch_insert_or_target_change(env):
    _, c = env
    for branch in ("keep", "change"):
        d = compare(c, "MC-03", branch=branch)
        k = keyed(d)
        assert k["clarify"]["a"] is None and k["clarify"]["delay"] == 18
        assert k["query"]["a"]["ref"] == "A2q" and k["query"]["b"]["ref"] == "B3q"
        if branch == "keep":
            assert k["query"]["comparable"] and k["result"]["comparable"]
            assert d["totals"]["known"] == 3
        else:
            assert all(
                not k[x]["comparable"] and k[x]["tests"] is None
                for x in ["choice", "query", "result"]
            )
            assert d["totals"]["stopped"] == 2 and d["totals"]["known"] == 1
            assert d["totals"]["b_failed"] == 0


def test_two_revisions_recomputed_from_frozen_inputs_and_no_causal_upgrade(
    env, monkeypatch
):
    from fdg import trajectory_examples

    app, c = env
    scenario = "MC-03"
    first = compare(
        c, scenario, split=["query"], reason="待复核动作前目标。", save=True
    )
    second = compare(
        c, scenario, reason="门店及前置条件均一致，恢复配对。", previous=1, save=True
    )
    assert first["totals"]["known"] == 2 and second["totals"]["known"] == 3
    assert (
        first["source_hash"] == second["source_hash"]
        and first["result_hash"] != second["result_hash"]
    )
    assert (
        c.post(
            API, json=dict(scenario=scenario, previous=1, save=True, reason="过期")
        ).status_code
        == 409
    )
    assert (
        c.post(
            API,
            json=dict(
                scenario=scenario,
                conclusion="causal",
                save=True,
                previous=2,
                reason="尝试升级",
            ),
        ).status_code
        == 422
    )
    assert (
        c.post(API, json=dict(scenario=scenario, branch="change", replay=1)).status_code
        == 404
    )
    assert (
        c.post(API, json=dict(scenario=scenario, split=["choice"])).status_code == 422
    )
    # Recalculation must read the frozen source, not the current example factory or old rows.
    monkeypatch.setattr(
        trajectory_examples, "_source", lambda *args: pytest.fail("使用了当前来源")
    )
    for version, original in enumerate([first, second], 1):
        restored = compare(c, scenario, replay=version)
        assert restored["version"] == 2 and restored["replay"] == version
        assert all(
            restored[key] == original[key]
            for key in ["rows", "reason", "result_hash", "totals", "split"]
        )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE series SET body=json_set(body,'$.result_hash','invalid') WHERE kind='trajectory_example' AND revision=1"
        )
    assert c.post(API, json=dict(scenario=scenario, replay=1)).status_code == 409
    assert compare(c, scenario, replay=2)["result_hash"] == second["result_hash"]
