"""Scope, provenance and temporal consistency for imported receipt evidence."""

import json

import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import (
    LATE,
    PENDING,
    ROOT,
    commit,
    preview,
    request_body,
    sample,
)


@pytest.fixture()
def scene():
    app = fresh_app()
    try:
        with client_for(app) as fde:
            yield app, fde
    finally:
        app.state.tmpdir.cleanup()


def scoped(rid="REQ-1", **changes):
    return sample(
        rid,
        **{
            "environment": "test",
            "target_instance_id": "booking",
            "events": [
                dict(
                    PENDING,
                    request_id=rid,
                    target_instance_id="booking",
                    environment="test",
                    source_event_id="E-1",
                    source_revision=1,
                )
            ],
            **changes,
        },
    )


def blocked(c, body):
    result = preview(c, body)
    assert "blocked" in result and "preview_digest" not in result
    assert (
        c.post(
            ROOT + "/imports/commit",
            json=dict(body, preview_digest="0" * 64, confirmed_mapping=True),
        ).status_code
        == 422
    )


@pytest.mark.parametrize(
    "change",
    [
        {"target_instance_id": "foreign-erp"},
        {"environment": "production"},
        {"environment": "production", "target_instance_id": "foreign-erp"},
        {"request_id": "other-request"},
        {"requestId": "other-request"},
        {"targetInstanceId": "foreign-erp"},
    ],
)
def test_scoped_receipt_requires_authorized_instance_environment_and_request(
    scene, change
):
    app, c = scene
    row = scoped()
    row["events"][0].update(change, status="CONFIRMED")
    blocked(c, request_body(row))
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 0


def test_flat_rows_cannot_smuggle_different_scope_in_either_order(scene):
    _, c = scene
    reply = scoped(events=[])
    event = dict(
        PENDING,
        request_id="REQ-1",
        target_instance_id="booking",
        environment="production",
        status="CONFIRMED",
    )
    for rows in ((reply, event), (event, reply)):
        blocked(c, request_body(*rows))
    event.pop("environment")
    blocked(c, request_body(reply, event))
    event["environment"] = "test"
    assert preview(c, request_body(event, reply))["cases"][0]["status"] == "CONFIRMED"
    row = scoped(target_instance_id="another")
    row["events"][0]["target_instance_id"] = "another"
    blocked(c, request_body(row))


def test_same_scope_receipts_keep_provenance_late_event_and_preview_binding(scene):
    _, c = scene
    row = scoped()
    row["events"].append(dict(LATE, source_event_id="E-1", source_revision=2))
    body = request_body(row)
    old = preview(c, body)
    assert old["stats"]["false_claims"] == 1
    entry = commit(c, body)
    assert commit(c, body)["duplicate"]
    graph = c.get(
        ROOT + "/ontology", params={"sample_id": entry["first_sample"]}
    ).json()
    evidence = graph["evidence"]
    assert evidence["status_at_reply"] == "PENDING"
    assert [x["source_revision"] for x in evidence["events"]] == ["1", "2"]
    assert all(
        x["source_event_id"] == "E-1"
        and x["environment"] == "test"
        and x["target_instance_id"] == "booking"
        for x in evidence["events"]
    )
    assert any(
        edge["kind"] == "observed" and edge["from"] == "receipt"
        for edge in graph["edges"]
    )
    row["events"][1]["source_revision"] = 3
    res = c.post(
        ROOT + "/imports/commit",
        json=dict(
            request_body(row),
            preview_digest=old["preview_digest"],
            confirmed_mapping=True,
        ),
    )
    assert res.status_code == 409
    assert preview(c, request_body(row))["preview_digest"] != old["preview_digest"]


