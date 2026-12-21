"""End-to-end replay of speech quality and version-bound machine intent rules."""

from copy import deepcopy

import pytest

from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        client = client_for(app)
        contract = project(client)
        yield app, client, contract, cycles(contract).removesuffix("/cycles")
    finally:
        app.state.tmpdir.cleanup()


def speech(start, end, text, speaker="customer"):
    return {"speaker": speaker, "start_ms": start, "end_ms": end, "text": text}


def path(raw):
    return "/api/voice/calls/" + raw["id"]


def edit(client, raw):
    labels = ok(client.get(path(raw) + "/labels"))
    return {
        "previous": labels["revision"],
        "operation": f"label-{raw['id']}-{labels['revision']}",
        "segments": labels["segments"],
        "note": "人工核对",
        "tags": ["复核完成"],
    }


def save(client, raw, body):
    return ok(client.post(path(raw) + "/labels", json=body))


def annotated(client, contract, name="manual"):
    raw = call(client, contract, name)
    body = edit(client, raw)
    body["segments"][0].update(intent="配送进度", tags=["物流"])
    save(client, raw, body)
    return raw


def candidate(previous=0, label="配送进度"):
    return {"previous": previous, "rules": [{"intent": label, "keywords": ["到哪了"]}]}


def replay(client, url, request, operation="speech-rules-001"):
    trial = ok(client.post(url + "/preview", json=request))
    return trial, {**request, "preview": trial["preview"], "operation": operation}


def test_timing_uses_actual_intervals_and_keeps_raw_evaluation(setup):
    _, client, contract, base = setup
    raw = call(
        client,
        contract,
        "boundary",
        duration_ms=7500,
        segments=[
            speech(0, 250, "您好", "agent"),
            speech(300, 900, "物流到哪了"),
            speech(850, 1200, "稍等", "agent"),
            speech(1400, 1800, "查到了吗"),
            speech(3301, 3800, "正在派送", "agent"),
            speech(3900, 4300, "谢谢"),
        ],
    )
    url = path(raw) + "/quality"
    result = ok(client.get(url))
    assert result["status"] == "fail" and result["risks"] == 4
    assert result["revision"] == 0 and result["comparison"] is None
    assert result["overlaps"] == [{"turn": 2, "start_ms": 850, "end_ms": 900}]
    assert result["gaps"] == [{"start_ms": 4300, "end_ms": 7500, "duration_ms": 3200}]
    assert result["longest_ms"] == 3200
    assert [row["response_ms"] for row in result["turns"]] == [None, 0, 1501, None]
    assert [row["flags"] for row in result["turns"]] == [
        [],
        ["坐席抢话"],
        ["响应超时"],
        ["未见坐席回复"],
    ]
    assert ok(client.get(base + "/calls", params={"scope": "risk"}))["total"] == 1
    edit1 = edit(client, raw)
    edit1["segments"][2]["start_ms"] = 900
    edit1["segments"][4]["start_ms"] = 3300
    edit1["segments"][5]["end_ms"] = 4500
    save(client, raw, edit1)
    new = ok(client.get(url))
    assert new["revision"] == 1 and new["risks"] == 1
    assert new["gaps"] == new["overlaps"] == []
    assert new["longest_ms"] == 3000 and new["turns"][2]["response_ms"] == 1500
    assert new["comparison"]["cer"] == 0 and new["comparison"]["role_accuracy"] < 100
    assert ok(client.get(url + "?revision=0"))["risks"] == 4
    assert client.get(url + "?revision=4").status_code == 404
    edit2 = edit(client, raw)
    edit2["segments"].append({**speech(4700, 4800, "再见", "agent"), "turn": 4})
    save(client, raw, edit2)
    assert ok(client.get(url))["status"] == "pass"
    assert ok(client.get(url + "?revision=1"))["risks"] == 1
    assert ok(client.get(base + "/calls", params={"scope": "risk"}))["total"] == 0
    assert ok(client.get(path(raw))) == raw


