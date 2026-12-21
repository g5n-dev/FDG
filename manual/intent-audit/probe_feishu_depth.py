"""Enterprise Feishu feasibility study. Run with Python -B from the FDG checkout.

All identities and tenants are fixtures. FDG receives authenticated, in-process
HTTP calls. The only external protocol is intercepted by httpx.MockTransport.
There is no credential input, network transport, or production dispatch option.
"""

import json
import os
import sys
from collections import Counter
from pathlib import Path
from uuid import NAMESPACE_URL, uuid5

import httpx

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    for key in tuple(os.environ):
        if key.startswith("FDG_"):
            del os.environ[key]

from fdg.core import connect, membership, now
from fdg.reviews import tasks
from tests.support import client_for, fresh_app
from tests.test_cross_flow import evaluate
from tests.test_reviews import ROOT, first_task, invitation, ok, publish, sheet

CHANNEL = ("jc", "cli_fixture", "tenant_fixture")
MEMBERS = {(*CHANNEL, f"expert{i}"): f"ou_fixture_{i}" for i in range(1, 7)}
MESSAGE_API = "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id"
CARD = {
    "schema": "2.0",
    "config": {"enable_forward": False},
    "header": {"title": {"tag": "plain_text", "content": "独立评审待办"}},
    "body": {
        "elements": [
            {
                "tag": "markdown",
                "content": "请登录工作台核对当前待办。\n[打开我的任务](https://fdg.example.invalid/#tasks)",
            }
        ]
    },
}


def current(fde):
    return ok(fde.get(ROOT + "/campaigns"))["items"]


def _bound_expert(channel, recipient):
    matches = [
        k[-1] for k, v in MEMBERS.items() if k[:-1] == channel and v == recipient
    ]
    return matches[0] if len(matches) == 1 else None


def inquiry(
    app,
    seen,
    *,
    channel=CHANNEL,
    recipient="ou_fixture_1",
    chat="p2p",
    action="我的任务",
    message="om_in_1",
):
    """Rehearse a read-only command AFTER hypothetical SDK authentication.

    The test login substitutes for an authorized FDG user session in the fixture.
    No API accepts these fields as identity. Return only a count after checking
    each current invitation, including source visibility and expiry.
    """
    if not app.state.testing:
        raise ValueError("飞书问询演练仅允许测试实例。")
    if (
        channel != CHANNEL
        or chat != "p2p"
        or action != "我的任务"
        or not isinstance(message, str)
        or not message.strip()
    ):
        return "ignored"
    expert = _bound_expert(channel, recipient)
    if expert is None:
        return "unbound"
    key = (*channel, message)
    with app.state.connect() as db:
        path = Path(db.execute("PRAGMA database_list").fetchone()["file"])
    # The fixture ledger shares the lifetime of this disposable test database.
    # Use a separate SQLite writer so the simulated login can update its session.
    with connect(
        path.with_name(path.name + ".feishu-mock.sqlite3"), write=True
    ) as ledger:
        with app.state.connect() as db:
            member = membership(db, expert, channel[0])
            if not member or member["role"] != "expert":
                return "unbound"
        ledger.execute("""CREATE TABLE IF NOT EXISTS seen (
            workspace TEXT, app TEXT, tenant TEXT, message TEXT,
            PRIMARY KEY (workspace, app, tenant, message))""")
        if ledger.execute(
            "SELECT 1 FROM seen WHERE workspace=? AND app=? AND tenant=? AND message=?",
            key,
        ).fetchone():
            return "duplicate"
        waiting = _current_invitations(app, expert, channel[0])
        # Recheck the current assignment, not just its count. A replacement
        # with the same number of questions is still a different invitation.
        with app.state.connect() as db:
            member = membership(db, expert, channel[0])
            if not member or member["role"] != "expert":
                return "unbound"
            current = {
                row["token"]
                for row in tasks(dict(member), db)["items"]
                if row["status"] in ("invited", "started")
            }
            # A contact sync may replace the workspace binding while the
            # original expert's task list is still unchanged.
            recipient_expert = _bound_expert(channel, recipient)
            if recipient_expert is None:
                return "unbound"
            if recipient_expert != expert or current != waiting:
                return "changed"
            ledger.execute("INSERT INTO seen VALUES(?,?,?,?)", key)
    seen.add(key)
    return len(waiting)