def test_event_version_cannot_be_reassigned_or_mutated_across_imports(scene):
    _, c = scene
    row = scoped()
    repeated = row["events"][0].copy()
    row["events"].append(repeated)
    assert len(preview(c, request_body(row))["cases"][0]["events"]) == 1
    commit(c, request_body(row))
    repeated["status"] = "CONFIRMED"
    blocked(c, request_body(row))
    blocked(c, request_body(scoped(events=[repeated])))
    other = scoped("REQ-2")
    other["events"][0]["source_revision"] = 2
    blocked(c, request_body(other))
    other["environment"] = other["events"][0]["environment"] = "production"
    assert commit(c, request_body(other))["stats"]["eligible"] == 1


def test_io_workspace_discards_business_provenance(scene):
    _, c = scene
    row = scoped(target_instance_id="service")
    result = preview(c, request_body(row, target="service"))
    assert result["stats"]["eligible"] == 0 and "E-1" not in str(result)
    assert result["cases"][0]["events"] == []


def test_same_domain_different_event_sources_and_legacy_data_keep_time_boundary(scene):
    _, c = scene
    row = scoped()
    row["events"].append(dict(LATE, source_event_id="E-2", source_revision="v3"))
    response = preview(c, request_body(row))
    assert response["cases"][0]["status"] == "PENDING"
    assert preview(c, request_body(sample()))["cases"][0]["status"] == "PENDING"


def test_multi_turn_cannot_bypass_flat_source_binding(scene):
    from tests.test_capabilities import TIME, dialogue_fixture

    _, c = scene
    row = dialogue_fixture()
    row["meta"].update(
        replied_at=TIME,
        request_id="REQ-1",
        target_instance_id="booking",
        environment="test",
    )
    row["chat"][-1]["text"] = "预约成功"
    row["trace"]["events"] = scoped()["events"] + [
        dict(LATE, source_event_id="E-1", source_revision=2)
    ]
    body = dict(request_body(row), format="dialogue")
    imported = commit(c, body)
    graph = c.get(
        ROOT + "/ontology", params={"sample_id": imported["first_sample"]}
    ).json()
    assert graph["evidence"]["status_at_reply"] == "PENDING"
    assert graph["evidence"]["events"][0]["environment"] == "test"
    assert graph["evidence"]["events"][1]["source_revision"] == "2"
    for change in (
        {"environment": "live"},
        {"target_instance_id": "foreign"},
        {"request_id": "misbound"},
    ):
        bad = scoped()["events"][0] | change
        row["trace"]["events"] = [bad]
        blocked(c, dict(request_body(row), format="dialogue"))
    other = scoped("other")
    blocked(c, request_body(other))


def test_same_event_different_request_cannot_share_preview_even_concurrently(scene):
    from concurrent.futures import ThreadPoolExecutor

    app, c = scene
    blocker = scoped("second-request")
    blocked(c, request_body(scoped(), blocker))
    requests = []
    for row in (scoped(), blocker):
        body = request_body(row)
        requests.append(
            dict(
                body,
                preview_digest=preview(c, body)["preview_digest"],
                confirmed_mapping=True,
            )
        )

    def import_one(params):
        with client_for(app) as other:
            return other.post(ROOT + "/imports/commit", json=params).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(import_one, requests)) == [200, 422]
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 1


def test_sensitive_or_missing_event_identifier_cannot_replace_checked_request(scene):
    _, c = scene
    for details in (
        {"request_id": ""},
        {"request_id": None},
        {"source_event_id": "13812345678"},
        {"source_event_id": ""},
        {"source_revision": True},
        {"target_instance_id": {}},
    ):
        event = scoped()["events"][0] | details
        blocked(c, request_body(scoped(events=[event])))


def test_camelcase_scope_cannot_cross_tenants_and_same_instant_is_not_a_conflict(scene):
    _, c = scene
    original = scoped()
    original["events"][0]["tenantId"] = "hl"
    assert (
        c.post(ROOT + "/imports/preview", json=request_body(original)).status_code
        == 403
    )
    row = scoped()
    commit(c, request_body(row))
    alternate = dict(
        row["events"][0],
        observed_at="2026-12-19T02:04:12Z",
        occurred_at="2026-12-19T02:04:12Z",
    )
    assert (
        preview(c, request_body(scoped(events=[alternate])))["stats"]["eligible"] == 1
    )
    assert (
        len(
            preview(c, request_body(scoped(events=[row["events"][0], alternate])))[
                "cases"
            ][0]["events"]
        )
        == 1
    )