def test_linked_turn_uses_machine_context_only_and_prefers_direct_hit(setup):
    _, client, contract, base = setup
    raw = call(
        client,
        contract,
        "context",
        segments=[
            speech(0, 250, "投诉"),
            speech(300, 500, "还要等多久"),
            speech(700, 900, "退款到账了吗"),
            speech(1100, 1300, "还有多久"),
            speech(1400, 1750, "没有其他问题"),
        ],
    )
    body = edit(client, raw)
    a, b, c, d, e = body["segments"]
    a.update(intent="人工自定义", tags=["片段标签"])
    b.update(related_turns=[1], intent="投诉")
    c.update(related_turns=[1, 2], intent="退费退款")
    d.update(related_turns=[1, 3], intent="退费退款")
    e.update(intent="")
    save(client, raw, body)
    turns = ok(client.get(path(raw) + "/quality"))["turns"]
    assert [t["intent"] for t in turns] == ["投诉", "投诉", "退费退款", "退费退款", ""]
    assert [t["inherited"] for t in turns] == [None, 1, None, 3, None]
    assert turns[1]["keywords"] == [] and turns[2]["keywords"] == ["退款"]
    assert turns[0]["expected"] == "人工自定义"
    result = ok(client.get(base + "/intents"))
    assert result["score"] == {
        "total": 5,
        "known": 4,
        "detected": 4,
        "correct": 3,
        "precision": 75,
        "accuracy": 75,
        "f1": 75,
    }
    assert len(result["errors"]) == 1 and result["errors"][0]["id"] == raw["id"]
    assert result["intents"] == sorted(["投诉", "退费退款"])
    for key, value, expected in [
        ("intent", "人工自定义", 0),
        ("intent", "退费退款", 1),
        ("tag", "复核完成", 1),
        ("tag", "片段标签", 1),
        ("tag", "片段", 0),
        ("scope", "unlabeled", 0),
    ]:
        assert ok(client.get(base + "/calls", params={key: value}))["total"] == expected
    assert (
        ok(client.get(base + "/calls", params={"tag": "片段标签", "intent": "投诉"}))[
            "total"
        ]
        == 1
    )


