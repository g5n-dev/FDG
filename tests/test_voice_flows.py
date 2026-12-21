"""Project-specific intent procedures are independent of recognition and business outcomes."""

from uuid import uuid4
from copy import deepcopy

import pytest

from tests.support import fresh_app, client_for
from tests.test_voice_cycles import ok, project, call


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        c = client_for(app)
        doc = project(c)
        yield app, c, doc, f"/api/voice/projects/{doc['project_id']}/contracts/1/flows"
    finally:
        app.state.tmpdir.cleanup()


def node(key, kind, field="", **kwargs):
    return {
        "id": key,
        "kind": kind,
        "title": "核实" + key,
        "owner": "责任队列",
        "field": field,
        "op": "present",
        "value": "",
        "yes": "next",
        "no": "handoff",
        **kwargs,
    }


def flow():
    return {
        "name": "现场流程",
        "trigger": "confirmed",
        "steps": [
            node("ask", "collect", "请求编号"),
            node(
                "check",
                "condition",
                "当前状态",
                op="equals",
                value="满足",
                yes="act",
                no="route",
            ),
            node("act", "action", "办理记录", yes="verify"),
            node("route", "handoff", owner="独立复核组"),
            node("verify", "receipt", "业务回执", yes="done"),
        ],
    }


def request(intent="自定义售后", previous=0, definition=None):
    return {
        "intent": intent,
        "previous": previous,
        "operation": str(uuid4()),
        "definition": definition or flow(),
    }


def test_partial_configuration_versioned_activation_and_pause(setup):
    app, c, doc, url = setup
    empty = ok(c.get(url))
    assert len(empty["intents"]) == 8 and not empty["items"]
    draft = request(definition={"name": "", "steps": [], "trigger": "confirmed"})
    first = ok(c.post(url + "/draft", json=draft))
    assert first["revision"] == 1 and first["issues"] and not first["active_version"]
    assert ok(c.post(url + "/draft", json=draft)) == first
    assert c.post(url + "/draft", json={**draft, "intent": "另一个"}).status_code == 409
    assert c.post(url + "/publish", json=request()).status_code == 409
    assert (
        c.post(
            url + "/publish", json=request(previous=1, definition=draft["definition"])
        ).status_code
        == 422
    )
    publish = request(previous=1)
    published = ok(c.post(url + "/publish", json=publish))
    assert published == {"revision": 2, "active_version": 1, "issues": []}
    assert ok(c.post(url + "/publish", json=publish)) == published
    assert ok(c.get(url))["items"][0]["active"] == flow()
    next_flow = {
        "name": "后续待定",
        "steps": [node("desk", "handoff")],
        "trigger": "predicted",
    }
    ok(c.post(url + "/draft", json=request(previous=2, definition=next_flow)))
    stored = ok(c.get(url))["items"][0]
    assert stored["active"] == flow() and stored["draft"] == next_flow
    ok(c.post(url + "/publish", json=request(previous=3, definition=next_flow)))
    stored = ok(c.get(url))["items"][0]
    assert stored["draft"] is None and stored["active_version"] == 2
    assert [h["definition"] for h in stored["history"]] == [next_flow, flow()]
    body = {"intent": draft["intent"], "previous": 4, "operation": str(uuid4())}
    paused = ok(c.post(url + "/pause", json=body))
    assert not paused["active_version"] and paused["revision"] == 5
    assert ok(c.post(url + "/pause", json=body)) == paused
    assert ok(c.get(url))["items"][0]["active"] is None
    assert (
        c.post(
            url + "/pause", json={**body, "previous": 5, "operation": str(uuid4())}
        ).status_code
        == 409
    )
    assert ok(c.post(url + "/publish", json=request(previous=5)))["active_version"] == 3


def test_branching_wait_and_receipt_are_configured_and_replay_does_not_write(setup):
    app, c, doc, url = setup
    call(c, doc, "proof")
    report = ok(c.get(url.removesuffix("/flows")))["report"]

    def check(facts):
        return ok(
            c.post(
                url + "/preview",
                json={"intent": "不限业务", "definition": flow(), "facts": facts},
            )
        )["result"]

    assert check({})["at"] == "ask"
    assert check({"请求编号": "001"})["status"] == "waiting"
    routed = check({"请求编号": "001", "当前状态": "未知"})
    assert (
        routed["status"] == "handoff" and routed["trace"][-1]["owner"] == "独立复核组"
    )
    facts = {"请求编号": "001", "当前状态": "满足", "办理记录": "op-id"}
    assert check(facts)["at"] == "verify"
    result = check({**facts, "业务回执": "receipt-id"})
    assert result["status"] == "verified" and [r["id"] for r in result["trace"]] == [
        "ask",
        "check",
        "act",
        "verify",
    ]
    assert ok(c.get(url))["items"] == []
    assert ok(c.get(url.removesuffix("/flows")))["report"] == report


