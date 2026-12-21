"""Intent-level read model, including visibility and post-release cohort boundaries."""

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_voice_contract import body, goal, path
from tests.test_voice_cycles import call, ok, project
from tests.test_voice_quality import candidate, edit, replay, save, speech

INTENT = "配送进度"


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def url(contract):
    return path(contract) + "/intents/progress"


def groups(client, contract):
    return {item["intent"]: item for item in ok(client.get(url(contract)))["items"]}


def confirm(client, raw, intent=INTENT):
    request = edit(client, raw)
    for segment in request["segments"]:
        if segment["speaker"] == "customer":
            segment["intent"] = intent
    save(client, raw, request)


def fixed_release(client, contract):
    raw = call(client, contract, "baseline", started_at="2026-12-31T00:00:00Z")
    confirm(client, raw)
    endpoint = path(contract) + "/intents"
    trial, changes = replay(client, endpoint, candidate())
    assert trial["fixed"] == 1
    assert ok(client.post(endpoint + "/publish", json=changes))["revision"] == 1
    return raw


def test_empty_rules_and_missing_labels_distinguish_confirmed_names_from_unknown(setup):
    _, c = setup
    doc = project(c)
    empty = ok(c.get(url(doc)))
    assert empty["rule_version"] == empty["total_calls"] == empty["total_turns"] == 0
    rules = ok(c.get(path(doc) + "/intents"))["rules"]
    assert [row["intent"] for row in empty["items"]] == [
        rule["intent"] for rule in rules
    ]
    assert all(
        row["configured"] and row["status"] == "sample" and not row["evidence"]
        for row in empty["items"]
    )
    raw = call(
        c,
        doc,
        "greeting",
        False,
        segments=[
            speech(0, 200, "您好", "agent"),
            speech(400, 900, "到哪了"),
            speech(1000, 1400, "在路上", "agent"),
            speech(1700, 2000, "查一下进度"),
            speech(2300, 3000, "还在派送", "agent"),
            speech(3300, 3600, "开票需要什么"),
            speech(3900, 5900, "需要抬头", "agent"),
        ],
    )
    initial = groups(c, doc)
    assert initial[""]["unlabeled"] == 1 and initial[""]["status"] == "label"
    assert initial[""]["evidence"][0]["turn"] == 4
    assert initial["进度查询"]["evidence"][0]["turn"] == 2
    request = edit(c, raw)
    request["segments"][1]["intent"] = "进度查询"
    request["segments"][3]["intent"] = "订单详情"
    request["segments"][5]["intent"] = "开票咨询"
    save(c, raw, request)
    data = ok(c.get(url(doc)))
    assert data["total_calls"] == 1 and data["total_turns"] == 3
    by_name = {item["intent"]: item for item in data["items"]}
    progress = by_name["进度查询"]
    assert (
        progress["calls"],
        progress["turns"],
        progress["predicted"],
        progress["confirmed"],
    ) == (1, 2, 2, 1)
    assert (
        progress["correct"] == progress["false_positives"] == progress["adverse"] == 1
    )
    assert progress["status"] == "tune" and progress["fixed"] == 0
    assert by_name["订单详情"]["errors"] == by_name["开票咨询"]["errors"] == 1
    assert (
        by_name["开票咨询"]["status"] == "missing_rule"
        and not by_name["开票咨询"]["configured"]
    )
    assert by_name["开票咨询"]["evidence"][0]["predicted"] == ""
    assert by_name[""]["turns"] == 1 and by_name[""]["status"] == "tune"
    assert "签收单" not in str(data) and "开票需要什么" not in str(data)