def _current_invitations(app, expert_id, tenant):
    with client_for(app, expert_id, tenant) as expert:
        user = ok(expert.get("/api/session"))["user"]
        assert (user["tenant"], user["role"], user["id"]) == (
            tenant,
            "expert",
            expert_id,
        )
        waiting = set()
        for task in ok(expert.get(ROOT + "/tasks"))["items"]:
            if task["status"] in ("invited", "started"):
                status = expert.get(invitation(task) + "/status")
                if status.status_code in (404, 409):
                    continue
                if ok(status)["status"] in ("invited", "started"):
                    waiting.add(task["token"])
        return waiting


def prepare(fde, channel, bindings):
    """Rehearse the caller's own invitations with a tenant-wide conflict check."""
    user = ok(fde.get("/api/session"))["user"]
    if user["role"] != "fde" or channel[0] != user["tenant"] or channel != CHANNEL:
        return [], "unbound_workspace"
    recipients = Counter(v for k, v in bindings.items() if k[:-1] == channel and v)
    state = "ready"
    rows = []
    for c in current(fde):
        # Submitted packets remain effective after the deadline for reporting.
        # They cannot conflict with a new invitation once collection has closed.
        if c["revoked_at"] or c["expires_at"] <= now():
            continue
        waiting = [p for p in c["packets"] if p["status"] in ("invited", "started")]
        if not c["effective_packets"]:
            continue
        if type(c.get("delivery_conflict")) is not bool:
            return [], "eligibility_unknown"
        if c["delivery_conflict"]:
            return [], "conflicting_campaigns"
        for packet in waiting:
            recipient = bindings.get((*channel, packet["expert"]))
            if not recipient:
                if state == "ready":
                    state = "unbound_expert"
                continue
            if recipients[recipient] != 1:
                state = "ambiguous_identity"
                continue
            ident = json.dumps(
                [*channel, c["id"], packet["id"], recipient, "invitation"]
            )
            rows.append(
                {
                    "receive_id": recipient,
                    "msg_type": "interactive",
                    "content": json.dumps(CARD, ensure_ascii=False),
                    "uuid": str(uuid5(NAMESPACE_URL, ident)),
                }
            )
    return rows, state


def mock_attempt(fde, channel, bindings, packet, transport):
    """Re-read eligibility on every attempt. A lost reply leaves delivery unknown."""
    if type(transport) is not httpx.MockTransport:
        raise ValueError("Only a local MockTransport is allowed")
    current_packets, _ = prepare(fde, channel, bindings)
    if packet not in current_packets:
        return "inactive"
    try:
        with httpx.Client(transport=transport, trust_env=False) as mock:
            response = mock.post(
                MESSAGE_API,
                json=packet,
                headers={"Authorization": "Bearer fixture-only"},
            )
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError):
        return "unknown"
    if response.status_code != 200:
        return "unknown"
    try:
        body = response.json()
    except ValueError:
        return "unknown"
    if not isinstance(body, dict) or type(body.get("code")) is not int:
        return "unknown"
    if body["code"] != 0:
        return "rejected"
    data = body.get("data")
    message = data.get("message_id") if isinstance(data, dict) else None
    return "accepted" if isinstance(message, str) and message.strip() else "unknown"


def dry_run(fde):
    packets, state = prepare(fde, CHANNEL, MEMBERS)
    assert state == "ready" and len(packets) == 2
    assert prepare(fde, CHANNEL, MEMBERS)[0] == packets
    accepted = {}

    def endpoint(request):
        assert request.method == "POST" and str(request.url) == MESSAGE_API
        assert request.headers["Authorization"] == "Bearer fixture-only"
        body = json.loads(request.content)
        assert set(body) == {"receive_id", "content", "msg_type", "uuid"}
        assert body["msg_type"] == "interactive" and json.loads(body["content"]) == CARD
        assert body["receive_id"] in MEMBERS.values()
        assert len(body["uuid"]) <= 50
        message = accepted.setdefault(body["uuid"], f"om_fixture_{len(accepted)}")
        return httpx.Response(200, json={"code": 0, "data": {"message_id": message}})

    results = [
        mock_attempt(fde, CHANNEL, MEMBERS, packet, httpx.MockTransport(endpoint))
        for packet in packets + packets
    ]
    assert set(results) <= {"accepted", "inactive"}
    assert len(accepted) == 2 and len({p["receive_id"] for p in packets}) == 2
    assert current(fde)[0]["received"] == 0
    return {
        "simulated_attempts": results.count("accepted"),
        "distinct_mock_messages": len(accepted),
        "submitted_after_message": 0,
        "card": CARD,
        "proof_limit": "模拟端按 uuid 去重，仅核对请求构造、重试键及 FDG 状态。未验证平台渲染、凭证、送达或持久化去重。",
    }