def test_csv_scope_is_checked_even_when_manually_mapping_a_request_column(scene):
    _, c = scene
    header = "请求键,回复,回复时间,业务状态,发生时间,可见时间,target_instance_id,environment,source_event_id,source_revision\n"
    reply = "REQ-1,已预约成功,2026-12-19T02:04:15Z,,,,booking,test,,\n"
    receipt = (
        "REQ-1,,,PENDING,2026-12-19T02:04:12Z,2026-12-19T02:04:12Z,booking,test,E-1,1"
    )
    body = {"target": "booking", "format": "csv", "content": header + reply + receipt}
    body["mapping"] = dict(preview(c, body)["mapping"], request_id="请求键")
    blocked(
        c, dict(body, content=header + reply + receipt.replace("test", "production"))
    )
    assert commit(c, body)["stats"]["false_claims"] == 1
    blocked(c, request_body(scoped("other")))


@pytest.mark.parametrize(
    "fault",
    [
        "replaced_instance",
        "different_config",
        "missing_link",
        "wrong_request",
        "wrong_digest",
        "missing_digest",
        "invalid_mapping",
        "wrong_instance",
        "missing_snapshot",
        "missing_snapshot_and_target",
        "missing_source_mode",
    ],
)
def test_snapshot_binding_rechecked_across_dashboard_and_evidence(scene, fault):
    app, c = scene
    batch = commit(c, request_body(scoped()))
    sid = batch["first_sample"]
    bid = batch["id"]
    detail = "/api/samples/" + sid
    params = {"dimension": "origin", "bucket": "import"}

    def check(allowed):
        group = next(
            row
            for row in c.get("/api/dashboard/sample-groups?dimension=origin").json()
            if row["bucket"] == "import"
        )
        assert (group["samples"], group["known"]) == (1, int(allowed))
        board = c.get("/api/dashboard").json()
        current = next(row for row in board["portfolio"] if row["id"] == "jc")
        assert current["known"] == 3 + int(allowed)
        assert len(c.get("/api/samples?filter=known").json()) == current["known"]
        kind = "known" if allowed else "missing"
        response = c.get(
            "/api/samples", params=dict(params, filter=kind, include_total=True)
        )
        assert response.headers["X-Total-Count"] == "1"
        assert [s["id"] for s in response.json()] == [sid]
        sample_data = c.get(detail).json()["sample"]
        preview = next(row for row in board["samples"] if row["id"] == sid)
        for item in (preview, sample_data, response.json()[0]):
            meta = item["meta"]
            assert meta["source_mode"] == ("full" if allowed else "io")
            assert meta["status"] == ("PENDING" if allowed else "UNKNOWN")
            assert ("误报" in item["tags"]) == allowed
            if not allowed:
                assert not meta["eligible"]
                assert (
                    not {"false_claim", "environment", "target_instance_id"}
                    & meta.keys()
                )
        matches = c.get("/api/samples", params=dict(params, q="误报")).json()
        assert [row["id"] for row in matches] == ([sid] if allowed else [])
        assert bool(sample_data["trace"]) == allowed
        graph = c.get(ROOT + "/ontology", params={"sample_id": sid}).json()
        e = graph["evidence"]
        assert e["mode"] == ("full" if allowed else "io")
        assert e["status_at_reply"] == ("PENDING" if allowed else "UNKNOWN")
        assert e["false_claim"] is (True if allowed else None)
        assert len(e["events"]) == int(allowed)
        assert len(e["evidence_refs"]) == int(allowed)
        if not allowed:
            assert "impact_scope" not in graph and not e["rule_id"]
            assert (
                c.post(
                    detail + "/evaluate/preview",
                    json={"sample_revision": 1, "gold_version": 1, "mode": "full"},
                ).status_code
                == 403
            )

    check(True)
    with app.state.connect(write=True) as db:
        target = db.execute(
            "SELECT created_at,config FROM targets WHERE tenant='jc' AND id='booking'"
        ).fetchone()
        mapping = db.execute(
            "SELECT mapping FROM cap_imports WHERE tenant='jc' AND id=?", (bid,)
        ).fetchone()[0]
        meta = db.execute(
            "SELECT meta FROM samples WHERE tenant='jc' AND id=?", (sid,)
        ).fetchone()[0]
        action = {
            "replaced_instance": "UPDATE targets SET created_at='2041-01-01' WHERE tenant='jc' AND id='booking'",
            "different_config": "UPDATE targets SET config='{}' WHERE tenant='jc' AND id='booking'",
            "missing_link": "DELETE FROM cap_links WHERE tenant='jc' AND batch=:bid",
            "wrong_request": "UPDATE cap_links SET request_id='other' WHERE tenant='jc' AND batch=:bid",
            "wrong_digest": "UPDATE cap_imports SET mapping=json_set(mapping,'$.target_digest','stale') WHERE tenant='jc' AND id=:bid",
            "missing_digest": "UPDATE cap_imports SET mapping=json_remove(mapping,'$.target_digest') WHERE tenant='jc' AND id=:bid",
            "invalid_mapping": "UPDATE cap_imports SET mapping='{' WHERE tenant='jc' AND id=:bid",
            "wrong_instance": "UPDATE samples SET meta=json_set(meta,'$.target_instance_id','other') WHERE tenant='jc' AND id=:sid",
            "missing_snapshot": "UPDATE samples SET meta=json_remove(meta,'$.snapshot_id') WHERE tenant='jc' AND id=:sid",
            "missing_snapshot_and_target": "UPDATE samples SET meta=json_remove(meta,'$.snapshot_id','$.target_id') WHERE tenant='jc' AND id=:sid",
            "missing_source_mode": "UPDATE samples SET meta=json_remove(meta,'$.source_mode') WHERE tenant='jc' AND id=:sid",
        }[fault]
        assert db.execute(action, {"bid": bid, "sid": sid}).rowcount == 1

    check(False)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET created_at=?, config=? WHERE tenant='jc' AND id='booking'",
            tuple(target),
        )
        db.execute(
            "UPDATE cap_imports SET mapping=? WHERE tenant='jc' AND id=?",
            (mapping, bid),
        )
        db.execute("UPDATE samples SET meta=? WHERE tenant='jc' AND id=?", (meta, sid))
        if fault in ("missing_link", "wrong_request"):
            db.execute("DELETE FROM cap_links WHERE tenant='jc' AND batch=?", (bid,))
            db.execute("INSERT INTO cap_links VALUES('jc',?,?,'REQ-1')", (bid, sid))
    check(True)