def test_current_revision_needs_actual_fix_and_new_confirmed_calls_not_old_replays(
    setup,
):
    _, c = setup
    doc = project(c, min_calls=2)
    older = call(c, doc, "before-publication")
    baseline = fixed_release(c, doc)
    confirm(c, older)
    progress = groups(c, doc)[INTENT]
    assert progress["status"] == "retest" and progress["fixed"] == 1
    assert progress["retest"]["calls"] == 0 and progress["retest"]["report"] is None
    assert any(
        x["id"] == baseline["id"] and x["kind"] == "fixed" for x in progress["evidence"]
    )
    # A late arrival with an earlier business date counts only when independently labelled.
    fresh = call(
        c,
        doc,
        "new-a",
        segments=[
            speech(0, 500, "到哪了"),
            speech(600, 1100, "在路上", "agent"),
            speech(1500, 2200, "到哪了"),
            speech(2600, 5700, "稍候", "agent"),
        ],
    )
    pending = groups(c, doc)[INTENT]
    assert pending["status"] == "label" and pending["retest"]["unlabeled"] == 2
    confirm(c, fresh)
    partial = groups(c, doc)[INTENT]
    assert partial["status"] == "insufficient"
    assert partial["retest"]["turns"] == partial["retest"]["correct"] == 2
    assert partial["retest"]["calls"] == partial["retest"]["report"]["total"] == 1
    confirm(c, call(c, doc, "new-b"))
    passed = groups(c, doc)[INTENT]
    assert (
        passed["status"] == "passed" and passed["retest"]["report"]["verdict"] == "pass"
    )
    assert passed["retest"]["calls"] == 2 and passed["retest"]["turns"] == 3
    unrelated = call(
        c, doc, "independent", False, segments=[speech(0, 4000, "其他事项")]
    )
    confirm(c, unrelated, "其他事项")
    assert groups(c, doc)[INTENT]["retest"] == passed["retest"]
    call(c, doc, "new-c")
    assert groups(c, doc)[INTENT]["status"] == "label"


@pytest.mark.parametrize("wrong_type", ["miss", "false_positive"])
def test_unresolved_new_misclassification_cannot_pass_contract_only(setup, wrong_type):
    _, c = setup
    doc = project(c)
    fixed_release(c, doc)
    confirm(c, call(c, doc, "new-good"))
    assert groups(c, doc)[INTENT]["status"] == "passed"
    if wrong_type == "miss":
        raw = call(c, doc, "new-miss", segments=[speech(0, 2000, "查询派送位置")])
        confirm(c, raw)
    else:
        raw = call(c, doc, "new-false-positive")
        confirm(c, raw, "其他分类")
    result = groups(c, doc)[INTENT]
    assert (
        result["status"] == "failed" and result["retest"]["report"]["verdict"] == "pass"
    )
    key = "errors" if wrong_type == "miss" else "false_positives"
    assert result[key] == result["retest"][key] == 1
    assert result["evidence"][0]["id"] == raw["id"]


def test_contract_originals_and_latest_timing_are_kept_separate(setup):
    _, c = setup
    doc = project(
        c,
        north_star=goal("resolution_rate", 100),
        guards=[goal("transfer_rate", 0), goal("response_p95_ms", 600)],
    )
    fixed_release(c, doc)
    raw = call(c, doc, "guard-fail", transferred=True)
    edited = edit(c, raw)
    edited["segments"][0]["intent"] = INTENT
    edited["segments"][1]["start_ms"] = 3000
    save(c, raw, edited)
    item = groups(c, doc)[INTENT]
    assert item["status"] == "failed" and item["risks"] == 1 and item["adverse"] == 0
    report = item["retest"]["report"]
    assert (
        report["north_star"]["status"] == "pass"
        and report["guards"][0]["status"] == "fail"
    )
    assert (
        report["guards"][1]["value"] == 500 and report["guards"][1]["status"] == "pass"
    )


def test_missing_receipts_cannot_be_inferred_and_coverage_is_per_intent(setup):
    _, c = setup
    doc = project(c, min_coverage=80)
    fixed_release(c, doc)
    confirm(c, call(c, doc, "missing-receipt", None))
    confirm(c, call(c, doc, "valid-receipt"))
    item = groups(c, doc)[INTENT]
    assert item["missing"] == 1 and item["status"] == "insufficient"
    metric = item["retest"]["report"]["north_star"]
    assert (metric["total"], metric["known"], metric["value"], metric["status"]) == (
        2,
        1,
        100,
        "unknown",
    )