def collect(app, fde, campaign, day):
    from probe_optimization_depth import automatic

    for p in campaign["packets"]:
        expert = client_for(app, p["expert"])
        inbox = ok(expert.get(ROOT + "/tasks"))["items"]
        assert len(inbox) == 1 and inbox[0]["token"] == p["token"]
        path = invitation(inbox[0])
        doc = ok(expert.post(path + "/claim"))
        body = sheet(doc, day)
        first = ok(expert.post(path + "/submit", json=body))
        assert first["receipt"] and first == ok(
            expert.post(path + "/submit", json=body)
        )
    result = current(fde)[0]
    assert result["received"] == result["required"] == 2
    assert prepare(fde, CHANNEL, MEMBERS) == ([], "ready")
    owner = client_for(app, "owner")
    item = first_task(owner)
    freeze = ok(
        owner.post(
            ROOT + "/items/" + item["id"] + "/decision", json={"action": "freeze"}
        )
    )
    assert freeze["state"] == "frozen"
    report = evaluate(fde, 2)["report"]
    run = automatic(app, fde, ["MC-01", "MC-02", "MC-03"], "dry_run_gold_version_2")
    bound = ok(
        fde.post(
            "/api/optimization/automated-runs",
            json={
                "operation": "dry-run-date-binding",
                "plan": {
                    "sample_ids": ["MC-01", "MC-02", "MC-03"],
                    "objective": "dialogue.date",
                },
                "auto_gate": True,
            },
        )
    )
    points = [
        x
        for x in bound.get("objective_checks", [])
        if x["field"] == "日期" and x["sample_id"] == "MC-01"
    ]
    return {
        "date_route": {
            "field": bound["field"],
            "state": bound["state"],
            "gate": bool(bound.get("gate")),
            "used": bound["used"],
            "date_checks": [x["result"] for x in points],
            "turns": [x["turn"] for x in points],
            "gold_versions": sorted({x["gold_version"] for x in points}),
            "queued": bool(bound.get("automation")),
            "has_plan": bool(bound.get("plan_digest")),
        },
        "submitted": result["received"],
        "required": result["required"],
        "new_reminders_after_submission": 0,
        "gold_version": report["gold"],
        "gold_date": day,
        "date_evaluation": [c["result"] for c in report["checks"]],
        "policy_field": run["field"],
        "snapshot": run["snapshot_digest"],
        "winner": run["winner"]["digest"],
        "gate": run["gate"]["passed"],
        "policy_pending": run["intent_check"].get("pending"),
        "state": run["state"],
    }