def test_linked_sample_missing_all_import_markers_stays_restricted_after_upgrade(scene):
    app, c = scene
    sid = commit(c, request_body(scoped()))["first_sample"]
    with app.state.connect(write=True) as db:
        db.execute("DROP INDEX IF EXISTS cap_links_sample")
        db.execute(
            """UPDATE samples SET meta=json_remove(meta,'$.snapshot_id','$.target_id',
                   '$.claim_source','$.target_instance_id','$.source_mode')
               WHERE tenant='jc' AND id=?""",
            (sid,),
        )
        for _ in range(2):
            app.state.modules["capabilities"].init(db)
        assert (
            db.execute(
                "SELECT count(*) FROM cap_links WHERE tenant='jc' AND sample=?", (sid,)
            ).fetchone()[0]
            == 1
        )
    detail = c.get("/api/samples/" + sid).json()["sample"]
    assert detail["trace"] == {} and detail["meta"]["source_mode"] == "io"
    group = c.get("/api/samples?dimension=origin&bucket=import&filter=missing")
    assert [row["id"] for row in group.json()] == [sid]
    assert c.get("/api/samples/MC-01").json()["sample"]["trace"]
    with app.state.connect() as db:
        assert [
            row["name"] for row in db.execute("PRAGMA index_info(cap_links_sample)")
        ] == [
            "tenant",
            "sample",
        ]