@pytest.mark.parametrize("change", ["relabel", "holdout", "new_release"])
def test_fix_eligibility_expires_on_relabel_holdout_or_superseding_rule(setup, change):
    app, c = setup
    doc = project(c)
    raw = fixed_release(c, doc)
    confirm(c, call(c, doc, "new-confirmation"))
    assert groups(c, doc)[INTENT]["status"] == "passed"
    if change == "relabel":
        confirm(c, raw)
    elif change == "holdout":
        with app.state.connect(write=True) as db:
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.family',
                    (SELECT json_extract(meta,'$.family') FROM samples WHERE tenant='jc' AND id=?),
                    '$.holdout',1) WHERE tenant='jc' AND id='MC-01'""",
                (raw["sample_id"],),
            )
    else:
        endpoint = path(doc) + "/intents"
        change_set = candidate(previous=1)
        change_set["rules"][0]["keywords"].append("配送进度如何")
        trial, payload = replay(c, endpoint, change_set, "rule-superseding-2")
        assert trial["fixed"] == 0
        assert ok(c.post(endpoint + "/publish", json=payload))["revision"] == 2
    data = ok(c.get(url(doc)))
    item = next(row for row in data["items"] if row["intent"] == INTENT)
    assert item["status"] == "clean" and item["fixed"] == 0
    assert item["retest"]["calls"] == 0 and item["retest"]["report"] is None
    if change == "holdout":
        assert raw["id"] not in str(data) and data["total_calls"] == 1


def test_authorization_version_isolation_and_bounded_read_only_query_count(setup):
    app, c = setup
    doc = project(c)
    for peer, status in [
        (TestClient(app), 401),
        (client_for(app, "admin"), 403),
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        assert peer.get(url(doc)).status_code == status
    rev = ok(
        c.post(
            path(doc).rsplit("/", 1)[0],
            json=body(previous=1, contract_no="VC-01", operation="project-version-2"),
        )
    )
    assert c.get(url(doc), headers={"X-Tenant": "hl"}).status_code == 409
    for n in range(15):
        call(c, doc, f"raw-{n}")
    assert ok(c.get(url(rev)))["total_calls"] == 0
    from fdg.voice_progress import progress

    member = ok(c.get("/api/session"))["user"]
    queries = []
    with app.state.connect() as db:
        db.execute("PRAGMA query_only=ON")
        db.set_trace_callback(queries.append)
        result = progress(doc["project_id"], 1, u=member, db=db)
    assert result == ok(c.get(url(doc)))
    assert len(queries) <= 10
    assert len(groups(c, doc)["进度查询"]["evidence"]) == 12


def test_secondary_keyword_evidence_does_not_count_as_a_prediction_or_retest(setup):
    app, c = setup
    doc = project(c)
    examples = [
        call(c, doc, f"shadow-{i}", segments=[speech(0, 1200, "查一下我的报修进度")])
        for i in range(5)
    ]
    row = groups(c, doc)["故障报修"]
    assert row["calls"] == row["predicted"] == row["confirmed"] == 0
    assert row["status"] == "sample" and row["alternatives"] == 5
    assert [x["id"] for x in row["alternative_evidence"]] == [
        r["id"] for r in examples[-1:-4:-1]
    ]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (examples[-1]["sample_id"],),
        )
        db.execute("DELETE FROM voice_alternatives WHERE tenant='jc'")
    data = ok(c.get(url(doc)))
    assert examples[-1]["id"] not in str(data)
    row = next(item for item in data["items"] if item["intent"] == "故障报修")
    assert row["alternatives"] == 4
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM voice_alternatives WHERE tenant='jc'"
            ).fetchone()[0]
            == 0
        )


def test_io_uses_only_observable_goal_and_never_exposes_receipts(setup):
    app, _ = setup
    c = client_for(app, "fde", "hl")
    doc = project(
        c, north_star=goal("response_p95_ms", 600), guards=[goal("transfer_rate", 20)]
    )
    raw = call(c, doc, "dialogue-only", None)
    confirm(c, raw)
    endpoint = path(doc) + "/intents"
    _, changes = replay(c, endpoint, candidate())
    ok(c.post(endpoint + "/publish", json=changes))
    confirm(c, call(c, doc, "new-dialogue", None))
    data = ok(c.get(url(doc)))
    assert "resolved" not in str(data) and "receipt" not in str(data)
    row = next(item for item in data["items"] if item["intent"] == INTENT)
    assert (
        row["status"] == "passed"
        and row["retest"]["report"]["north_star"]["value"] == 500
    )