def check_delivery(app, fde):
    c = publish(fde)
    path = ROOT + "/campaigns/" + c["id"] + "/actions"
    collision = dict(MEMBERS)
    collision[(*CHANNEL, "expert2")] = collision[(*CHANNEL, "expert1")]
    reasons = {
        "foreign_tenant": prepare(client_for(app, "fde", "hl"), CHANNEL, MEMBERS)[1],
        "different_app": prepare(fde, ("jc", "cli_other", CHANNEL[2]), MEMBERS)[1],
        "unmapped": prepare(fde, CHANNEL, {})[1],
        "two_experts_one_recipient": prepare(fde, CHANNEL, collision)[1],
    }
    assert list(reasons.values()) == [
        "unbound_workspace",
        "unbound_workspace",
        "unbound_expert",
        "ambiguous_identity",
    ]
    for p in c["packets"]:
        ok(fde.post(path, json={"action": "revoke", "packet": p["id"]}))
        old = client_for(app, p["expert"]).get(invitation(p) + "/status")
        assert old.status_code == 404
    assert prepare(fde, CHANNEL, MEMBERS) == ([], "ready")
    publish(fde, experts=["expert3", "expert4"])
    planned, state = prepare(fde, CHANNEL, MEMBERS)
    assert state == "ready" and {r["receive_id"] for r in planned} == {
        "ou_fixture_3",
        "ou_fixture_4",
    }
    results = [
        fde.post(
            path, json={"action": "reassign", "packet": p["id"], "expert": expert}
        ).status_code
        for p, expert in zip(c["packets"], ("expert5", "expert6"))
    ]
    pending, state = prepare(fde, CHANNEL, MEMBERS)
    if 200 in results:
        assert not pending and state == "conflicting_campaigns"
    else:
        assert state == "ready" and pending == planned
    return {
        "rehearsal_blocks": reasons,
        "after_revoke": 0,
        "after_reissue": len(planned),
        "old_campaign_reassign_http": results,
        "after_conflict": len(pending),
        "current_decision": state,
        "scope": "演练按同租户有效题目检测跨发起人冲突，负责人只看到本人活动的拦截标记。",
    }


def main():
    data = {
        "scope": "合成身份、三个临时库。飞书传输由 MockTransport 截获。无真实外发和业务变更。"
    }
    variants = []
    for day in ("周日", "周六", None):
        app = fresh_app()
        try:
            fde = client_for(app)
            if day is None:
                data["identity_and_assignment"] = check_delivery(app, fde)
                continue
            c = publish(fde)
            if not variants:
                data["notification"] = dry_run(fde)
                assert data["notification"]["simulated_attempts"] == 4
                seen = set()
                data["simulated_private_query"] = {
                    "before_submission": inquiry(app, seen),
                    "duplicate": inquiry(app, seen),
                    "unassigned_expert": inquiry(
                        app, seen, recipient="ou_fixture_4", message="om_in_2"
                    ),
                    "unknown_identity": inquiry(app, seen, recipient="ou_unbound"),
                    "group_message": inquiry(app, seen, chat="group"),
                    "unapproved_action": inquiry(app, seen, action="批准退款"),
                }
                data["delegable_tools"] = [
                    t["id"] for t in ok(fde.get("/api/agent/tools"))["tools"]
                ]
            variants.append(collect(app, fde, c, day))
            if len(variants) == 1:
                query = data["simulated_private_query"]
                query["after_submission"] = inquiry(app, seen, message="om_in_3")
                assert query == {
                    "before_submission": 1,
                    "duplicate": "duplicate",
                    "unassigned_expert": 0,
                    "unknown_identity": "unbound",
                    "group_message": "ignored",
                    "unapproved_action": "ignored",
                    "after_submission": 0,
                }
        finally:
            app.state.tmpdir.cleanup()
    left, right = variants
    data["gold_to_policy"] = {
        "controls_valid": left["date_evaluation"] == ["fail", "fail", "pass"]
        and right["date_evaluation"] == ["pass", "pass", "fail"]
        and all(
            c["gold_version"] == 2 and c["submitted"] == c["required"] == 2
            for c in variants
        ),
        "same_success_policy": left["winner"] == right["winner"],
        "date_handoff_verified": left["snapshot"] != right["snapshot"]
        and all(
            route["date_checks"] == case["date_evaluation"]
            and route["turns"] == [2, 3, 4]
            and route["gold_versions"] == [2]
            and route["field"] == "dialogue.date"
            and route["state"] == "handoff"
            and route["used"] == 0
            and not (route["gate"] or route["queued"] or route["has_plan"])
            for case in variants
            for route in [case["date_route"]]
        ),
        "disconnected": all(
            left[k] == right[k]
            for k in ("snapshot", "winner", "gate", "policy_pending")
        ),
        "cases": variants,
        "limit": "只改合成专家日期判断。日期目标独立逐轮复算并交接，预约成功话术不验证日期，尚不能自动修正日期。两种判断不代表两者都正确。",
    }
    print(json.dumps(data, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