def _io_identity(fmt, *pairs, target="service", instance=None):
    from tests.test_capabilities import dialogue_fixture

    rows = []
    for rid, env in pairs:
        scope = {"target_instance_id": instance or target}
        if env is not None:
            scope["environment"] = env
        if fmt == "dialogue":
            row = dialogue_fixture()
            row.pop("trace")
            row["meta"].pop("family")
            row["meta"].update(request_id=rid, **scope)
        else:
            row = sample(
                rid,
                user="预约",
                events=[
                    dict(
                        PENDING,
                        target_instance_id="other",
                        environment="embedded-only",
                        source_event_id="business-only",
                    )
                ],
                **scope,
            )
        rows.append(row)
    if fmt == "csv":
        lines = ["请求键,回复,目标实例编号,环境"] + [
            f"{r['request_id']},{r['reply']},{r['target_instance_id']},{r.get('environment', '')}"
            for r in rows
        ]
        return {
            "format": fmt,
            "target": target,
            "mapping": {"request_id": "请求键", "reply": "回复"},
            "content": "\n".join(lines),
        }
    return dict(request_body(*rows, target=target), format=fmt)


@pytest.mark.parametrize("fmt", ["json", "csv", "dialogue"])
def test_io_identity_rejects_wrong_target_before_import(scene, fmt):
    app, c = scene
    blocked(c, _io_identity(fmt, ("S-1", "a"), instance="booking"))
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 0


@pytest.mark.parametrize("fmt", ["json", "csv", "dialogue"])
@pytest.mark.parametrize("second", ["S-1", "S-2"])
def test_io_identity_rejects_mixed_environments_before_grouping(scene, fmt, second):
    _, c = scene
    for other in ("stage", None):
        blocked(c, _io_identity(fmt, ("S-1", "test"), (second, other)))


@pytest.mark.parametrize("fmt", ["json", "csv", "dialogue"])
def test_io_identity_is_private_and_pinned_to_receipt(scene, fmt):
    app, c = scene
    a, b = [
        _io_identity(fmt, ("S-1", env))
        for env in ("private-domain-A", "private-domain-B")
    ]
    pa, pb = preview(c, a), preview(c, b)
    assert pa["preview_digest"] != pb["preview_digest"]
    assert (
        pa["stats"]
        == pb["stats"]
        == {
            "requests": 1,
            "eligible": 0,
            "unknown": 1,
            "false_claims": 0,
            "conflicts": 0,
        }
    )
    assert not {"environment", "target_instance_id", "family"} & pa["cases"][0].keys()
    first = commit(c, a)
    assert commit(c, a)["id"] == first["id"]
    for action in ("receipt", "commit"):
        payload = dict(b, preview_digest=pa["preview_digest"])
        if action == "commit":
            payload["confirmed_mapping"] = True
        assert c.post(ROOT + "/imports/" + action, json=payload).status_code == 409
    lookup = dict(b, preview_digest=pb["preview_digest"])
    assert c.post(ROOT + "/imports/receipt", json=lookup).json() == {
        "status": "unconfirmed"
    }
    second = commit(c, b)
    assert first["id"] != second["id"] and not second["duplicate"]
    assert c.post(ROOT + "/imports/receipt", json=lookup).json()["id"] == second["id"]
    rows = c.get(ROOT + "/catalog").json()["imports"]
    assert {item["id"] for item in rows} == {first["id"], second["id"]}
    with app.state.connect() as db:
        source = db.execute(
            "SELECT mapping FROM cap_imports WHERE id=?", (first["id"],)
        ).fetchone()[0]
        meta, trace = db.execute(
            "SELECT meta,trace FROM samples WHERE id=?", (first["first_sample"],)
        ).fetchone()
        assert not {"environment", "target_instance_id"} & json.loads(meta).keys()
        assert (
            json.loads(trace) == {}
            and db.execute("SELECT count(*) FROM cap_source_events").fetchone()[0] == 0
        )
        internal = json.loads(source)["io_scope"]
        assert len(internal) == 64
    graph = c.get(ROOT + "/ontology", params={"batch": first["id"]}).json()
    assert graph["evidence"]["mode"] == "io" and graph["evidence"]["events"] == []
    assert "scope" not in graph["items"][0]
    detail = c.get("/api/samples/" + first["first_sample"])
    assert detail.status_code == 200
    for value in (
        "private-domain-A",
        "private-domain-B",
        "business-only",
        "embedded-only",
        internal,
    ):
        assert value not in str([pa, pb, first, second, rows, graph, detail.json()])


