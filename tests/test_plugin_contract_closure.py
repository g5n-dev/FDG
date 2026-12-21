"""A13. A static description can select a local exercise, never prove a live service."""

import json
import socket
from unittest.mock import patch

import pytest

from fdg.cap_plugins import READ_EVENTS, READ_TURNS
from tests.support import client_for, fresh_app
from tests.test_capabilities import LATE, PENDING, ROOT, commit, request_body, sample
from tests.test_optimization import ok


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        with (
            client_for(app) as c,
            patch.object(
                socket.socket, "connect", side_effect=AssertionError("no network")
            ) as guard,
        ):
            yield app, c
            assert guard.call_count == 0
    finally:
        app.state.tmpdir.cleanup()


def event_schema():
    keys = ["status", "occurred_at", "observed_at"]
    return {
        "type": "array",
        "items": {
            "type": "object",
            "required": keys,
            "properties": {k: {"type": "string"} for k in keys},
        },
    }


def api(name="getBookingEvents", schema=None, method="get", **fields):
    op = {
        "operationId": name,
        "parameters": [{"name": "request_id", "in": "query", "required": True}],
        **fields,
    }
    if schema is not None:
        op["responses"] = {
            "200": {
                "description": "fixture",
                "content": {"application/json": {"schema": schema}},
            }
        }
    return {"openapi": "3.1.0", "paths": {"/fixture": {method: op}}}


def mcp(schema, **annotations):
    return {
        "tools": [
            {
                "name": "read_events",
                "outputSchema": schema,
                "annotations": {"readOnlyHint": True, **annotations},
            }
        ]
    }


def attempt(c, spec, cap=READ_EVENTS, target="booking", name="演练"):
    text = json.dumps(spec)
    d = ok(c.post(ROOT + "/discover", json={"text": text}))
    op = d["operations"][0]
    result = c.post(
        ROOT + "/plugins",
        json={
            "text": text,
            "source_digest": d["digest"],
            "capability": cap,
            "target": target,
            "name": name,
            "revision": "1.0.0",
            "operation": op["operation"],
        },
    )
    return op, result


def enabled(c, spec):
    op, r = attempt(c, spec)
    registered = ok(r)
    ident = registered["id"]
    ok(c.post(ROOT + "/plugins/" + ident + "/status", json={"active": True}))
    return ident


def metadata(c, ident):
    return next(p for p in ok(c.get(ROOT + "/catalog"))["plugins"] if p["id"] == ident)


def invoke(c, ident, sid):
    return c.post(ROOT + "/tools/" + ident + "/invoke", json={"sample_id": sid})


def compose(c, ident):
    return c.post(
        ROOT + "/tools",
        json={"name": "历史核验", "dependencies": ["turns", ident, "alignment"]},
    )


@pytest.mark.parametrize(
    "spec",
    [
        api("getCurrentStatus", {"type": "string"}),
        api("getCurrentStatus"),
        api(schema={"type": "string"}),
        api(schema={"type": "object", "properties": {"status": {"type": "string"}}}),
        api(
            schema={
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {"status": {}, "occurred_at": {}, "observed_at": {}},
                },
            }
        ),
        api(schema={"$ref": "https://example.invalid/history"}),
        api(schema=event_schema(), method="head"),
        api(schema=event_schema(), method="post"),
        api(schema=event_schema(), **{"x-side-effects": "write"}),
        api("submitOrderEvents"),
        api(responses={"204": {"description": "empty"}}),
        mcp({"type": "string"}),
        mcp(event_schema(), destructiveHint=True),
        mcp(event_schema(), readOnlyHint=False),
        {
            "swagger": "2.0",
            "paths": {
                "/status": {
                    "get": {
                        "operationId": "getOrderEvents",
                        "responses": {"200": {"schema": {"type": "string"}}},
                    }
                }
            },
        },
    ],
)
def test_current_state_or_effects_cannot_masquerade_as_event_history(workspace, spec):
    _, c = workspace
    op, r = attempt(c, spec)
    assert r.status_code == 422 and op["binding"] == "blocked" and op["reason"]
    assert not any(
        x["origin"] in {"OpenAPI", "MCP"}
        for x in ok(c.get(ROOT + "/catalog"))["plugins"]
    )


