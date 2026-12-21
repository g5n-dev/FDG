"""Local flow facts are append-only and scoped to the exact evaluated evidence."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project
from tests.test_voice_quality import edit, replay, save, speech

INTENT = "进度查询"


def workflow(trigger="predicted"):
    return {
        "name": "配送进度核实",
        "trigger": trigger,
        "steps": [
            {
                "id": "collect",
                "title": "收集核验意见",
                "kind": "collect",
                "owner": "运营",
                "field": "核验意见",
                "op": "present",
                "value": "",
                "yes": "next",
                "no": "handoff",
            },
            {
                "id": "check",
                "title": "确认结果",
                "kind": "manual",
                "owner": "主管",
                "field": "审批结果",
                "op": "equals",
                "value": "通过",
                "yes": "next",
                "no": "stop",
            },
            {
                "id": "proof",
                "title": "核对回执",
                "kind": "receipt",
                "owner": "业务方",
                "field": "call.receipt",
                "op": "present",
                "value": "",
                "yes": "done",
                "no": "handoff",
            },
        ],
    }


def publish(client, base, definition=None, previous=0, intent=INTENT):
    return ok(
        client.post(
            base + "/publish",
            json={
                "intent": intent,
                "previous": previous,
                "operation": f"flow-publish-{previous}-{intent.encode().hex()}",
                "definition": definition or workflow(),
            },
        )
    )


def work(client, base, intent=INTENT, **params):
    return ok(client.get(base + "/work", params={"intent": intent, **params}))


def fact(step="collect", **updates):
    return {
        "intent": INTENT,
        "active_version": 1,
        "rule_version": 0,
        "revision": 0,
        "step": step,
        "value": "通过",
        "operation": f"local-fact-{step}",
        **updates,
    }


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        client = client_for(app)
        contract = project(client)
        yield app, client, contract, cycles(contract).removesuffix("/cycles") + "/flows"
    finally:
        app.state.tmpdir.cleanup()


def test_predicted_is_only_a_fallback_and_actual_turn_numbers_are_preserved(setup):
    _, client, contract, base = setup
    raw = call(
        client,
        contract,
        "multi",
        segments=[
            speech(0, 200, "您好", "agent"),
            speech(300, 800, "进度如何"),
            speech(900, 1200, "到哪了"),
            speech(1300, 1800, "继续查询"),
            speech(1900, 2300, "进度"),
            speech(2500, 3000, "进度"),
        ],
    )
    assert client.get(base + "/work", params={"intent": INTENT}).status_code == 409
    publish(client, base)
    data = work(client, base)
    assert (
        data["total"] == 1 and data["active_version"] == 1 and data["rule_version"] == 0
    )
    assert data["definition"] == workflow()
    assert data["items"][0]["turns"] == [2, 3, 5, 6]
    labels = edit(client, raw)
    labels["segments"][1]["intent"] = "其他"
    labels["segments"][3]["intent"] = INTENT
    labels["segments"][4]["turn"] = 4
    labels["segments"][5]["turn"] = 5
    save(client, raw, labels)
    item = work(client, base)["items"][0]
    assert item["revision"] == 1 and item["turns"] == [3, 4, 5]
    assert item["facts"] == {} and item["result"]["at"] == "collect"
    publish(client, base, workflow("confirmed"), previous=1)
    data = work(client, base)
    assert data["active_version"] == 2 and data["total"] == 1
    assert data["definition"] == workflow("confirmed")
    assert data["items"][0]["turns"] == [4]
    call(client, contract, "unlabeled")
    assert work(client, base)["total"] == 1


def test_receipt_cannot_be_forged_retry_is_safe_and_raw_call_is_unchanged(setup):
    app, client, contract, base = setup
    raw = call(client, contract, "without-proof", None)
    publish(client, base)
    url = base + "/work/" + raw["id"]
    assert client.post(url, json=fact("check")).status_code == 409
    body = fact(value="已核实 13812345678 test@example.com")
    assert ok(client.post(url, json=body)) == {"saved": True}
    assert ok(client.post(url, json=body)) == {"saved": True}
    assert client.post(url, json={**body, "value": "拒绝"}).status_code == 409
    assert (
        client.post(url, json={**body, "operation": "second-collect"}).status_code
        == 409
    )
    item = work(client, base)["items"][0]
    assert item["result"]["at"] == "check" and list(item["facts"]) == ["核验意见"]
    assert "13812345678" not in str(item) and "test@example.com" not in str(item)
    ok(client.post(url, json=fact("check")))
    item = work(client, base)["items"][0]
    assert item["result"]["status"] != "verified"
    assert client.post(url, json=fact("proof", value="假回执")).status_code == 409
    assert ok(client.get("/api/voice/calls/" + raw["id"])) == raw
    with app.state.connect() as db:
        rows = db.execute(
            "SELECT detail FROM events WHERE action='voice.work.record' AND resource=?",
            (raw["id"],),
        ).fetchall()
        assert len(rows) == 2
        assert all("13812345678" not in r[0] and "通过" not in r[0] for r in rows)


def test_paged_calls_local_advance_and_concurrent_conflicts(setup):
    app, client, contract, base = setup
    publish(client, base)
    raw = [call(client, contract, f"page-{i}") for i in range(4)]
    call(client, contract, "no-match", segments=[speech(0, 500, "报修")])
    first = work(client, base, limit=2)
    second = work(client, base, offset=2, limit=2)
    assert first["total"] == second["total"] == 4
    assert [i["id"] for i in first["items"] + second["items"]] == [
        i["id"] for i in reversed(raw)
    ]
    assert work(client, base, offset=4)["items"] == []
    url = base + "/work/" + raw[-1]["id"]
    other = client_for(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [
            pool.submit(peer.post, url, json=fact(operation=f"concurrent-{i}"))
            for i, peer in enumerate((client, other))
        ]
        assert sorted(f.result().status_code for f in futures) == [200, 409]
    ok(client.post(url, json=fact("check")))
    data = work(client, base)
    assert data["items"][0]["result"]["status"] == "verified"
    assert data["items"][1]["facts"] == {}
    assert "签收单" not in str(data) and "page-3" not in str(data)


@pytest.mark.parametrize("changed", ["label", "flow", "rule", "held"])
def test_evidence_change_blocks_stale_registration_and_receipt_replay(setup, changed):
    app, client, contract, base = setup
    raw = call(client, contract, "change")
    publish(client, base)
    url = base + "/work/" + raw["id"]
    body = fact()
    ok(client.post(url, json=body))
    if changed == "label":
        label = edit(client, raw)
        label["segments"][0]["intent"] = INTENT
        save(client, raw, label)
    elif changed == "flow":
        new = workflow()
        new["name"] = "更新审批路径"
        publish(client, base, new, previous=1)
    elif changed == "rule":
        intents = base.removesuffix("/flows") + "/intents"
        rules = ok(client.get(intents))["rules"]
        rules[0]["keywords"].append("我要留言")
        _, candidate = replay(client, intents, {"previous": 0, "rules": rules})
        ok(client.post(intents + "/publish", json=candidate))
    else:
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
                (raw["sample_id"],),
            )
    expected = 404 if changed == "held" else 409
    assert client.post(url, json=body).status_code == expected
    assert client.post(url, json=fact("check")).status_code == expected
    data = work(client, base)
    if changed == "held":
        assert data["items"] == [] and data["total"] == 0
    else:
        assert data["items"][0]["facts"] == {}
        assert data["items"][0]["result"]["at"] == "collect"


def test_permissions_and_invalid_fact_payloads(setup):
    app, client, contract, base = setup
    raw = call(client, contract, "protected")
    assert client.get(base + "/work", params={"intent": "  "}).status_code == 422
    publish(client, base)
    url = base + "/work/" + raw["id"]
    for peer, status in [
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ]:
        assert peer.get(base + "/work", params={"intent": INTENT}).status_code == status
        assert peer.post(url, json=fact()).status_code == status
    for change in [
        {"value": "  "},
        {"value": "x" * 501},
        {"operation": "tiny"},
        {"revision": False},
        {"field": "call.receipt"},
    ]:
        assert client.post(url, json=fact(**change)).status_code == 422
    assert (
        client.post(url, json=fact(), headers={"X-CSRF-Token": ""}).status_code == 403
    )
    assert (
        client.get(base + "/work", params={"intent": INTENT, "limit": 999}).status_code
        == 422
    )


def receipt_only(custom=True):
    definition = workflow()
    proof = definition["steps"][-1]
    if custom:
        proof["field"] = "外部凭证编号"
    definition["steps"] = [proof]
    return definition


def test_custom_receipt_rejects_placeholders_and_records_provenance_without_changing_outcome(
    setup,
):
    from fdg.core import load

    app, client, contract, base = setup
    raw = call(client, contract, "local-reference", None)
    publish(client, base, receipt_only())
    url = base + "/work/" + raw["id"]
    for value in (
        "无",
        " N/A ",
        "未提供",
        "——",
        "FALSE",
        "0000",
        "通过",
        "13812345678",
        "abc@example.org",
    ):
        assert client.post(url, json=fact("proof", value=value)).status_code == 422
    assert work(client, base)["items"][0]["facts"] == {}
    value = "申请单 REF-0901"
    assert ok(client.post(url, json=fact("proof", value=value))) == {"saved": True}
    result = work(client, base)["items"][0]
    assert result["facts"] == {"外部凭证编号": value}
    assert result["result"]["status"] == "verified"
    assert ok(client.get("/api/voice/calls/" + raw["id"])) == raw
    with app.state.connect() as db:
        journal = load(
            db.execute(
                "SELECT detail FROM events WHERE tenant='jc' AND action='voice.work.record' AND resource=?",
                (raw["id"],),
            ).fetchone()[0]
        )
        assert (
            journal["source"] == "manual_receipt"
            and journal["receipt_source"] == "manual"
        )
        assert value not in str(journal)


def test_only_chat_workspace_cannot_register_an_external_receipt(setup):
    app, _, _, _ = setup
    client = client_for(app, "fde", "hl")
    contract = project(client, north_star={"key": "transfer_rate", "threshold": 10})
    raw = call(client, contract, "no-access", None)
    base = cycles(contract).removesuffix("/cycles") + "/flows"
    publish(client, base, receipt_only())
    assert (
        client.post(
            base + "/work/" + raw["id"], json=fact("proof", value="REF-001")
        ).status_code
        == 403
    )
    item = work(client, base)["items"][0]
    assert item["facts"] == {} and item["result"]["status"] == "waiting"


def test_an_earlier_condition_cannot_supply_a_later_receipt(setup, monkeypatch):
    _, client, contract, base = setup
    raw = call(client, contract, "cannot-bypass", None)
    definition = receipt_only()
    definition["steps"].insert(
        0,
        {
            "id": "check",
            "kind": "condition",
            "owner": "调度",
            "title": "先验条件",
            "field": "外部凭证编号",
            "op": "present",
            "yes": "next",
            "no": "stop",
        },
    )
    response = client.post(
        base + "/publish",
        json={
            "intent": INTENT,
            "previous": 0,
            "operation": "bypass-prevention",
            "definition": definition,
        },
    )
    assert response.status_code == 422 and "回执" in response.text
    # A legacy definition accepted before this validation was introduced
    # must also be rejected by the fact-write boundary itself.
    from fdg.voice_steps import Definition

    monkeypatch.setattr(
        "fdg.voice_work.active_flow",
        lambda *args: (1, Definition.model_validate(definition)),
    )
    assert (
        client.post(
            base + "/work/" + raw["id"], json=fact("check", value="REF-001")
        ).status_code
        == 409
    )
    assert work(client, base)["items"][0]["facts"] == {}


def test_custom_intent_reads_raw_call_fields_without_echoing_them(setup):
    app, client, contract, base = setup
    from fdg.core import load

    intent = "确认上门时间"
    raw = call(client, contract, "biz-998")
    labels = edit(client, raw)
    labels["segments"][0]["intent"] = intent
    save(client, raw, labels)
    doc = workflow("confirmed")
    fields = [
        ("call.resolved", "true"),
        ("call.transferred", "false"),
        ("call.external_id", "biz-998"),
        ("call.risks", "0"),
    ]
    doc["steps"] = [
        *[
            {
                "id": "s" + str(i),
                "kind": "condition",
                "field": key,
                "op": "equals",
                "value": value,
                "owner": "审核",
                "title": "核对事实",
                "yes": "next",
                "no": "stop",
            }
            for i, (key, value) in enumerate(fields)
        ],
        doc["steps"][0],
        doc["steps"][-1],
    ]
    publish(client, base, doc, intent=intent)
    item = work(client, base, intent)["items"][0]
    assert item["result"]["at"] == "collect" and item["turns"] == [1]
    url = base + "/work/" + raw["id"]
    ok(client.post(url, json=fact(intent=intent, revision=1)))
    item = work(client, base, intent)["items"][0]
    assert item["result"]["status"] == "verified"
    assert "biz-998" not in str(item) and "签收单" not in str(item)
    with app.state.connect() as db:
        detail = load(
            db.execute(
                "SELECT detail FROM events WHERE action='voice.work.record' AND resource=?",
                (raw["id"],),
            ).fetchone()[0]
        )
        assert detail["receipt_source"] == "call.receipt"


def test_paused_flow_stops_new_writes_and_old_receipt_replays(setup):
    _, client, contract, base = setup
    raw = call(client, contract, "pause")
    publish(client, base)
    url = base + "/work/" + raw["id"]
    ok(client.post(url, json=fact()))
    ok(
        client.post(
            base + "/pause",
            json={"intent": INTENT, "previous": 1, "operation": "pause-flow-01"},
        )
    )
    assert client.get(base + "/work", params={"intent": INTENT}).status_code == 409
    assert client.post(url, json=fact()).status_code == 409
    assert client.post(url, json=fact("check")).status_code == 409