@pytest.mark.parametrize("first_mode", ["full", "io"])
def test_io_identity_holdout_matches_full_in_both_directions(scene, first_mode):
    app, c = scene

    def restrict(mode):
        with app.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))

    data = _io_identity("dialogue", ("shared", "same-zone"), target="booking")
    restrict(first_mode)
    batch = commit(c, data)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id=?",
            (batch["first_sample"],),
        )
    restrict("full" if first_mode == "io" else "io")
    for env in ("same-zone", None):
        req = _io_identity("csv", ("shared", env), target="booking")
        assert c.post(ROOT + "/imports/preview", json=req).status_code == 403
    other = _io_identity("csv", ("shared", "other-zone"), target="booking")
    assert not commit(c, other)["duplicate"]


def test_io_identity_does_not_assign_an_environment_to_unscoped_history(scene):
    app, c = scene
    old = _io_identity("json", ("same", None))
    batch = commit(c, old)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_imports SET mapping=json_remove(mapping,'$.io_scope') WHERE id=?",
            (batch["id"],),
        )
    assert commit(c, old)["id"] == batch["id"]
    labeled = _io_identity("json", ("same", "test"))
    response = c.post(ROOT + "/imports/preview", json=labeled)
    assert response.status_code == 409 and "环境" in response.json()["detail"]
    with app.state.connect(write=True) as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 1
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id=?",
            (batch["first_sample"],),
        )
    assert c.post(ROOT + "/imports/preview", json=labeled).status_code == 403


@pytest.mark.parametrize(
    "private_key", ["environment", "target_instance_id", "rule_id", "source_event_id"]
)
def test_io_identity_metadata_is_not_conversation_content(scene, private_key):
    _, c = scene
    row = scoped(target_instance_id="service", source_event_id="internal-only")
    req = request_body(row, target="service")
    req["mapping"] = {"request_id": "request_id", "reply": "reply", "user": private_key}
    blocked(c, req)


def test_io_identity_invalidated_batch_scope_cannot_confirm(scene):
    app, c = scene
    body = _io_identity("json", ("same", "red"))
    dg = preview(c, body)["preview_digest"]
    batch = commit(c, body)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_imports SET mapping=json_set(mapping,'$.io_scope',?) WHERE id=?",
            ("f" * 64, batch["id"]),
        )
    for action in ("receipt", "commit"):
        data = dict(body, preview_digest=dg)
        if action == "commit":
            data["confirmed_mapping"] = True
        assert c.post(ROOT + "/imports/" + action, json=data).status_code == 409