@pytest.mark.parametrize(
    "spec",
    [
        api(schema=event_schema()),
        api(),
        mcp(event_schema()),
        {
            "kind": "PluginManifest",
            "protocol": "fdg/0.1",
            "provides": [
                {
                    "operation": "localEvents",
                    "capability": READ_EVENTS,
                    "input": "booking_request_ref@1",
                    "output": "booking_event_log@1",
                    "effects": "external_read",
                }
            ],
        },
    ],
)
def test_snapshot_only_contract_preserves_asof_and_missing_recordings(workspace, spec):
    app, c = workspace
    op, r = attempt(c, spec)
    info = ok(r)
    assert op["binding"] == "snapshot_only" and "快照" in op["reason"]
    assert info["mode"] == "snapshot_only" and info["external_verified"] is False
    ident = info["id"]
    assert not metadata(c, ident)["ready"]
    ok(c.post(ROOT + "/plugins/" + ident + "/status", json={"active": True}))
    combined = ok(compose(c, ident))["id"]
    for tid in (ident, combined):
        item = metadata(c, tid)
        assert (
            item["ready"]
            and item["mode"] == "snapshot_only"
            and not item["external_verified"]
        )
    for idx, (events, status) in enumerate(
        [
            ([LATE, PENDING], "PENDING"),
            ([LATE], "UNKNOWN"),
            ([], "UNKNOWN"),
            ([PENDING, dict(PENDING, status="CONFIRMED")], "UNKNOWN"),
        ]
    ):
        sid = commit(c, request_body(sample("S-" + str(idx), events=events)))[
            "first_sample"
        ]
        for tid in (ident, combined):
            receipt = ok(invoke(c, tid, sid))
            assert (
                receipt["mode"] == "snapshot_only"
                and receipt["external_calls"] == 0
                and not receipt["external_verified"]
            )
            assert receipt["recording"] == ("present" if events else "missing")
            assert len(receipt["output"]["events"]) == len(events)
            if tid == combined:
                assert receipt["output"]["status_at_reply"] == status
                if status == "UNKNOWN":
                    assert receipt["output"]["false_claim"] is None
    missing = ok(invoke(c, combined, "MC-01"))
    assert (
        missing["recording"] == "missing"
        and missing["output"]["status_at_reply"] == "UNKNOWN"
    )
    assert invoke(client_for(app, tenant="hl"), ident, "MC-01").status_code == 404


@pytest.mark.parametrize(
    "drift", ["preupgrade", "version", "capability", "target", "manifest", "builtin"]
)
def test_changed_or_legacy_bindings_are_not_ready_and_cannot_be_replayed(
    workspace, drift
):
    app, c = workspace
    ident = enabled(c, api(schema=event_schema()))
    group = ok(compose(c, ident))["id"]
    with app.state.connect(write=True) as db:
        if drift == "preupgrade":
            db.execute(
                "UPDATE cap_registry SET manifest=? WHERE tenant='jc' AND id=?",
                (
                    json.dumps(
                        {
                            "replay": "snapshot_only",
                            "adapter": "snapshot",
                            "effects": "read",
                            "operation": "getCurrentStatus",
                            "dependencies": [],
                        }
                    ),
                    ident,
                ),
            )
        elif drift == "manifest":
            db.execute(
                "UPDATE cap_registry SET manifest=json_set(manifest,'$.operation','other') WHERE tenant='jc' AND id=?",
                (ident,),
            )
        elif drift == "builtin":
            db.execute(
                "UPDATE cap_registry SET revision='2.0.0' WHERE tenant='jc' AND id='turns'"
            )
        else:
            field, value = {
                "version": ("revision", "2.0.0"),
                "target": ("target", "service"),
                "capability": ("capability", READ_TURNS),
            }[drift]
            db.execute(
                f"UPDATE cap_registry SET {field}=? WHERE tenant='jc' AND id=?",
                (value, ident),
            )
    assert not metadata(c, group)["ready"]
    assert invoke(c, group, "MC-01").status_code == 409
    if drift != "builtin":
        assert not metadata(c, ident)["ready"]
        assert invoke(c, ident, "MC-01").status_code == 409
        path = ROOT + "/plugins/" + ident + "/status"
        ok(c.post(path, json={"active": False}))
        assert c.post(path, json={"active": True}).status_code == 409