def test_preview_publish_reindexes_predictions_and_blocks_net_regression(setup):
    app, client, contract, base = setup
    url = base + "/intents"
    raw = annotated(client, contract)
    call(client, contract, "unlabeled")
    before = ok(client.get(url))
    assert before["revision"] == 0 and before["score"]["known"] == 1
    assert before["score"]["correct"] == 0
    trial, payload = replay(client, url, candidate())
    assert trial["before"] == before["score"] and trial["after"]["accuracy"] == 100
    assert trial["fixed"] == 1 and trial["regressed"] == 0
    assert trial["changed"] == 2 and len(trial["changes"]) == 2
    assert ok(client.get(url)) == before
    assert ok(client.get(base + "/calls", params={"intent": "配送进度"}))["total"] == 0
    changed = deepcopy(payload)
    changed["rules"][0]["keywords"].append("物流")
    assert client.post(url + "/publish", json=changed).status_code == 409
    assert ok(client.post(url + "/publish", json=payload)) == {"revision": 1}
    assert ok(client.post(url + "/publish", json=payload)) == {"revision": 1}
    assert client.post(url + "/publish", json=changed).status_code == 409
    assert (
        client.post(
            url + "/publish", json={**payload, "operation": "different-key"}
        ).status_code
        == 409
    )
    assert client.post(url + "/preview", json=candidate()).status_code == 409
    assert client.post(url + "/preview", json=candidate(1)).status_code == 422
    assert ok(client.get(path(raw) + "/quality"))["rule_version"] == 1
    assert (
        ok(client.get(base + "/calls", params={"intent": "配送进度", "tag": "物流"}))[
            "total"
        ]
        == 1
    )
    assert ok(client.get(base + "/calls", params={"intent": "进度查询"}))["total"] == 0
    call(client, contract, "after-publish")
    assert ok(client.get(base + "/calls", params={"intent": "配送进度"}))["total"] == 3
    latest = ok(client.get(url))
    assert latest["revision"] == 1 and latest["history"][0]["rules"] == payload["rules"]
    assert latest["score"]["known"] == 1 and latest["score"]["total"] == 3
    lower, rejected = replay(client, url, candidate(1, "错误意图"), "speech-rules-002")
    assert lower["regressed"] == 1 and lower["fixed"] == 0
    denied = client.post(url + "/publish", json=rejected)
    assert denied.status_code == 409 and "退化" in denied.text
    assert ok(client.get(url)) == latest
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.intent.publish' AND tenant='jc' AND resource=?",
                (contract["project_id"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("mutation", ["call", "label", "holdout"])
def test_evidence_drift_rejects_publication_and_holdouts_disappear(setup, mutation):
    app, client, contract, base = setup
    raw = annotated(client, contract)
    url = base + "/intents"
    _, payload = replay(client, url, candidate())
    if mutation == "call":
        call(client, contract, "after-preview")
    elif mutation == "label":
        body = edit(client, raw)
        body["segments"][0]["intent"] = "进度查询"
        save(client, raw, body)
    else:
        with app.state.connect(write=True) as db:
            db.execute(
                """UPDATE samples SET meta=json_set(meta,'$.family','protected')
                          WHERE tenant='jc' AND id=?""",
                (raw["sample_id"],),
            )
            db.execute("""UPDATE samples SET meta=json_set(meta,'$.family','protected','$.holdout',1)
                          WHERE tenant='jc' AND id='MC-01'""")
        assert client.get(path(raw) + "/quality").status_code == 404
        assert ok(client.get(base + "/calls", params={"tag": "物流"}))["total"] == 0
        now = ok(client.get(url))
        assert now["score"]["total"] == 0 and now["score"]["accuracy"] is None
        assert not now["errors"] and not now["intents"]
        trial = ok(client.post(url + "/preview", json=candidate()))
        assert trial["changes"] == [] and trial["after"]["known"] == 0
        assert raw["id"] not in str([now, trial])
    denied = client.post(url + "/publish", json=payload)
    assert denied.status_code == 409 and "变化" in denied.text
    assert ok(client.get(url))["revision"] == 0


def test_rule_validation_and_cross_tenant_denials(setup):
    app, client, contract, base = setup
    raw = annotated(client, contract)
    url = base + "/intents"
    _, payload = replay(client, url, candidate())
    for other, status in [
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        assert other.get(path(raw) + "/quality").status_code == status
        assert other.get(url).status_code == status
        assert other.post(url + "/preview", json=candidate()).status_code == status
        assert other.post(url + "/publish", json=payload).status_code == status
    for rules in [
        [],
        [{"intent": "A", "keywords": ["me", "ME"]}],
        [{"intent": "A", "keywords": ["X"]}, {"intent": "a", "keywords": ["Y"]}],
        [{"intent": "甲", "keywords": ["X"]}, {"intent": "乙", "keywords": ["x"]}],
        [{"intent": "甲", "keywords": ["   "]}],
    ]:
        assert (
            client.post(
                url + "/preview", json={"previous": 0, "rules": rules}
            ).status_code
            == 422
        )


def test_auto_suggestion_replays_visible_turns_without_overwriting_rules(setup):
    app, client, contract, base = setup
    url = base + "/intents"
    assert client.get(url + "/suggest").status_code == 409
    raw = call(
        client, contract, "collision", segments=[speech(0, 400, "查一下报修进度")]
    )
    body = edit(client, raw)
    body["segments"][0]["intent"] = "故障报修"
    save(client, raw, body)
    original = ok(client.get(url))
    result = ok(client.get(url + "/suggest"))
    assert result["revision"] == 0
    assert result["trial"]["fixed"] == 1 and not result["trial"]["regressed"]
    assert result["rules"][4]["intent"] == "故障报修"
    assert ok(client.get(url)) == original
    assert client_for(app, "expert1").get(url + "/suggest").status_code == 403
    assert client_for(app, "fde", "hl").get(url + "/suggest").status_code == 404
    proposal = {
        "rules": result["rules"],
        "previous": 0,
        "preview": result["trial"]["preview"],
        "operation": "suggest-project-v1",
    }
    second = call(client, contract, "conflict", segments=[speech(0, 400, "报修进度")])
    body = edit(client, second)
    body["segments"][0]["intent"] = "进度查询"
    save(client, second, body)
    assert client.get(url + "/suggest").status_code == 409
    assert client.post(url + "/publish", json=proposal).status_code == 409
    body = edit(client, second)
    body["segments"][0]["intent"] = "故障报修"
    save(client, second, body)
    proposal["preview"] = ok(client.get(url + "/suggest"))["trial"]["preview"]
    assert ok(client.post(url + "/publish", json=proposal))["revision"] == 1
    assert ok(client.get(url))["score"]["correct"] == 2
    assert client.get(url + "/suggest").status_code == 409


def conflict(client, contract, name, text, expected, *, count=1):
    raw = call(
        client,
        contract,
        name,
        segments=[speech(i * 50, i * 50 + 40, text) for i in range(count)],
    )
    body = edit(client, raw)
    for row in body["segments"]:
        row["intent"] = expected
    save(client, raw, body)
    return raw


def proposal_from_suggestion(data, operation="publish-from-suggestion"):
    return {
        "previous": data["revision"],
        "rules": data["rules"],
        "preview": data["trial"]["preview"],
        "operation": operation,
    }


def test_target_search_reaches_rare_collisions_without_replaying_every_candidate(
    setup, monkeypatch
):
    from fdg import voice_quality

    _, client, contract, base = setup
    url = base + "/intents/suggest"
    for i, (text, label) in enumerate(
        [
            ("投诉转人工", "转人工"),
            ("退款改期", "预约改期"),
            ("报修进度", "故障报修"),
        ]
    ):
        conflict(client, contract, f"frequent-{i}", text, label, count=4 - i)
    conflict(client, contract, "rare", "质保安装", "预约安装")
    # A high-frequency conflict which is not the requested target must not win.
    real_trial = voice_quality._trial
    trials = []

    def trace(*args, **kwargs):
        trials.append(1)
        return real_trial(*args, **kwargs)

    monkeypatch.setattr(voice_quality, "_trial", trace)
    result = ok(client.get(url, params={"intent": "预约安装"}))
    assert len(trials) == 1
    assert result["intent"] == "预约安装"
    assert (
        result["target_known"] == result["target_errors"] == result["target_fixed"] == 1
    )
    assert result["trial"]["fixed"] == 1 and result["trial"]["regressed"] == 0
    assert result["rules"][6]["intent"] == "预约安装"
    global_result = ok(client.get(url))
    assert global_result["trial"]["fixed"] == 4
    assert len(trials) == 2


def test_target_rejects_no_labels_no_collision_or_any_new_mistake(setup):
    _, client, contract, base = setup
    url = base + "/intents/suggest"

    def denied(intent, reason):
        result = client.get(url, params={"intent": intent})
        assert result.status_code == 409 and reason in result.json()["detail"]

    denied("仓库补货", "未配置")
    denied("预约安装", "人工标注")
    conflict(client, contract, "correct", "安装洗衣机", "预约安装")
    denied("预约安装", "没有错判")
    conflict(client, contract, "no-match", "没赶上", "预约安装")
    denied("预约安装", "命中冲突")
    conflict(client, contract, "unrelated", "报修进度", "故障报修")
    denied("预约安装", "命中冲突")
    conflict(client, contract, "misses", "质保安装", "预约安装", count=3)
    conflict(client, contract, "guard", "质保安装", "保修咨询")
    denied("预约安装", "新增错判")
    assert ok(client.get(url))["trial"]["fixed"] == 1


def test_keyword_transfer_is_a_safe_fallback_and_never_copies_caller_words(setup):
    _, client, contract, base = setup
    url = base + "/intents"
    conflict(client, contract, "needed", "预约安装后咨询质保需要带小票吗", "预约安装")
    conflict(client, contract, "protected", "安装后如何保修", "保修咨询")
    result = ok(client.get(url + "/suggest", params={"intent": "预约安装"}))
    assert result["target_fixed"] == 1 and not result["trial"]["regressed"]
    assert all(x in result["summary"] for x in ("保修咨询", "预约安装", "质保"))
    rules = {r["intent"]: r["keywords"] for r in result["rules"]}
    assert rules["保修咨询"] == ["保修"] and "质保" in rules["预约安装"]
    assert "小票" not in str(result["rules"])
    ok(client.post(url + "/publish", json=proposal_from_suggestion(result)))
    assert ok(client.get(url))["score"]["correct"] == 2


def test_fix_evidence_is_not_limited_to_fifty_or_compressed_customer_turns(setup):
    app, client, contract, base = setup
    raw = call(
        client,
        contract,
        "more-than-fifty",
        segments=[
            speech(0, 20, "您好", "agent"),
            *[speech(i * 50, i * 50 + 40, "查一下报修进度") for i in range(1, 55)],
        ],
    )
    body = edit(client, raw)
    for item in body["segments"][1:-1]:
        item["intent"] = "故障报修"
    # The last customer turn has no human decision, even though its label changes.
    save(client, raw, body)
    second = call(client, contract, "latest-in-scope")
    other = project(
        client, "其他项目", operation="second-contract", contract_no="VC-other"
    )
    call(client, other, "later-out-of-scope")
    url = base + "/intents"
    result = ok(client.get(url + "/suggest", params={"intent": "故障报修"}))
    assert result["target_fixed"] == 53 and len(result["trial"]["changes"]) == 50
    payload = proposal_from_suggestion(result)
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_intent_fixes").fetchone()[0] == 0
    for _ in range(2):
        assert ok(client.post(url + "/publish", json=payload)) == {"revision": 1}
    with app.state.connect() as db:
        cutoff = db.execute(
            "SELECT sequence FROM voice_calls WHERE tenant='jc' AND id=?",
            (second["id"],),
        ).fetchone()[0]
        fixes = db.execute("""SELECT tenant,project_id,contract_version,rule_version,intent,call_id,label_revision,turn,cutoff
                             FROM voice_intent_fixes ORDER BY turn""").fetchall()
        assert [tuple(r) for r in fixes] == [
            ("jc", contract["project_id"], 1, 1, "故障报修", raw["id"], 1, turn, cutoff)
            for turn in range(2, 55)
        ]


def test_conflict_index_follows_human_edits_then_publication_and_skips_primary_matches(
    setup,
):
    from fdg.core import load
    from fdg.voice_quality import RULES, alternative_intents

    app, client, contract, base = setup
    raw = call(
        client,
        contract,
        "alternatives",
        segments=[
            speech(0, 80, "投诉报修进度"),
            speech(100, 150, "要退款吗", "agent"),
            speech(200, 250, "报修"),
        ],
    )
    assert alternative_intents(raw["segments"], RULES) == ["进度查询"]

    def indexed():
        with app.state.connect() as db:
            row = db.execute(
                """SELECT rule_version,revision,alternatives FROM voice_alternatives
                           WHERE tenant='jc' AND call_id=?""",
                (raw["id"],),
            ).fetchone()
            return row[0], row[1], load(row[2])

    assert indexed() == (0, 0, ["进度查询"])
    body = edit(client, raw)
    body["segments"][0].update(text="投诉进", intent="进度查询")
    body["segments"][1].update(text="度", speaker="customer")
    body["segments"][2].update(text="嗯", related_turns=[1], intent="进度查询")
    assert alternative_intents(body["segments"], RULES) == ["进度查询"]
    save(client, raw, body)
    assert indexed() == (0, 1, ["进度查询"])
    url = base + "/intents"
    result = ok(client.get(url + "/suggest", params={"intent": "进度查询"}))
    assert result["target_fixed"] == 2
    ok(client.post(url + "/publish", json=proposal_from_suggestion(result)))
    assert indexed() == (1, 1, ["投诉"])
    assert ok(client.get(path(raw) + "/quality"))["turns"][1]["inherited"] == 1
    body = edit(client, raw)
    body["segments"][2]["text"] = "我要投诉"
    save(client, raw, body)
    assert indexed() == (1, 2, [])


def test_hidden_evidence_and_other_workspaces_cannot_seed_target_suggestions(setup):
    app, client, contract, base = setup
    raw = conflict(client, contract, "held-conflict", "报修进度", "故障报修")
    url = base + "/intents"
    params = {"intent": "故障报修"}
    result = ok(client.get(url + "/suggest", params=params))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (raw["sample_id"],),
        )
    denied = client.get(url + "/suggest", params=params)
    assert denied.status_code == 409 and "人工标注" in denied.text
    assert raw["id"] not in denied.text
    assert (
        client.post(url + "/publish", json=proposal_from_suggestion(result)).status_code
        == 409
    )
    assert (
        client_for(app, "expert1").get(url + "/suggest", params=params).status_code
        == 403
    )
    assert (
        client_for(app, "fde", "hl").get(url + "/suggest", params=params).status_code
        == 404
    )
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_intent_fixes").fetchone()[0] == 0


def test_demotion_can_preserve_an_intervening_correct_rule(setup):
    _, client, contract, base = setup
    conflict(client, contract, "missed", "我要投诉退款", "退费退款")
    conflict(client, contract, "protected-intermediate", "我要转人工处理退款", "转人工")
    # Putting refunds first would damage the second decision. Demoting the
    # complaints rule past refunds leaves the intervening rule in first place.
    suggestion = ok(
        client.get(base + "/intents/suggest", params={"intent": "退费退款"})
    )
    assert [r["intent"] for r in suggestion["rules"][:3]] == [
        "转人工",
        "退费退款",
        "投诉",
    ]
    assert suggestion["target_fixed"] == 1 and suggestion["trial"]["regressed"] == 0


def test_full_replay_veto_and_atomic_fix_log(setup, monkeypatch):
    from fdg import voice_quality

    app, client, contract, base = setup
    conflict(client, contract, "correct-winner", "质保安装", "保修咨询")
    raw = conflict(client, contract, "incorrect-winner", "报修进度", "故障报修")
    url = base + "/intents"
    result = ok(client.get(url + "/suggest", params={"intent": "故障报修"}))
    payload = proposal_from_suggestion(result)

    # Even a bad search proposal must pass a complete independent replay.
    def bad_search(db, params, rules, intent):
        invalid = deepcopy(result["rules"])
        invalid[-2:] = reversed(invalid[-2:])
        return invalid, "bad candidate", 1, 1

    with monkeypatch.context() as patch:
        patch.setattr(voice_quality, "_search", bad_search)
        denied = client.get(url + "/suggest", params={"intent": "故障报修"})
        assert denied.status_code == 409 and "完整回放" in denied.text

    def fail_audit(*args):
        raise RuntimeError("journal unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(voice_quality, "audit", fail_audit)
        with pytest.raises(RuntimeError, match="journal unavailable"):
            client.post(url + "/publish", json=payload)
    assert ok(client.get(url))["revision"] == 0
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_intent_fixes").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT rule_version FROM voice_alternatives WHERE tenant='jc' AND call_id=?",
                (raw["id"],),
            ).fetchone()[0]
            == 0
        )
    assert ok(client.post(url + "/publish", json=payload)) == {"revision": 1}
    # Simulate pre-migration history with no recorded proof. Retrying an old
    # publication must not fabricate an evidence set from the current labels.
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM voice_intent_fixes WHERE tenant='jc'")
    assert ok(client.post(url + "/publish", json=payload)) == {"revision": 1}
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_intent_fixes").fetchone()[0] == 0