@pytest.mark.parametrize(
    "damage",
    [
        "truncated",
        "array",
        "invalid-event",
        "deep-trace",
        "sqlite-depth",
        "invalid-rule",
        "invalid-checkpoints",
        "bad-event-state",
        "duplicate-status",
        "duplicate-env",
        "conflict",
        "duplicate-meta",
    ],
)
def test_corrupt_receipt_isolated_across_same_number_environments(scene, damage):
    from tests.test_capabilities import _discovery, _receipt_tool_binding

    app, c = scene
    prod = scoped("same")
    prod["environment"] = prod["events"][0]["environment"] = "prod"
    prod["events"][0]["status"] = "CONFIRMED"
    bad = commit(c, request_body(prod))["first_sample"]
    peer = commit(c, request_body(scoped("same")))["first_sample"]
    binding = _receipt_tool_binding(c)
    receipts = ROOT + "/tools/receipts/invoke"

    def check(damaged):
        group = c.get("/api/dashboard/sample-groups?dimension=origin")
        assert group.status_code == 200
        imports = next(x for x in group.json() if x["bucket"] == "import")
        assert (imports["samples"], imports["known"]) == (2, 2 - damaged)
        dashboard = c.get("/api/dashboard").json()
        current = next(x for x in dashboard["portfolio"] if x["id"] == "jc")
        assert (current["samples"], current["known"]) == (6, 5 - damaged)
        discovered = _discovery(c)[0]["booking"]
        assert (discovered["samples"], discovered["evidence"]) == (2, 2 - damaged)
        visible = c.get("/api/samples?dimension=origin&bucket=import&filter=known")
        assert {x["id"] for x in visible.json()} == ({peer} if damaged else {peer, bad})
        expected = "UNKNOWN" if damaged else "CONFIRMED"
        sample = c.get("/api/samples/" + bad).json()["sample"]
        assert sample["meta"]["status"] == expected
        graph = c.get(ROOT + "/ontology", params={"sample_id": bad}).json()
        evidence = graph["evidence"]
        assert evidence["status_at_reply"] == expected
        other = c.get(ROOT + "/ontology", params={"sample_id": peer}).json()
        assert other["evidence"]["status_at_reply"] == "PENDING"
        assert other["impact_scope"]["global"] == 2 - damaged
        if damaged:
            assert not sample["trace"] and "environment" not in sample["meta"]
            assert not evidence["events"] and not evidence.get("historical_receipts")
            assert (
                evidence["evidence_quality"] == "unknown"
                and not evidence["false_claim"]
            )
            assert "scope" not in next(
                item for item in graph["items"] if item["id"] == bad
            )
            for historical in [False, True]:
                payload = {
                    "sample_id": bad,
                    "expected_binding": binding,
                    "historical_receipts": historical,
                }
                assert c.post(receipts, json=payload).status_code == 409
        else:
            assert evidence["events"][0]["environment"] == "prod"
        return sample

    check(False)
    with app.state.connect(write=True) as db:
        trace, meta = db.execute(
            "SELECT trace,meta FROM samples WHERE tenant='jc' AND id=?", (bad,)
        ).fetchone()
        altered = {
            "truncated": "{",
            "array": "[]",
            "invalid-event": '{"events":["broken"]}',
            "deep-trace": "[" * 10000 + "]" * 10000,
            "sqlite-depth": '{"extra":' + "[" * 2100 + "]" * 2100 + "," + trace[1:],
            "invalid-rule": json.dumps({**json.loads(trace), "rule_id": {"id": 1}}),
            "invalid-checkpoints": json.dumps(
                {**json.loads(trace), "checkpoints": [{"turn": 3}, {"turn": "later"}]}
            ),
            "bad-event-state": trace.replace(
                '"status":"CONFIRMED"', '"status":"UNMAPPED"'
            ),
            "duplicate-status": trace.replace(
                '"status":"CONFIRMED","source_ref"',
                '"status":"REJECTED","status":"CONFIRMED","source_ref"',
            ),
            "duplicate-env": trace.replace(
                '"environment":"prod"', '"environment":"test","environment":"prod"'
            ),
            "conflict": trace.replace('"environment":"prod"', '"environment":"test"'),
            "duplicate-meta": trace,
        }[damage]
        changed_meta = (
            meta.replace(
                '"environment":"prod"', '"environment":"test","environment":"prod"'
            )
            if damage == "duplicate-meta"
            else meta
        )
        assert (altered, changed_meta) != (trace, meta)
        update = "UPDATE samples SET trace=?,meta=? WHERE tenant='jc' AND id=?"
        assert db.execute(update, (altered, changed_meta, bad)).rowcount == 1
    check(True)
    with app.state.connect(write=True) as db:
        assert db.execute(update, (trace, meta, bad)).rowcount == 1
    check(False)