def test_unrelated_and_malformed_response_variants_do_not_upgrade_binding(workspace):
    _, c = workspace
    doc = api(schema=event_schema())
    doc["paths"]["/fixture"]["get"]["responses"]["202"] = {"description": "accepted"}
    op, result = attempt(c, doc)
    assert result.status_code == 422 and op["binding"] == "blocked"
    doc = api("getTurns", schema={"type": "integer"})
    op, result = attempt(c, doc, READ_TURNS, "service")
    assert result.status_code == 422 and op["binding"] == "blocked"


def test_activation_state_matches_catalog_even_with_disabled_dependencies(workspace):
    app, c = workspace
    _, response = attempt(c, api())
    ident = ok(response)["id"]
    tool = metadata(c, ident)
    assert (
        tool["can_enable"] and not tool["ready"] and tool["binding"] == "snapshot_only"
    )
    ok(c.post(ROOT + "/plugins/" + ident + "/status", json={"active": True}))
    group = ok(compose(c, ident))["id"]
    for current in (group, ident):
        ok(c.post(ROOT + "/plugins/" + current + "/status", json={"active": False}))
    assert not metadata(c, group)["can_enable"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_registry SET manifest=json_remove(manifest,'$.binding') WHERE tenant='jc' AND id=?",
            (ident,),
        )
    tool = metadata(c, ident)
    assert not tool["can_enable"] and tool["binding"] == "blocked"


@pytest.mark.parametrize("table", ["tenants", "targets"])
def test_downgrade_removes_private_batch_stats_but_keeps_conversation_imports(
    workspace, table
):
    app, c = workspace
    full = commit(c, request_body(sample("PREVIOUS")))
    io = commit(c, request_body(sample("CONVERSATION"), target="service"))
    assert full["stats"]["false_claims"] == 1
    with app.state.connect(write=True) as db:
        if table == "tenants":
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
        else:
            db.execute(
                "UPDATE targets SET mode='io' WHERE id='booking' AND tenant='jc'"
            )
    imports = ok(c.get(ROOT + "/catalog"))["imports"]
    assert [x["id"] for x in imports] == [io["id"]]
    assert full["id"] not in str(imports)


def test_target_rebinding_invalidates_direct_plugin_and_composite_before_reuse(
    workspace,
):
    app, c = workspace
    ident = enabled(c, api(schema=event_schema()))
    group = ok(compose(c, ident))["id"]
    sid = commit(c, request_body(sample("BEFORE")))["first_sample"]
    assert ok(invoke(c, ident, sid))["recording"] == "present"
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE targets SET config=json_set(config,'$.source','different-source-fixture')
                      WHERE tenant='jc' AND id='booking'""")
    for tool in (ident, group):
        item = metadata(c, tool)
        assert not item["ready"] and not item["can_enable"]
        assert "different-source-fixture" not in str(item)
        assert invoke(c, tool, sid).status_code == 409
    assert (
        c.post(
            ROOT + "/plugins/" + ident + "/status", json={"active": True}
        ).status_code
        == 409
    )


def test_nonmatching_conversation_source_cannot_create_an_unusable_composite(workspace):
    app, c = workspace
    admin = client_for(app, "admin")
    other = ok(
        admin.post(
            "/api/targets", json={"name": "其他会话", "kind": "service", "mode": "io"}
        )
    )["id"]
    _, resp = attempt(c, api("getTurns"), READ_TURNS, other)
    ident = ok(resp)["id"]
    ok(c.post(ROOT + "/plugins/" + ident + "/status", json={"active": True}))
    assert metadata(c, ident)["ready"]
    result = c.post(
        ROOT + "/tools",
        json={"name": "不匹配的组合", "dependencies": [ident, "receipts", "alignment"]},
    )
    assert result.status_code == 409
    assert all(
        x["origin"] != "subflow" for x in ok(c.get(ROOT + "/catalog"))["plugins"]
    )