@pytest.mark.parametrize(
    "idx,change",
    [
        (0, {"id": "check"}),
        (0, {"id": "stop"}),
        (1, {"yes": "missing"}),
        (1, {"no": "ask"}),
        (1, {"no": "done"}),
        (1, {"value": ""}),
        (1, {"field": "call.not_a_fact"}),
        (1, {"owner": ""}),
        (1, {"yes": "route"}),
        (2, {"field": "call.receipt"}),
        (2, {"yes": "done"}),
        (4, {"yes": "next"}),
        (4, {"field": "call.external_id"}),
        (4, {"field": "请求编号"}),
        (3, {"title": ""}),
    ],
)
def test_invalid_graph_can_be_drafted_but_not_used(setup, idx, change):
    app, c, doc, url = setup
    body = request()
    body["definition"]["steps"][idx].update(change)
    assert c.post(url + "/publish", json=body).status_code == 422
    assert ok(c.post(url + "/draft", json=body))["issues"]
    result = ok(
        c.post(
            url + "/preview",
            json={"intent": "其他", "definition": body["definition"], "facts": {}},
        )
    )
    assert result["issues"] and result["result"] is None


def test_custom_intent_is_scoped_and_unknown_input_never_passes(setup):
    app, c, doc, url = setup
    d = deepcopy(flow())
    d["steps"] = [
        node(
            "test",
            "condition",
            "call.transferred",
            op="not_equals",
            value="true",
            no="stop",
        ),
        node("last", "receipt", "call.receipt", yes="done"),
    ]
    assert (
        ok(c.post(url + "/publish", json=request("退款审批", definition=d)))[
            "active_version"
        ]
        == 1
    )
    assert (
        ok(c.post(url + "/publish", json=request("保价申请", definition=d)))[
            "active_version"
        ]
        == 1
    )
    for value, status in [("", "waiting"), ("false", "verified"), ("true", "stopped")]:
        r = ok(
            c.post(
                url + "/preview",
                json={
                    "intent": "保价申请",
                    "definition": d,
                    "facts": {"call.transferred": value, "call.receipt": "ref"},
                },
            )
        )
        assert r["result"]["status"] == status
    assert c.post(url + "/publish", json=request("用户13800138000")).status_code == 422
    assert client_for(app, "expert1").get(url).status_code == 403
    assert client_for(app, "fde", "hl").get(url).status_code == 404
    assert c.get(url.replace("/1/flows", "/2/flows")).status_code == 404
    other = client_for(app, "fde", "hl")
    bare = project(other, north_star={"key": "transfer_rate", "threshold": 20})
    limited = f"/api/voice/projects/{bare['project_id']}/contracts/1/flows"
    assert (
        other.post(limited + "/publish", json=request(definition=d)).status_code == 422
    )
    assert ok(other.get(limited))["items"] == []


def test_flow_uuid_digits_do_not_block_draft_or_relax_contact_checks(setup):
    app, c, _, url = setup
    op = "bbf02477-5c3b-4f92-aa01-a13812345678"
    body = dict(request(), operation=op)
    for bad in (
        dict(body, intent="联系方式13812345678"),
        dict(body, operation="op-13812345678"),
        dict(body, definition=dict(flow(), name="联系人13812345678")),
    ):
        assert c.post(url + "/draft", json=bad).status_code == 422
    first = ok(c.post(url + "/draft", json=body))
    assert first["revision"] == 1 and ok(c.post(url + "/draft", json=body)) == first
    assert c.post(url + "/draft", json=dict(body, intent="其他")).status_code == 409
    with app.state.connect() as db:
        keys = db.execute("SELECT operation FROM voice_flow_operations").fetchall()
        assert len(keys) == 1 and "13812345678" not in keys[0][0]