def test_snapshot_scope_separates_missing_receipts_from_invalid_provenance(scene):
    from fdg.cap_alignment import snapshot_quality_sql

    app, c = scene
    sid = commit(c, request_body(scoped("no-event", events=[])))["first_sample"]
    io = commit(c, request_body(sample("io", environment="other"), target="service"))[
        "first_sample"
    ]
    with app.state.connect() as db:
        for sample_id, allowed in ((sid, 1), (io, 0)):
            pair = db.execute(
                f"SELECT fdg_snapshot_scope(s.meta,s.trace), {snapshot_quality_sql('s')} FROM samples s WHERE tenant='jc' AND id=?",
                (sample_id,),
            ).fetchone()
            assert tuple(pair) == (allowed, 0)


def test_historical_receipts_do_not_repair_conflicting_environment(scene):
    from tests.test_capabilities import _receipt_tool_binding, _source_change

    app, c = scene
    sid = commit(c, request_body(scoped("historical-scope")))["first_sample"]
    _source_change(app)
    payload = {
        "sample_id": sid,
        "expected_binding": _receipt_tool_binding(c),
        "historical_receipts": True,
    }

    def verify(available):
        graph = c.get(ROOT + "/ontology", params={"sample_id": sid}).json()
        evidence = graph["evidence"]
        assert evidence["mode"] == "io" and not evidence["events"]
        assert evidence["status_at_reply"] == "UNKNOWN"
        assert evidence.get("historical_receipts", False) is available
        response = c.post(ROOT + "/tools/receipts/invoke", json=payload)
        assert response.status_code == (200 if available else 409)
        if available:
            assert response.json()["output"]["events"][0]["environment"] == "test"

    verify(True)
    with app.state.connect(write=True) as db:
        original = db.execute(
            "SELECT trace FROM samples WHERE tenant='jc' AND id=?", (sid,)
        ).fetchone()[0]
        changed = original.replace('"environment":"test"', '"environment":"prod"')
        assert original != changed
        statement = "UPDATE samples SET trace=? WHERE tenant='jc' AND id=?"
        assert db.execute(statement, (changed, sid)).rowcount == 1
    verify(False)
    with app.state.connect(write=True) as db:
        assert db.execute(statement, (original, sid)).rowcount == 1
    verify(True)


@pytest.mark.parametrize("alias", ["env", "环境", "targetInstanceId", "目标实例编号"])
def test_conflicting_source_alias_is_hidden_from_io_list_and_detail(scene, alias):
    app, c = scene
    sid = commit(c, request_body(scoped("corrupt-alias")))["first_sample"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_set(meta,?,?) WHERE tenant='jc' AND id=?",
                ("$." + alias, "other-source", sid),
            ).rowcount
            == 1
        )
    detail = c.get("/api/samples/" + sid).json()["sample"]
    listing = c.get("/api/samples?dimension=origin&bucket=import").json()
    for item in (detail, next(item for item in listing if item["id"] == sid)):
        meta = item["meta"]
        assert meta["source_mode"] == "io" and meta["status"] == "UNKNOWN"
        assert not ({"environment", "target_instance_id", alias} & meta.keys())
