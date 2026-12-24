"""Boundary, replay and integrity checks for the capability center."""

import json

import pytest
from fastapi import HTTPException

from fdg.cap_alignment import align, load_rows, suggest
from tests.support import fresh_app, client_for


@pytest.fixture()
def env():
    app = fresh_app()
    return app, client_for(app), client_for(app, tenant="hl")


ROOT = "/api/capabilities"
TIME = "2026-12-19T10:04:15+08:00"
PENDING = {
    "occurred_at": "2026-12-19T10:04:12+08:00",
    "observed_at": "2026-12-19T10:04:12+08:00",
    "status": "PENDING",
}
LATE = {
    "occurred_at": "2026-12-19T02:04:13Z",
    "observed_at": "2026-12-19T02:04:18Z",
    "status": "CONFIRMED",
}


def sample(rid="N-45", **kw):
    return dict(
        {
            "request_id": rid,
            "reply": "已预约成功。",
            "user": "帮我预约 13812345678",
            "replied_at": TIME,
            "rule_id": "rule-private",
            "events": [PENDING, LATE],
        },
        **kw,
    )


def request_body(*cases, target="booking"):
    return {
        "format": "json",
        "content": json.dumps(cases, ensure_ascii=False),
        "target": target,
    }


def preview(c, payload):
    r = c.post(ROOT + "/imports/preview", json=payload)
    assert r.status_code == 200, r.text
    return r.json()


def commit(c, payload):
    p = preview(c, payload)
    assert "blocked" not in p, p
    args = dict(payload, preview_digest=p["preview_digest"], confirmed_mapping=True)
    r = c.post(ROOT + "/imports/commit", json=args)
    assert r.status_code == 200, r.text
    return r.json()


def test_as_of_and_denominators(env):
    app, c, other = env
    b = request_body(
        sample(),
        sample("N-46", events=[LATE]),
        sample("N-47", events=[PENDING, dict(PENDING, status="REJECTED")]),
        sample("N-48", reply="还在等待确认。"),
        sample("N-49", reply="请稍候"),
    )
    p = preview(c, b)
    assert p["stats"] == {
        "requests": 5,
        "eligible": 2,
        "false_claims": 1,
        "unknown": 3,
        "conflicts": 1,
    }
    assert [r["quality"] for r in p["cases"]] == [
        "known",
        "unknown",
        "ambiguous",
        "known",
        "known",
    ]
    assert p["cases"][0]["status"] == "PENDING"
    assert "13812345678" not in str(p)
    r = commit(c, b)
    assert commit(c, b)["duplicate"] is True
    g = c.get(
        ROOT + "/ontology", params={"sample_id": r["first_sample"], "batch": r["id"]}
    ).json()
    assert g["impact"] == 5 and g["evidence"]["status_at_reply"] == "PENDING"
    assert len(g["edges"]) == 5 and len(g["evidence"]["events"]) == 2
    assert (
        other.get(
            ROOT + "/ontology", params={"sample_id": r["first_sample"]}
        ).status_code
        == 404
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cap_links WHERE batch=?", (r["id"],)
            ).fetchone()[0]
            == 5
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='snapshot.import'"
            ).fetchone()[0]
            == 1
        )


def test_dashboard_tracks_receipt_changes_without_reimporting_samples(env):
    app, c, other = env
    event = dict(PENDING, source_event_id="event1", source_revision="rev1")
    batch = commit(c, request_body(sample("rcpt", events=[event])))
    sid = batch["first_sample"]

    def portfolio():
        rows = c.get("/api/dashboard").json()["portfolio"]
        return {r["id"]: (r["samples"], r["known"]) for r in rows}

    def known_ids(client):
        return {r["id"] for r in client.get("/api/samples?filter=known").json()}

    initial = portfolio()
    expected = known_ids(c)
    assert sid in expected and initial["jc"][1] == len(expected)
    assert sid not in known_ids(other)
    hidden = dict(initial, jc=(initial["jc"][0], len(expected) - 1))
    # Each change is committed on a different connection. The sample itself
    # never changes, but its evidence must disappear and return immediately.
    for revoke, restore in (
        (
            "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'",
            "UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'",
        ),
        (
            "UPDATE cap_imports SET target='service' WHERE tenant='jc' AND id=:batch",
            "UPDATE cap_imports SET target='booking' WHERE tenant='jc' AND id=:batch",
        ),
        (
            "DELETE FROM cap_links WHERE tenant='jc' AND batch=:batch AND sample=:sid",
            "INSERT INTO cap_links(tenant,batch,sample,request_id) VALUES('jc',:batch,:sid,'rcpt')",
        ),
        (
            "UPDATE cap_source_events SET tenant='hl' WHERE tenant='jc' AND event_id='event1'",
            "UPDATE cap_source_events SET tenant='jc' WHERE tenant='hl' AND event_id='event1'",
        ),
    ):
        params = {"batch": batch["id"], "sid": sid}
        with app.state.connect(write=True) as db:
            assert db.execute(revoke, params).rowcount == 1
        assert portfolio() == hidden, revoke
        assert known_ids(c) == expected - {sid}
        assert sid not in known_ids(other)
        with app.state.connect(write=True) as db:
            assert db.execute(restore, params).rowcount == 1
        assert portfolio() == initial, restore
        assert known_ids(c) == expected


def test_import_context_changes_rejected(env):
    _, c, _ = env
    args = request_body(sample())
    old = preview(c, args)["preview_digest"]
    changed = dict(
        request_body(sample(reply="处理中")), confirmed_mapping=True, preview_digest=old
    )
    assert c.post(ROOT + "/imports/commit", json=changed).status_code == 409
    assert (
        c.post(
            ROOT + "/imports/commit", json=dict(args, preview_digest=old)
        ).status_code
        == 422
    )
    assert (
        c.post(
            ROOT + "/imports/preview", json=request_body(sample(tenant_id="hl"))
        ).status_code
        == 403
    )
    assert (
        c.post(
            ROOT + "/imports/preview",
            json=request_body(sample(events=[dict(PENDING, tenant="hl")])),
        ).status_code
        == 403
    )
    assert "blocked" in preview(c, request_body(sample(), sample(reply="另一个回复")))
    assert "blocked" in preview(
        c, request_body(sample(events=[dict(PENDING, status="200")]))
    )
    assert "blocked" in preview(c, dict(args, status_map={"200": "CONFIRMED"}))


@pytest.mark.parametrize(
    "text,fmt",
    [
        ('{"id":1,"id":2}', "json"),
        ('[{"score":NaN}]', "json"),
        ("a,b\nc,d,e", "csv"),
        ("a,a\n1,2", "csv"),
        ('{"rows":[]}', "json"),
        ("", "json"),
    ],
)
def test_invalid_files(text, fmt):
    with pytest.raises(HTTPException):
        load_rows(text, fmt)


def test_csv_grouped_repeat_and_manual_mapping():
    text = "编号,回复,回复时间,业务状态,发生时间,可见时间\n"
    text += "A,预约成功,2026-01-01T04:00:00Z,等待确认,2026-01-01T03:59:00Z,2026-01-01T03:59:00Z\n"
    text += "A,预约成功,2026-01-01T04:00:00Z,已确认,2026-01-01T03:59:30Z,2026-01-01T04:01:00Z"
    r, cols = load_rows(text, "csv")
    result = align(r, dict(suggest(cols), request_id="编号"), "jc")
    assert len(result) == 1 and result[0]["status"] == "PENDING"


def test_io_and_role_projection(env):
    app, _, c = env
    b = request_body(sample(), target="service")
    p = preview(c, b)
    assert p["stats"]["eligible"] == 0 and p["cases"][0]["events"] == []
    saved = commit(c, b)
    out = c.get(ROOT + "/ontology", params={"sample_id": saved["first_sample"]}).json()
    assert out["evidence"]["status_at_reply"] == "UNKNOWN"
    assert "rule-private" not in str(out) and "PENDING" not in str(out)
    assert (
        c.post(ROOT + "/imports/preview", json=request_body(sample())).status_code
        == 404
    )
    assert c.get(ROOT + "/catalog").json()["capabilities"].keys() == {
        "conversation.read_turns@1"
    }
    admin, expert = client_for(app, "admin"), client_for(app, "expert1")
    for person in [admin, expert]:
        assert person.post(ROOT + "/imports/preview", json=b).status_code == 403
        assert person.get(ROOT + "/ontology").status_code == 403
    assert expert.get(ROOT + "/models").status_code == 403


def test_discovery_and_reusable_tool(env):
    _, c, other = env
    source = {
        "text": json.dumps(
            {
                "openapi": "3.1.0",
                "paths": {
                    "/orders": {
                        "get": {"operationId": "getOrderEvents"},
                        "post": {"operationId": "placeOrder"},
                    }
                },
            }
        )
    }
    response = c.post(ROOT + "/discover", json=source).json()
    assert response["operations"][0]["capability"] == "booking.read_events@1"
    create = dict(
        source,
        name="回执 API",
        revision="1.0.1",
        operation="placeOrder",
        capability="booking.read_events@1",
        target="booking",
        source_digest=response["digest"],
    )
    assert c.post(ROOT + "/plugins", json=create).status_code == 422
    created = c.post(
        ROOT + "/plugins", json=dict(create, operation="getOrderEvents")
    ).json()
    assert not created["enabled"]
    ident = created["id"]
    args = {"name": "单笔证据", "dependencies": ["turns", ident, "alignment"]}
    assert c.post(ROOT + "/tools", json=args).status_code == 409
    assert (
        c.post(
            ROOT + "/plugins/" + ident + "/status", json={"active": True}
        ).status_code
        == 200
    )
    tid = c.post(ROOT + "/tools", json=args).json()["id"]
    sample_id = commit(c, request_body(sample()))["first_sample"]
    path = ROOT + "/tools/" + tid + "/invoke"
    result = c.post(path, json={"sample_id": sample_id})
    assert result.json()["output"]["status_at_reply"] == "PENDING"
    assert other.post(path, json={"sample_id": "MC-01"}).status_code == 404
    c.post(ROOT + "/plugins/" + ident + "/status", json={"active": False})
    assert c.post(path, json={"sample_id": "MC-01"}).status_code == 409


def test_catalog_import_mcp_invalid_and_holdout(env):
    app, c, _ = env
    mcp = {
        "result": {
            "tools": [{"name": "get_turns", "annotations": {"readOnlyHint": True}}]
        }
    }
    assert (
        c.post(ROOT + "/discover", json={"text": json.dumps(mcp)}).json()["operations"][
            0
        ]["effects"]
        == "read_hint"
    )
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-01' AND tenant='jc'"
        )
    assert (
        c.post(ROOT + "/tools/turns/invoke", json={"sample_id": "MC-01"}).status_code
        == 404
    )
    assert c.get(ROOT + "/ontology?sample_id=MC-01").status_code == 404


def test_plans_reservations_and_tenant_scoping(env):
    _, c, other = env
    params = dict(
        name="请求包",
        model="claim-rules",
        quota=100,
        unit="requests",
        terms_confirmed=True,
    )
    ident = c.post(ROOT + "/models", json=params).json()["id"]
    q = dict(model_id=ident, samples=25, candidates=2, rounds=2, operation_id="op-1")
    one = c.post(ROOT + "/models/reserve", json=q).json()
    assert one["reserved"] == 100 and not one["duplicate"]
    assert c.post(ROOT + "/models/reserve", json=q).json()["duplicate"]
    assert c.post(ROOT + "/models/reserve", json=dict(q, samples=10)).status_code == 409
    assert (
        c.post(ROOT + "/models/reserve", json=dict(q, operation_id="other")).status_code
        == 409
    )
    body = dict(reservation=one["reservation"], actual=79)
    assert other.post(ROOT + "/models/settle", json=body).status_code == 404
    assert c.post(ROOT + "/models/settle", json=body).status_code == 200
    assert c.post(ROOT + "/models/settle", json=body).json()["duplicate"]
    assert (
        c.post(ROOT + "/models/settle", json=dict(body, actual=80)).status_code == 409
    )
    assert (
        c.post(ROOT + "/models/check", json={"model_id": ident}).json()["items"][0][
            "available"
        ]
        == 21
    )
    assert (
        other.post(ROOT + "/models/check", json={"model_id": ident}).status_code == 404
    )


def test_terms_limits_and_local_inference(env):
    _, c, _ = env
    for extra in [
        {"purpose": "interactive"},
        {"terms_confirmed": False},
        {"unit": "tokens", "quota": 5},
    ]:
        plan = dict(
            name="限制示例", model="claim-rules", quota=40, terms_confirmed=True
        )
        ident = c.post(ROOT + "/models", json={**plan, **extra}).json()["id"]
        r = c.post(ROOT + "/models/check", json={"model_id": ident}).json()["items"][0]
        assert r["reasons"] and not r["eligible"]
    q = dict(model_id="local-rules", text="申请正在处理中。", operation_id="x")
    assert c.post(ROOT + "/models/infer", json=q).json()["output"] == "未宣称成功"
    assert c.post(ROOT + "/models/infer", json=q).json()["duplicate"]
    assert (
        c.post(ROOT + "/models/infer", json=dict(q, text="是否预约成功？")).status_code
        == 409
    )


def test_restricted_endpoint_and_ambiguous_response(env, monkeypatch):
    app, c, _ = env
    admin = client_for(app, "admin")
    ep = "http://127.0.0.1:33102/v1/chat/completions"
    plan = dict(
        name="内网",
        model="demo",
        adapter="openai_local",
        endpoint=ep,
        quota=50,
        terms_confirmed=True,
    )
    assert c.post(ROOT + "/models", json=plan).status_code == 403
    monkeypatch.delenv("FDG_MODEL_ENDPOINTS_JC", raising=False)
    assert admin.post(ROOT + "/models", json=plan).status_code == 422
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", ep)
    assert (
        admin.post(ROOT + "/models", json=dict(plan, credential_ref="HOME")).status_code
        == 422
    )
    assert (
        admin.post(
            ROOT + "/models", json=dict(plan, endpoint="http://else.invalid/")
        ).status_code
        == 422
    )
    ident = admin.post(ROOT + "/models", json=plan).json()["id"]

    def test_only(*a, **k):
        raise TimeoutError

    monkeypatch.setattr("fdg.cap_models._local_completion", test_only)
    result = c.post(
        ROOT + "/models/infer", json=dict(model_id=ident, operation_id="q1", text="ok")
    ).json()
    assert result["status"] == "unconfirmed"
    assert (
        c.post(
            ROOT + "/models/settle",
            json=dict(reservation=result["reservation"], actual=0),
        ).status_code
        == 403
    )
    assert (
        admin.post(
            ROOT + "/models/settle",
            json=dict(reservation=result["reservation"], actual=0),
        ).status_code
        == 200
    )


def dialogue_fixture():
    return {
        "id": "D-010",
        "title": "改期",
        "score": 93,
        "uncertainty": 0.71,
        "tags": ["日期", "时刻"],
        "chat": [
            {"turn": 1, "role": "user", "text": "帮我改到周六，13812345678"},
            {"turn": 2, "role": "user", "text": "再延后一天。"},
            {"turn": 2, "role": "assistant", "text": "我核对一下。"},
            {"turn": 3, "role": "assistant", "text": "周六。"},
        ],
        "outputs": ["周六", "周日"],
        "meta": {
            "cutoff": 2,
            "question": "改到哪天？",
            "fields": ["日期"],
            "family": "date1",
            "response_turn": 3,
            "observations": [
                {
                    "turn": 3,
                    "field": "日期",
                    "stage": "回复",
                    "visible": True,
                    "actual": "周六",
                }
            ],
        },
        "trace": {
            "checkpoints": [
                {
                    "turn": 2,
                    "field": "日期",
                    "stage": "存储",
                    "visible": False,
                    "actual": "周六",
                }
            ]
        },
    }


def test_multiturn_roundtrip(env):
    app, c, other = env
    item = dialogue_fixture()
    req = dict(request_body(item), format="dialogue")
    view = preview(c, req)
    assert view["cases"][0]["internal"] == 1 and view["cases"][0]["visible"] == 1
    result = commit(c, req)
    sid = result["first_sample"]
    assert commit(c, req)["duplicate"]
    with app.state.connect() as db:
        db_row = dict(
            db.execute(
                "SELECT * FROM samples WHERE tenant='jc' AND id=?", (sid,)
            ).fetchone()
        )
        assert "13812345678" not in db_row["chat"]
        assert (
            json.loads(db_row["outputs"]) == item["outputs"]
            and json.loads(db_row["tags"]) == item["tags"]
        )
        assert (
            json.loads(db_row["trace"])["checkpoints"] == item["trace"]["checkpoints"]
        )
        meta = json.loads(db_row["meta"])
        assert meta["observations"] == item["meta"]["observations"]
        assert (
            meta["family"] == "date1"
            and meta["cutoff"] == 2
            and meta["response"] == "周六。"
        )
        assert (
            db.execute(
                "SELECT COUNT(*) FROM gold WHERE sample_id=?", (sid,)
            ).fetchone()[0]
            == 0
        )
    req["target"] = "service"
    assert "blocked" in preview(other, req)
    item["trace"] = {}
    req["content"] = json.dumps([item])
    oid = commit(other, req)["first_sample"]
    with app.state.connect() as db:
        trace, meta = db.execute(
            "SELECT trace,meta FROM samples WHERE id=?", (oid,)
        ).fetchone()
        assert json.loads(trace) == {} and json.loads(meta)["status"] == "UNKNOWN"


@pytest.mark.parametrize(
    "problem", ["expected", "gold", "hidden", "duplicate", "cutoff", "answer", "status"]
)
def test_bad_dialogue_does_not_enter_pool(env, problem):
    app, c, _ = env
    item = dialogue_fixture()
    if problem == "expected":
        item["trace"]["checkpoints"][0]["expected"] = "周日"
    if problem == "gold":
        item["meta"]["gold"] = {"日期": "周日"}
    if problem == "hidden":
        item["meta"]["observations"][0]["visible"] = False
    if problem == "duplicate":
        item["meta"]["observations"] *= 2
    if problem == "cutoff":
        item["meta"]["cutoff"] = 5
    if problem == "answer":
        item["outputs"] = ["只有一个输出"]
    if problem == "status":
        item["meta"]["status"] = "CONFIRMED"
    req = dict(request_body(item), format="dialogue")
    assert "blocked" in preview(c, req)
    invalid = c.post(
        ROOT + "/imports/commit",
        json=dict(req, confirmed_mapping=True, preview_digest="F" * 64),
    )
    assert invalid.status_code == 422
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 0


def test_holdout_family_isolation_covers_projection_history_and_impact(env):
    app, c, _ = env
    hidden = commit(c, request_body(sample("H-85")))
    sibling = commit(c, request_body(sample("H-85", user="不同版本")))
    clean = commit(c, request_body(sample("V-85")))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (hidden["first_sample"],),
        )
    for batch in (hidden, sibling):
        sid = batch["first_sample"]
        assert c.get(ROOT + "/ontology", params={"sample_id": sid}).status_code == 404
        assert (
            c.post(ROOT + "/tools/turns/invoke", json={"sample_id": sid}).status_code
            == 404
        )
        assert (
            c.get(ROOT + "/ontology", params={"batch": batch["id"]}).json()["items"]
            == []
        )
    assert c.get(ROOT + "/ontology?q=H-85").json()["items"] == []
    assert (
        c.get(ROOT + "/ontology", params={"sample_id": clean["first_sample"]}).json()[
            "impact"
        ]
        == 1
    )
    assert [r["id"] for r in c.get(ROOT + "/catalog").json()["imports"]] == [
        clean["id"]
    ]
    assert (
        c.post(ROOT + "/imports/preview", json=request_body(sample("H-85"))).status_code
        == 403
    )


def test_reply_points_and_binding_level_io(env):
    _, c, _ = env
    points = c.get(ROOT + "/ontology?sample_id=MC-01").json()["evidence"]
    assert points["reply_turn_id"] == 3
    assert len(points["points"]) == 6 and "expected" not in str(points)
    item = dialogue_fixture()
    item.pop("trace")
    req = dict(request_body(item, target="service"), format="dialogue")
    sid = commit(c, req)["first_sample"]
    graph = c.get(ROOT + "/ontology", params={"sample_id": sid}).json()
    assert graph["evidence"]["mode"] == "io"
    assert graph["evidence"]["points"] == item["meta"]["observations"]
    assert "receipt" not in [n["id"] for n in graph["nodes"]]
    assert (
        c.post(ROOT + "/tools/alignment/invoke", json={"sample_id": sid}).status_code
        == 409
    )


def test_pii_identifier_blocked_and_references_masked(env):
    _, c, _ = env
    assert "blocked" in preview(c, request_body(sample("13812345678")))
    payload = request_body(
        sample(
            "safe-1",
            conversation_id="13812345678",
            rule_id="name@example.org",
            turn_id="13812345678",
        )
    )
    response = preview(c, payload)
    assert "13812345678" not in str(response) and "name@example.org" not in str(
        response
    )


def test_local_fixture_http_metering_and_credential_isolation(env, monkeypatch):
    from http.server import BaseHTTPRequestHandler, HTTPServer
    import threading

    app, c, _ = env
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append((self.path, self.headers.get("Authorization"), request))
            content = "已获取测试回执" if len(seen) == 1 else "fake-key-for-test"
            response = json.dumps(
                {
                    "choices": [{"message": {"content": content}}],
                    "usage": {"total_tokens": 29},
                }
            ).encode()
            self.send_response(200)
            self.send_header("Content-Length", str(len(response)))
            self.end_headers()
            self.wfile.write(response)

        def log_message(self, *args):
            pass

    with HTTPServer(("127.0.0.1", 0), Handler) as srv:
        th = threading.Thread(target=srv.serve_forever, daemon=True)
        th.start()
        try:
            ep = f"http://127.0.0.1:{srv.server_port}/v1/chat/completions"
            monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", ep)
            monkeypatch.setenv("FDG_CRED_JC_FAKE", "fake-key-for-test")
            plan = dict(
                name="受控本机测试",
                model="tester",
                adapter="openai_local",
                endpoint=ep,
                quota=1000,
                unit="tokens",
                terms_confirmed=True,
                credential_ref="FDG_CRED_JC_FAKE",
            )
            model = (
                client_for(app, "admin").post(ROOT + "/models", json=plan).json()["id"]
            )
            args = dict(model_id=model, operation_id="test-1", text="申请 13812345678")
            answer = c.post(ROOT + "/models/infer", json=args).json()
            assert answer["actual"] == 29 and answer["output"] == "已获取测试回执"
            assert c.post(ROOT + "/models/infer", json=args).json()["duplicate"]
            assert len(seen) == 1 and seen[0][:2] == (
                "/v1/chat/completions",
                "Bearer fake-key-for-test",
            )
            assert "13812345678" not in str(seen[0][2])
            bounced = c.post(
                ROOT + "/models/infer", json=dict(args, operation_id="test-2")
            ).json()
            assert bounced[
                "status"
            ] == "unconfirmed" and "fake-key-for-test" not in str(bounced)
            ledger = c.get(ROOT + "/models").json()
            assert ep not in str(ledger) and "FDG_CRED_JC_FAKE" not in str(ledger)
        finally:
            srv.shutdown()
            th.join(timeout=2)


@pytest.mark.parametrize(
    ("unit", "required"), [("tokens", 6000), ("slots", 3), ("cents", 120)]
)
def test_plans_use_distinct_units_and_return_slots(env, unit, required):
    _, c, _ = env
    plan = dict(
        name="配额计算",
        model="claim-rules",
        unit=unit,
        quota=required,
        terms_confirmed=True,
        max_cents_per_call=2,
    )
    ident = c.post(ROOT + "/models", json=plan).json()["id"]
    # ceil(9 / 2) · 2 candidates · 3 rounds · (1 + 1 retry) = 60.
    query = dict(
        model_id=ident,
        samples=9,
        batch_size=2,
        candidates=2,
        rounds=3,
        retries=1,
        parallelism=3,
        input_tokens=80,
        output_tokens=20,
    )
    quote = c.post(ROOT + "/models/check", json=query).json()["items"][0]
    assert quote["eligible"] and quote["calls"] == 60 and quote["required"] == required
    first = c.post(
        ROOT + "/models/reserve", json=dict(query, operation_id="multi-unit")
    ).json()
    assert first["reserved"] == required
    assert c.post(ROOT + "/models/check", json=query).json()["available"] == []
    assert (
        c.post(
            ROOT + "/models/settle",
            json=dict(reservation=first["reservation"], actual=required),
        ).status_code
        == 200
    )
    assert c.post(ROOT + "/models/check", json=query).json()["available"] == (
        [ident] if unit == "slots" else []
    )


def test_fdg_manifest_types_and_scope(env):
    app, c, io = env
    admin = client_for(app, "admin")
    assert (
        c.post(
            ROOT + "/targets", json={"name": "受控实例", "kind": "business"}
        ).status_code
        == 403
    )
    target = admin.post(
        ROOT + "/targets", json={"name": "受控实例", "kind": "business"}
    ).json()["id"]
    item = {
        "operation": "getOrderEvents",
        "capability": "booking.read_events@1",
        "input": "booking_request_ref@1",
        "output": "booking_event_log@1",
        "effects": "read",
    }
    source = {"kind": "PluginManifest", "protocol": "fdg/0.1", "provides": [item]}
    text = json.dumps(source)
    discovered = c.post(ROOT + "/discover", json={"text": text}).json()
    payload = dict(
        name="受控服务",
        revision="1.2.0",
        operation=item["operation"],
        capability=item["capability"],
        target=target,
        text=text,
        source_digest=discovered["digest"],
    )
    assert c.post(ROOT + "/plugins", json=payload).status_code == 200
    assert io.post(ROOT + "/plugins", json=payload).status_code == 404
    item["output"] = "wrong@1"
    payload["text"] = json.dumps(source)
    assert c.post(ROOT + "/plugins", json=payload).status_code == 409
    payload["source_digest"] = c.post(
        ROOT + "/discover", json={"text": payload["text"]}
    ).json()["digest"]
    assert c.post(ROOT + "/plugins", json=payload).status_code == 422


def test_import_receipt_is_read_only_and_bound_to_original_links(env):
    app, client, other = env
    path = ROOT + "/imports/receipt"
    data = request_body(sample("RCPT-42"), sample("RCPT-43"))
    probe = dict(data, preview_digest=preview(client, data)["preview_digest"])
    assert client.post(path, json=probe).json() == {"status": "unconfirmed"}
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 0
    saved = commit(client, data)
    for _ in range(2):
        receipt = client.post(path, json=probe).json()
        assert receipt["status"] == "recorded"
        assert receipt["id"] == saved["id"] and receipt["stats"] == saved["stats"]
    changed = dict(probe, content=request_body(sample("RCPT-43"))["content"])
    assert client.post(path, json=changed).status_code == 409
    assert other.post(path, json=probe).status_code in (403, 404, 409, 422)
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='snapshot.import'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "DELETE FROM cap_links WHERE batch=? AND request_id='RCPT-42'",
                (saved["id"],),
            ).rowcount
            == 1
        )
    assert client.post(path, json=probe).status_code == 409


def _discovery(c):
    response = c.get(ROOT + "/discovery")
    assert response.status_code == 200, response.text
    report = response.json()
    systems = {s["id"]: s for s in report["systems"]}
    assert len(systems) == len(report["systems"])
    return systems, report["unassigned"]


def _coverage(system, part="fields"):
    return {f["key"]: f["count"] for f in system[part]}


def test_system_discovery_is_read_only_and_uses_visible_samples_per_target(env):
    app, c, other = env
    with app.state.connect(write=True) as db:
        # Two full tenants can use the same system ID and business reference.
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
        db.execute(
            """INSERT INTO targets SELECT 'hl',id,'隔离系统',kind,mode,config,created_at
               FROM targets WHERE tenant='jc' AND id='booking'"""
        )
    commit(other, request_body(sample("same-reference")))
    admin = client_for(app, "admin")
    second = admin.post(
        ROOT + "/targets", json={"kind": "business", "name": "售后系统"}
    ).json()["id"]
    original = request_body(
        sample("same-reference", conversation_id="private-session"),
        sample("missing", events=[], rule_id="", replied_at=""),
        sample("late", events=[LATE]),
        sample("ambiguous", events=[PENDING, dict(PENDING, status="REJECTED")]),
    )
    commit(c, original)
    assert commit(c, original)["duplicate"]
    commit(c, request_body(sample("same-reference", events=[]), target=second))
    with app.state.connect() as db:
        writes = db.execute("SELECT count(*) FROM events").fetchone()[0]
        local = db.execute(
            "SELECT count(*) FROM samples WHERE tenant='jc' AND meta ->> '$.target_id' IS NULL"
        ).fetchone()[0]
    systems, unassigned = _discovery(c)
    assert unassigned == local > 0
    assert _discovery(c) == (systems, unassigned)
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == writes
    first = systems["booking"]
    assert first["samples"] == 4 and first["evidence"] == 1
    fields = _coverage(first)
    assert fields["events"] == fields["rule_id"] == fields["replied_at"] == 3
    assert fields["conversation_id"] == fields["status_at_reply"] == 1
    assert fields["request_id"] == 4
    assert _coverage(first, "steps")["receipt"] == 1 and first["gaps"]
    assert systems[second]["samples"] == 1 and systems[second]["evidence"] == 0
    assert "receipt" not in _coverage(systems[second], "steps")
    assert _discovery(other)[0]["booking"]["samples"] == 1
    assert second not in _discovery(other)[0]
    for private in (
        "same-reference",
        "rule-private",
        "private-session",
        "已预约成功",
        "13812345678",
        "隔离系统",
        "PENDING",
        TIME,
    ):
        assert private not in str(systems)


def test_system_discovery_empty_scope_and_roles(env):
    app, c, other = env
    for denied in [other, client_for(app, "admin"), client_for(app, "expert1")]:
        assert denied.get(ROOT + "/discovery").status_code == 403
    systems, unassigned = _discovery(c)
    assert set(systems) == {"booking", "service"} and unassigned > 0
    for system in systems.values():
        assert system["samples"] == system["evidence"] == 0
        assert system["fields"] == system["steps"] == [] and system["gaps"]


def test_system_discovery_excludes_holdout_family_and_unlinked_records(env):
    app, c, _ = env
    hidden = commit(c, request_body(sample("holdout")))
    commit(c, request_body(sample("holdout", user="同源样本")))
    bad = commit(c, request_body(sample("stale-binding")))
    commit(c, request_body(sample("visible")))
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (hidden["first_sample"],),
        )
        local = db.execute(
            "SELECT count(*) FROM samples WHERE tenant='jc' AND meta ->> '$.target_id' IS NULL"
        ).fetchone()[0]
        db.execute(
            "UPDATE cap_links SET request_id='mismatch' WHERE tenant='jc' AND batch=?",
            (bad["id"],),
        )
    systems, unassigned = _discovery(c)
    assert systems["booking"]["samples"] == systems["booking"]["evidence"] == 1
    assert unassigned == local + 1


def test_system_discovery_never_upgrades_io_samples_or_counts_revoked_trace(env):
    app, c, _ = env
    commit(c, request_body(sample("business")))
    commit(c, request_body(sample("io"), target="service"))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='service'")
    systems, _ = _discovery(c)
    assert systems["booking"]["samples"] == systems["booking"]["evidence"] == 0
    assert systems["service"]["samples"] == 1
    assert systems["service"]["evidence"] == 0
    assert not (
        {"events", "rule_id", "status_at_reply"} & _coverage(systems["service"]).keys()
    )


def test_system_discovery_rechecks_separate_result_grant_and_sample_anchor(env):
    from fdg.result_access import set_access

    app, c, _ = env
    with app.state.connect(write=True) as db:
        set_access(db, "jc", True)
    admin = client_for(app, "admin")
    ident = admin.post(
        ROOT + "/targets", json={"kind": "result", "name": "独立结果"}
    ).json()["id"]
    saved = commit(c, request_body(sample("result"), target=ident))
    systems, local = _discovery(c)
    assert systems[ident]["samples"] == systems[ident]["evidence"] == 1
    assert not ({"rule_id", "events"} & _coverage(systems[ident]).keys())
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id=?",
            (saved["first_sample"],),
        )
    assert _discovery(c)[0][ident]["samples"] == 0
    with app.state.connect(write=True) as db:
        set_access(db, "jc", False)
    systems, unassigned = _discovery(c)
    assert ident not in systems and unassigned == local


@pytest.mark.parametrize("target", ["booking", "service"])
@pytest.mark.parametrize("damage", ["malformed", "duplicate_digest"])
def test_system_discovery_isolates_invalid_batch_mapping_and_recovers(
    env, target, damage
):
    app, c, _ = env
    first = commit(c, request_body(sample("first"), target=target))
    second = commit(c, request_body(sample("second"), target=target))
    systems, local = _discovery(c)
    assert systems[target]["samples"] == 2
    assert systems[target]["evidence"] == (2 if target == "booking" else 0)

    with app.state.connect(write=True) as db:
        original = db.execute(
            "SELECT mapping FROM cap_imports WHERE tenant='jc' AND id=?", (first["id"],)
        ).fetchone()[0]
        assert json.loads(original)["target_digest"]
        broken = (
            "{"
            if damage == "malformed"
            else original.rstrip()[:-1] + ',"target_digest":"conflict"}'
        )
        update = "UPDATE cap_imports SET mapping=? WHERE tenant='jc' AND id=?"
        assert db.execute(update, (broken, first["id"])).rowcount == 1

    current, missing = _discovery(c)
    assert missing == local + 1
    assert current[target]["samples"] == 1
    assert current[target]["evidence"] == (1 if target == "booking" else 0)
    assert _coverage(current[target])["request_id"] == 1
    assert [b["id"] for b in _history(c, import_target=target)["imports"]] == [
        second["id"]
    ]
    with app.state.connect(write=True) as db:
        assert db.execute(update, (original, first["id"])).rowcount == 1
    assert _discovery(c) == (systems, local)


def test_system_discovery_does_not_attribute_replaced_target_or_legacy_binding(env):
    app, c, _ = env
    saved = commit(c, request_body(sample("before-rebind")))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET config='{}' WHERE tenant='jc' AND id='booking'")
    newer = commit(c, request_body(sample("after-rebind")))
    systems, missing = _discovery(c)
    assert systems["booking"]["samples"] == systems["booking"]["evidence"] == 1
    with app.state.connect(write=True) as db:
        assert saved["id"] != newer["id"]
        db.execute(
            "UPDATE cap_imports SET mapping=json_remove(mapping,'$.target_digest') WHERE tenant='jc' AND id=?",
            (newer["id"],),
        )
    systems, unassigned = _discovery(c)
    assert systems["booking"]["samples"] == 0 and unassigned == missing + 1
    # The catalog cannot relabel either import as the current installation.
    assert not _history(c, import_target="booking")["imports"]


@pytest.mark.parametrize(
    "drift",
    [
        {"target_instance_id": "foreign"},
        {"environment": "other-environment"},
        {"request_id": "other-request"},
        {"observed_at": "damaged-time"},
    ],
)
def test_system_discovery_does_not_credit_drifted_receipts_or_block_other_samples(
    env, drift
):
    app, c, _ = env
    first = commit(
        c,
        request_body(
            sample("intact", events=[PENDING]), sample("changed", events=[PENDING])
        ),
    )
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET trace=json_set(trace,'$.events[0]',json(?))
               WHERE tenant='jc' AND meta ->> '$.snapshot_id'=? AND meta ->> '$.request_id'='changed'""",
            (json.dumps(dict(PENDING, **drift)), first["id"]),
        )
    target = _discovery(c)[0]["booking"]
    assert target["samples"] == 2 and target["evidence"] == 1
    assert _coverage(target)["events"] == _coverage(target, "steps")["receipt"] == 1
    assert target["gaps"]


PREVIEW_MODELS = ROOT + "/discovery/preview"


@pytest.mark.parametrize("platform", ["suite", "partial"])
def test_directory_preview_groups_only_returned_apps_without_persisting(
    env, platform, monkeypatch
):
    # A second directory with different identifiers must use the same grouping rules.
    from fdg import capabilities

    portal = "portal.office.invalid"
    orders = (portal, "orders", "订单管理", "business")
    pages = (
        (
            (*orders, "/orders", ("order_id", "shipment_id")),
            (*orders, "/orders/returns", ("order_id",)),
            (*orders, "/orders", ("order_id", "shipment_id")),
            (
                portal,
                "support",
                "客户支持",
                "service",
                "/support",
                ("ticket_id", "order_id"),
            ),
        ),
        (
            (
                "stock.office.invalid",
                "warehouse",
                "仓储配送",
                "business",
                "/shipments",
                ("shipment_id", "warehouse_id"),
            ),
        ),
    )
    monkeypatch.setattr(capabilities, "_DIRECTORY_PAGES", pages)
    monkeypatch.setattr(
        capabilities,
        "_DIRECTORY_KEYS",
        {
            "order_id": "订单编号",
            "shipment_id": "物流单号",
            "ticket_id": "工单编号",
            "warehouse_id": "仓库编号",
        },
    )
    app, c, _ = env
    before = _discovery(c)
    with app.state.connect() as db:
        history = db.execute("SELECT count(*) FROM events").fetchone()[0]
    body = {"tenant": "jc", "platform": platform}
    response = c.post(PREVIEW_MODELS, json=body)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report == c.post(PREVIEW_MODELS, json=body).json()
    assert report["tenant"] == "jc" and report["platform"] == platform
    assert report["simulated"] is True and report["external_calls"] == 0
    assert report["complete"] is (platform == "suite")
    systems = {s["id"]: s for s in report["systems"]}
    assert len(systems) == len(report["systems"])
    assert (
        systems["orders"]["domain"]
        == systems["support"]["domain"]
        == "portal.office.invalid"
    )
    assert systems["orders"]["paths"] == ["/orders", "/orders/returns"]
    for system in systems.values():
        assert system["basis"] and system["kind"] in ("service", "business")
        assert all(set(f) == {"key", "label"} for f in system["fields"])
    pairs = {(p["from"], p["to"], p["field"]) for p in report["candidates"]}
    assert len(pairs) == len(report["candidates"])
    assert ("orders", "support", "order_id") in pairs
    for candidate in report["candidates"]:
        assert (
            candidate["basis"] and candidate["label"] and candidate["verified"] is False
        )
        for side in ("from", "to"):
            assert candidate["field"] in {
                f["key"] for f in systems[candidate[side]]["fields"]
            }
    if platform == "partial":
        assert len(systems) == 2 and len(pairs) == 1
        assert "第 2 页" in str(report["gaps"])
        assert "stock.office.invalid" not in str(report) and "warehouse" not in str(
            report
        )
    else:
        assert len(systems) == 3 and len(pairs) == 2 and report["gaps"] == []
        assert systems["warehouse"]["domain"] == "stock.office.invalid"
        assert ("orders", "warehouse", "shipment_id") in pairs
    assert _discovery(c) == before
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == history


def test_directory_preview_only_accepts_session_tenant_and_fixed_simulations(env):
    app, c, other = env
    valid = {"tenant": "jc", "platform": "suite"}
    for denied in (other, client_for(app, "admin"), client_for(app, "expert1")):
        body = dict(valid, tenant=denied.headers["X-Tenant"])
        assert denied.post(PREVIEW_MODELS, json=body).status_code == 403
    assert c.post(PREVIEW_MODELS, json=dict(valid, tenant="hl")).status_code == 403
    for bad in (
        dict(valid, url="https://untrusted.invalid"),
        dict(valid, platform="unlisted"),
        {"platform": "suite"},
        {"tenant": "jc"},
    ):
        assert c.post(PREVIEW_MODELS, json=bad).status_code == 422


@pytest.mark.parametrize("platform", ["suite", "partial"])
def test_directory_preview_recognizes_customer_service_and_quality_under_one_domain(
    env, platform
):
    app, c, _ = env
    before = _discovery(c)
    with app.state.connect() as db:
        history = db.execute("SELECT count(*) FROM events").fetchone()[0]
    body = {"tenant": "jc", "platform": platform}
    response = c.post(PREVIEW_MODELS, json=body)
    assert response.status_code == 200, response.text
    report = response.json()
    assert report == c.post(PREVIEW_MODELS, json=body).json()
    assert report["tenant"] == "jc" and report["platform"] == platform
    assert report["simulated"] is True and report["external_calls"] == 0
    assert report["complete"] is (platform == "suite")
    systems = {s["id"]: s for s in report["systems"]}
    assert len(systems) == len(report["systems"])
    assert set(systems) >= {"service", "quality"}
    assert (
        systems["service"]["domain"]
        == systems["quality"]["domain"]
        == "portal.office.invalid"
    )
    assert systems["service"]["name"] == "智能客服"
    assert systems["service"]["paths"] == ["/service", "/service/conversations"]
    assert systems["quality"]["name"] == "智能质检"
    assert systems["quality"]["paths"] == ["/quality"]
    expected = {("service", "quality", "conversation_id")}
    if platform == "partial":
        assert len(systems) == 2 and "第 2 页" in str(report["gaps"])
        assert "tickets.office.invalid" not in str(report) and "工单中心" not in str(
            report
        )
    else:
        assert len(systems) == 3 and not report["gaps"]
        assert systems["tickets"]["domain"] == "tickets.office.invalid"
        assert systems["tickets"]["name"] == "工单中心"
        assert systems["tickets"]["paths"] == ["/tickets"]
        expected.add(("service", "tickets", "ticket_id"))
    assert len(report["candidates"]) == len(expected)
    assert {(p["from"], p["to"], p["field"]) for p in report["candidates"]} == expected
    for candidate in report["candidates"]:
        assert candidate["basis"] and candidate["verified"] is False
        for side in ("from", "to"):
            assert candidate["field"] in {
                f["key"] for f in systems[candidate[side]]["fields"]
            }
    assert _discovery(c) == before
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM events").fetchone()[0] == history


def test_directory_instances_keep_distinct_endpoints_under_reused_application_ids(
    env, monkeypatch
):
    from fdg import capabilities

    _, c, _ = env
    base = ("hq.office.invalid", "service", "总部联系中心", "service")
    east = ("east.office.invalid", "service", "东区坐席", "service")
    qa = ("hq.office.invalid", "quality", "通话质检", "business")
    monkeypatch.setattr(
        capabilities,
        "_DIRECTORY_PAGES",
        (
            (
                (*base, "/service", ("conversation_id",)),
                (*qa, "/quality", ("conversation_id", "inspection_id")),
            ),
            (
                (*east, "/service", ("conversation_id",)),
                (*base, "/service", ("conversation_id",)),
            ),
        ),
    )
    body = {"tenant": "jc", "platform": "suite"}
    report = c.post(PREVIEW_MODELS, json=body).json()
    assert len(report["systems"]) == 3
    links = report["candidates"]
    assert links and all("from_domain" in x and "to_domain" in x for x in links)
    edges = {
        (x["from_domain"], x["from"], x["to_domain"], x["to"], x["field"])
        for x in links
    }
    assert len(edges) == len(links) == 3
    assert all((a, b) != (d, e) for a, b, d, e, _ in edges)
    assert report["pages"] == {"expected": 2, "received": [1, 2]}
    assert report == c.post(PREVIEW_MODELS, json=body).json()
    partial = c.post(PREVIEW_MODELS, json=dict(body, platform="partial")).json()
    assert partial["pages"] == {"expected": 2, "received": [1]}
    assert "east.office.invalid" not in str(partial)
    assert len(partial["candidates"]) == 1


def test_conflicting_directory_identity_never_invents_a_complete_relationship(
    env, monkeypatch
):
    from fdg import capabilities

    _, c, _ = env
    rows = capabilities._DIRECTORY_PAGES
    conflict = (
        "portal.office.invalid",
        "service",
        "其他应用",
        "business",
        "/other",
        ("inspection_id",),
    )
    monkeypatch.setattr(
        capabilities, "_DIRECTORY_PAGES", (rows[0], (*rows[1], conflict))
    )
    data = c.post(PREVIEW_MODELS, json={"tenant": "jc", "platform": "suite"}).json()
    assert data["complete"] is False and data["gaps"]
    assert {s["id"] for s in data["systems"]} == {"quality", "tickets"}
    assert data["candidates"] == []
    assert "其他应用" not in str(data)


def test_simulated_instance_draft_explains_local_suggestions_and_abstains(
    env, monkeypatch
):
    from fdg import capabilities

    _, c, _ = env
    body = {"tenant": "jc", "platform": "branches"}
    response = c.post(PREVIEW_MODELS, json=body)
    assert response.status_code == 200
    data = response.json()
    assert data["complete"] and len(data["systems"]) == 4
    assert sorted(x["id"] for x in data["systems"]).count("service") == 2
    for x in data["systems"]:
        assert (
            x["suggestion"]["label"]
            == {"quality": "智能质检", "service": "智能客服", "tickets": "工单管理"}[
                x["id"]
            ]
        )
        assert x["suggestion"]["signals"]
    other = (("test.office.invalid", "other", "模块 X", "business", "/x", ()),)
    monkeypatch.setattr(capabilities, "_DIRECTORY_PAGES", (other,))
    result = c.post(PREVIEW_MODELS, json=dict(body, platform="suite")).json()
    assert result["systems"][0]["suggestion"] == {"label": "待确认", "signals": []}
    assert result["candidates"] == []


@pytest.mark.parametrize("problem", ["missing_user", "partial", "missing_reply"])
def test_discovery_counts_receipts_only_with_a_complete_reply_context(env, problem):
    app, c, _ = env
    # The receipt is real. It alone cannot establish evidence for a reply that
    # was not recorded, or for an explicitly incomplete conversation.
    commit(c, request_body(sample("complete", reply="请稍候。")))
    payload = request_body(sample("missing_user", user=""))
    if problem != "missing_user":
        turns = [{"turn": 1, "role": "user", "text": "帮我预约"}]
        if problem == "partial":
            turns.append({"turn": 1, "role": "assistant", "text": "已预约成功。"})
        payload = dict(
            request_body(
                {
                    "id": problem,
                    "title": "待补证会话",
                    "chat": turns,
                    "meta": {
                        "cutoff": 1,
                        "question": "能承诺吗",
                        "fields": ["预期回复"],
                        "complete": problem != "partial",
                        "replied_at": TIME,
                    },
                    "trace": {"events": [PENDING]},
                }
            ),
            format="dialogue",
        )
    saved = commit(c, payload)
    with app.state.connect() as db:
        meta, trace = db.execute(
            "SELECT meta,trace FROM samples WHERE tenant='jc' AND id=?",
            (saved["first_sample"],),
        ).fetchone()
        assert json.loads(meta)["status"] == "PENDING"
        assert json.loads(trace)["events"][0]["status"] == "PENDING"
    system = _discovery(c)[0]["booking"]
    assert system["samples"] == _coverage(system)["events"] == 2
    assert system["evidence"] == 1
    assert (
        _coverage(system)["status_at_reply"]
        == _coverage(system, "steps")["receipt"]
        == 1
    )
    assert system["gaps"]


@pytest.mark.parametrize("drift", ["absent", "another_revision", "time", "owner"])
def test_discovery_checks_immutable_source_event_in_its_exact_scope(env, drift):
    app, c, _ = env
    second = (
        client_for(app, "admin")
        .post(ROOT + "/targets", json={"kind": "business", "name": "另一套业务系统"})
        .json()["id"]
    )

    def one(target, environment):
        return commit(
            c,
            request_body(
                sample(
                    "same-order",
                    environment=environment,
                    target_instance_id=target,
                    events=[dict(PENDING, source_event_id="EV", source_revision="r1")],
                ),
                target=target,
            ),
        )

    one(second, "prod")
    one("booking", "staging")
    saved = one("booking", "prod")
    assert _discovery(c)[0]["booking"]["evidence"] == 2
    with app.state.connect(write=True) as db:
        # Different timezone notation for the same instant is equivalent.
        assert (
            db.execute(
                """UPDATE samples SET trace=json_set(trace,'$.events[0].observed_at',
                '2026-12-19T02:04:12Z') WHERE tenant='jc' AND id=?""",
                (saved["first_sample"],),
            ).rowcount
            == 1
        )
    assert _discovery(c)[0]["booking"]["evidence"] == 2
    scope = " WHERE tenant='jc' AND target='booking' AND environment='prod' AND event_id='EV' AND revision='r1'"
    with app.state.connect(write=True) as db:
        if drift == "absent":
            cursor = db.execute("DELETE FROM cap_source_events" + scope)
        elif drift == "owner":
            cursor = db.execute(
                "UPDATE cap_source_events SET request_id='other'" + scope
            )
        else:
            name, value = (
                ("source_revision", "r9")
                if drift == "another_revision"
                else ("observed_at", "2026-12-19T02:04:11Z")
            )
            cursor = db.execute(
                "UPDATE samples SET trace=json_set(trace,?,?) WHERE tenant='jc' AND id=?",
                ("$.events[0]." + name, value, saved["first_sample"]),
            )
        assert cursor.rowcount == 1
    systems, _ = _discovery(c)
    assert systems[second]["evidence"] == systems[second]["samples"] == 1
    system = systems["booking"]
    assert system["samples"] == 2
    assert system["evidence"] == 1
    assert _coverage(system)["events"] == _coverage(system, "steps")["receipt"] == 1
    assert system["gaps"]


def test_model_draft_echoes_the_actual_tenant_not_an_application_id(env):
    app, c, other = env
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
    for client, tenant in [(c, "jc"), (other, "hl")]:
        response = client.get(ROOT + "/discovery")
        assert response.status_code == 200
        assert response.json()["tenant"] == tenant


def test_ontology_and_sample_projection_agree_after_event_revision_drift(env):
    app, c, _ = env
    saved = commit(
        c,
        request_body(
            sample(
                "case-graph",
                events=[
                    dict(PENDING, source_event_id="scope-graph", source_revision=1)
                ],
            )
        ),
    )
    sid = saved["first_sample"]

    def read(known):
        detail = c.get("/api/samples/" + sid).json()["sample"]["meta"]
        graph = c.get(
            ROOT + "/ontology", params={"sample_id": sid, "batch": saved["id"]}
        ).json()
        evidence = graph["evidence"]
        state = "PENDING" if known else "UNKNOWN"
        assert evidence["status_at_reply"] == detail["status"] == state
        assert evidence["evidence_quality"] == ("known" if known else "unknown")
        assert evidence["false_claim"] is (True if known else None)
        assert evidence["events"][0]["status"] == "PENDING"
        node = next(n for n in graph["nodes"] if n["id"] == "receipt")
        assert node["value"] == state
        edge = next(e for e in graph["edges"] if e["from"] == "receipt")
        assert edge["kind"] == ("observed" if known else "missing")

    read(True)
    for revision in ("2", "1"):
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET trace=json_set(trace,'$.events[0].source_revision',?) "
                    "WHERE tenant='jc' AND id=?",
                    (revision, sid),
                ).rowcount
                == 1
            )
        read(revision == "1")


@pytest.mark.parametrize("tool", ["alignment", "composite"])
def test_imported_alignment_tool_respects_graph_evidence(env, tool):
    app, c, _ = env
    if tool == "composite":
        tool = c.post(
            ROOT + "/tools",
            json={
                "name": "快照时点核对",
                "dependencies": ["turns", "receipts", "alignment"],
            },
        ).json()["id"]
    sid = commit(
        c,
        request_body(
            sample(
                "tool", events=[dict(PENDING, source_event_id="E", source_revision=1)]
            )
        ),
    )["first_sample"]
    for revision in ("1", "2", "1"):
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET trace=json_set(trace,'$.events[0].source_revision',?) "
                    "WHERE tenant='jc' AND id=?",
                    (revision, sid),
                ).rowcount
                == 1
            )
        graph = c.get(ROOT + "/ontology", params={"sample_id": sid}).json()["evidence"]
        result = c.post(
            ROOT + "/tools/" + tool + "/invoke", json={"sample_id": sid}
        ).json()
        assert result["external_calls"] == 0 and result["recording"] == "present"
        output = result["output"]
        for key in ("status_at_reply", "evidence_quality", "false_claim", "events"):
            assert output[key] == graph[key]
        assert output["status_at_reply"] == (
            "PENDING" if revision == "1" else "UNKNOWN"
        )
        if tool != "alignment":
            assert output["steps"][-1]["result"]["status"] == graph["status_at_reply"]


def test_same_domain_installations_are_separate_and_do_not_share_business_keys(env):
    app, c, _ = env
    before = _discovery(c)
    body = {"tenant": "jc", "platform": "shared"}
    r = c.post(PREVIEW_MODELS, json=body)
    assert r.status_code == 200
    result = r.json()
    assert result["complete"] and not result["external_calls"]
    assert result["pages"] == {"expected": 2, "received": [1, 2]}
    systems = result["systems"]
    assert len(systems) == 4 and len({x["domain"] for x in systems}) == 1
    assert {(x["id"], x["instance_id"]) for x in systems} == {
        (k, scope) for k in ("service", "quality") for scope in ("north", "south")
    }
    assert all(x["instance_name"] in ("北区", "南区") for x in systems)
    assert len(result["candidates"]) == 2
    assert {x["from_instance"] for x in result["candidates"]} == {"north", "south"}
    for link in result["candidates"]:
        assert link["from_instance"] == link["to_instance"]
        assert {link["from"], link["to"]} == {"service", "quality"}
        assert link["field"] == "conversation_id" and not link["verified"]
    for page in result["manifest"]:
        assert page["version"] == result["model_version"]
        assert len(page["entries"]) == 2
    assert c.post(PREVIEW_MODELS, json=body).json() == result
    assert _discovery(c) == before


def test_directory_version_follows_authorized_content_not_menu_order(env, monkeypatch):
    from fdg import capabilities as cap

    _, c, _ = env
    body = {"tenant": "jc", "platform": "suite"}

    def read():
        return c.post(PREVIEW_MODELS, json=body).json()

    original = read()
    version = original.get("model_version")
    assert version and len(version) == 12
    first, second = cap._DIRECTORY_PAGES
    monkeypatch.setattr(cap, "_DIRECTORY_PAGES", ((*reversed(first), first[0]), second))
    assert read()["model_version"] == version
    monkeypatch.setattr(
        cap,
        "_DIRECTORY_PAGES",
        (first, (*second, (*first[0][:4], "/service/inbox", first[0][-1]))),
    )
    assert read()["model_version"] != version
    monkeypatch.setattr(cap, "_DIRECTORY_PAGES", (first, second))
    assert read() == original
    partial = c.post(PREVIEW_MODELS, json=dict(body, platform="partial")).json()
    assert partial["model_version"] != version and len(partial["manifest"]) == 1
    assert "tickets.office.invalid" not in str(partial)


@pytest.mark.parametrize(
    "fault",
    [
        "duplicate",
        "earlier_missing",
        "revoked",
        "wrong_scope",
        "revision",
        "conflicting_page",
        "page_count",
        "empty",
    ],
)
def test_discovery_reconciles_pages_before_showing_any_application(
    env, monkeypatch, fault
):
    from dataclasses import replace
    from fdg import capabilities as cap

    _, c, _ = env
    body = {"tenant": "jc", "platform": "suite"}
    original = c.post(PREVIEW_MODELS, json=body).json()
    assert "manifest" in original
    source = cap._directory_pages

    def read(tenant, platform):
        a, b = source(tenant, platform)
        return {
            "duplicate": (b, b, a),
            "earlier_missing": (b,),
            "revoked": (a, replace(b, authorized=False)),
            "wrong_scope": (a, replace(b, tenant="hl")),
            "revision": (a, replace(b, revision="newer")),
            "conflicting_page": (a, replace(b, number=a.number)),
            "page_count": (a, replace(b, total=3)),
            "empty": (),
        }[fault]

    monkeypatch.setattr(cap, "_directory_pages", read)
    r = c.post(PREVIEW_MODELS, json=body)
    if fault == "duplicate":
        assert r.status_code == 200 and r.json() == original
    elif fault == "earlier_missing":
        assert r.status_code == 200
        result = r.json()
        assert not result["complete"] and result["pages"] == {
            "expected": 2,
            "received": [2],
        }
        assert "第 1 页" in str(result["gaps"])
        assert len(result["systems"]) == 1 and "portal.office.invalid" not in str(
            result
        )
        assert not result["candidates"]
    else:
        assert r.status_code == (403 if fault in ("revoked", "wrong_scope") else 409)
        assert "systems" not in r.json() and "office.invalid" not in str(r.json())
    monkeypatch.setattr(cap, "_directory_pages", source)
    assert c.post(PREVIEW_MODELS, json=body).json() == original


DRAFTS = ROOT + "/discovery/drafts"
DRAFT_SCOPE = {"tenant": "jc", "platform": "shared"}


def _draft_body(c):
    report = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    system = next(
        row
        for row in report["systems"]
        if row["id"] == "service" and row["instance_id"] == "south"
    )
    link = next(row for row in report["candidates"] if row["from_instance"] == "south")
    return {
        **DRAFT_SCOPE,
        "model_version": report["model_version"],
        "base_revision": 0,
        "patch": {
            "systems": [
                {
                    **{k: system[k] for k in ("id", "domain", "instance_id")},
                    "name": "售后中心",
                    "manual_type": "工单管理",
                }
            ],
            "removed": [
                {
                    k: link[k]
                    for k in (
                        "from",
                        "from_domain",
                        "from_instance",
                        "to",
                        "to_domain",
                        "to_instance",
                        "field",
                    )
                }
            ],
        },
    }


def test_private_directory_draft_roundtrip_retries_and_upgrade(env):
    from fdg import capabilities as cap

    app, c, _ = env
    original = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    draft = _draft_body(c)
    before = _discovery(c)
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE IF EXISTS cap_directory_drafts")
        cap.init(db)
    answer = c.post(DRAFTS, json=draft)
    assert answer.status_code == 200, answer.text
    saved = {
        "revision": 1,
        "model_version": draft["model_version"],
        "patch": draft["patch"],
    }
    assert answer.json() == {
        **DRAFT_SCOPE,
        "model_version": draft["model_version"],
        "saved_draft": saved,
    }
    assert c.post(DRAFTS, json=draft).json() == answer.json()
    with app.state.connect(write=True) as db:
        cap.init(db)
        audits = db.execute(
            "SELECT resource,detail FROM events WHERE action='cap.draft.save'"
        ).fetchall()
        assert len(audits) == 1 and "售后中心" not in str(tuple(audits[0]))
        stored = db.execute("SELECT patch FROM cap_directory_drafts").fetchone()
        assert json.loads(stored[0]) == draft["patch"]
    assert client_for(app).post(PREVIEW_MODELS, json=DRAFT_SCOPE).json() == {
        **original,
        "saved_draft": saved,
    }
    assert (
        "saved_draft"
        not in c.post(PREVIEW_MODELS, json={**DRAFT_SCOPE, "platform": "suite"}).json()
    )
    assert _discovery(c) == before
    draft["patch"]["systems"][0]["name"] = "客服中心"
    assert c.post(DRAFTS, json=draft).status_code == 409
    draft["base_revision"] = 1
    updated = c.post(DRAFTS, json=draft)
    assert updated.status_code == 200 and updated.json()["saved_draft"]["revision"] == 2
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
        == updated.json()["saved_draft"]
    )


def test_private_directory_draft_scope_changes_and_recovery(env):
    app, c, io = env
    draft = _draft_body(c)
    assert c.post(DRAFTS, json=draft).status_code == 200
    for denied in [io, client_for(app, "admin"), client_for(app, "expert1")]:
        assert (
            denied.post(
                DRAFTS, json={**draft, "tenant": denied.headers["X-Tenant"]}
            ).status_code
            == 403
        )
    assert c.post(DRAFTS, json={**draft, "tenant": "hl"}).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE user_id='expert1' AND tenant='jc'"
        )
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
    for other in [client_for(app, "expert1"), client_for(app, tenant="hl")]:
        data = other.post(
            PREVIEW_MODELS, json={**DRAFT_SCOPE, "tenant": other.headers["X-Tenant"]}
        ).json()
        assert "saved_draft" not in data
        assert (
            other.post(
                DRAFTS,
                json={
                    **draft,
                    "tenant": other.headers["X-Tenant"],
                    "model_version": data["model_version"],
                },
            ).json()["saved_draft"]["revision"]
            == 1
        )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).status_code == 403
    assert c.post(DRAFTS, json=draft).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]["patch"]
        == draft["patch"]
    )


def test_private_directory_draft_rechecks_live_scan(env, monkeypatch):
    from dataclasses import replace

    from fdg import capabilities as cap

    _, c, _ = env
    draft = _draft_body(c)
    assert c.post(DRAFTS, json=draft).status_code == 200
    first, last = cap._directory_pages("jc", "shared")
    for pages in [
        (first,),
        tuple(replace(page, revision="sim-2") for page in (first, last)),
    ]:
        monkeypatch.setattr(cap, "_directory_pages", lambda *_, pages=pages: pages)
        stale = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
        assert stale["saved_draft"] == {
            "revision": 1,
            "model_version": draft["model_version"],
        }
        assert "售后中心" not in str(stale)
        assert c.post(DRAFTS, json=draft).status_code == 409
        if not stale["complete"]:
            assert (
                c.post(
                    DRAFTS,
                    json={
                        **draft,
                        "base_revision": 1,
                        "model_version": stale["model_version"],
                    },
                ).status_code
                == 409
            )
    monkeypatch.setattr(
        cap, "_directory_pages", lambda *_: (first, replace(last, authorized=False))
    )
    assert c.post(DRAFTS, json=draft).status_code == 403
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: (last, first))
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]["patch"]
        == draft["patch"]
    )


@pytest.mark.parametrize(
    "fault",
    [
        "unknown",
        "duplicate",
        "unscoped",
        "invalid_type",
        "extra",
        "same",
        "empty",
        "cross",
        "forged",
        "duplicate_edge",
        "boolean",
        "negative",
        "html",
        "null",
    ],
)
def test_private_directory_draft_only_accepts_local_changes(env, fault):
    _, c, _ = env
    body = _draft_body(c)
    patch = body["patch"]
    app = patch["systems"][0]
    edge = patch["removed"][0]
    if fault == "unknown":
        app["domain"] = "other.invalid"
    elif fault == "duplicate":
        patch["systems"].append(dict(app))
    elif fault == "unscoped":
        del app["instance_id"]
    elif fault == "invalid_type":
        app["manual_type"] = "自动发布"
    elif fault == "extra":
        app["suggestion"] = {"label": "工单管理"}
    elif fault == "same":
        app.update(name="智能客服")
    elif fault == "empty":
        body["patch"] = {"systems": [], "removed": []}
    elif fault == "cross":
        edge["to_instance"] = "north"
    elif fault == "forged":
        edge["field"] = "new_key"
    elif fault == "duplicate_edge":
        patch["removed"].append(dict(edge))
    elif fault == "boolean":
        body["base_revision"] = True
    elif fault == "negative":
        body["base_revision"] = -1
    elif fault == "html":
        app["name"] = "<div>"
    elif fault == "null":
        app["name"] = None
    assert c.post(DRAFTS, json=body).status_code == 422
    assert "saved_draft" not in c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()


def test_private_directory_draft_racing_writers_preserve_winner(env):
    from concurrent.futures import ThreadPoolExecutor

    app, c, _ = env
    second = client_for(app)
    a, b = _draft_body(c), _draft_body(second)
    b["patch"]["systems"][0]["name"] = "另一个名称"
    with ThreadPoolExecutor(2) as pool:
        jobs = [
            pool.submit(client.post, DRAFTS, json=payload)
            for client, payload in [(c, a), (second, b)]
        ]
        replies = [job.result() for job in jobs]
    assert sorted(r.status_code for r in replies) == [200, 409]
    actual = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
    assert actual == next(
        r.json()["saved_draft"] for r in replies if r.status_code == 200
    )
    assert actual["revision"] == 1


def test_private_directory_draft_rejects_same_instance_name_and_allows_rescan(
    env, monkeypatch
):
    from dataclasses import replace

    from fdg import capabilities as cap

    _, c, _ = env
    body = _draft_body(c)
    app = body["patch"]["systems"][0]
    app["name"] = "智能质检"
    assert c.post(DRAFTS, json=body).status_code == 422
    app["name"] = "售后中心"
    assert c.post(DRAFTS, json=body).status_code == 200
    pages = tuple(
        replace(page, revision="new") for page in cap._directory_pages("jc", "shared")
    )
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: pages)
    fresh = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    assert fresh["model_version"] != body["model_version"]
    assert "patch" not in fresh["saved_draft"]
    app["name"] = "新版售后中心"
    body.update(base_revision=1, model_version=fresh["model_version"])
    saved = c.post(DRAFTS, json=body)
    assert saved.status_code == 200
    assert saved.json()["saved_draft"] == {
        "revision": 2,
        "model_version": fresh["model_version"],
        "patch": body["patch"],
    }
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
        == saved.json()["saved_draft"]
    )


def test_private_directory_draft_retry_ignores_scan_and_patch_order(env, monkeypatch):
    from dataclasses import replace

    from fdg import capabilities as cap

    app, c, _ = env
    keys = _draft_body(c)["patch"]["removed"][0].keys()

    def scanned_body():
        report = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
        edits = [
            {
                **{k: row[k] for k in ("id", "domain", "instance_id")},
                "name": row["instance_name"] + "的客服处",
            }
            for row in report["systems"]
            if row["id"] == "service"
        ]
        removed = [{k: row[k] for k in keys} for row in report["candidates"]]
        assert len(edits) == len(removed) == 2
        return {
            **DRAFT_SCOPE,
            "model_version": report["model_version"],
            "base_revision": 0,
            "patch": {"systems": edits, "removed": removed},
        }

    first = scanned_body()
    assert c.post(DRAFTS, json=first).json()["saved_draft"]["revision"] == 1
    a, b = cap._directory_pages("jc", "shared")
    pages = (replace(a, entries=b.entries[::-1]), replace(b, entries=a.entries[::-1]))
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: pages)
    retry = scanned_body()
    assert retry["model_version"] == first["model_version"]
    assert retry["patch"]["systems"] == first["patch"]["systems"][::-1]
    assert [r["from_instance"] for r in retry["patch"]["removed"]] == [
        r["from_instance"] for r in first["patch"]["removed"][::-1]
    ]
    assert retry["patch"]["removed"][0]["from"] == first["patch"]["removed"][1]["to"]
    for base in (0, 1):
        response = c.post(DRAFTS, json={**retry, "base_revision": base})
        assert response.status_code == 200, response.text
        assert response.json()["saved_draft"]["revision"] == 1
    retry["patch"]["systems"][0]["name"] = "不同的客服处"
    assert c.post(DRAFTS, json=retry).status_code == 409
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT COUNT(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 1
        )
        assert (
            json.loads(
                db.execute("SELECT patch FROM cap_directory_drafts").fetchone()[0]
            )
            == first["patch"]
        )


DRAFT_REVIEW = DRAFTS + "/review"


def _prior_draft(c, monkeypatch, change=lambda row: row):
    from dataclasses import replace

    from fdg import capabilities as cap

    draft = _draft_body(c)
    assert c.post(DRAFTS, json=draft).status_code == 200
    pages = tuple(
        replace(
            page, revision="sim-review", entries=tuple(change(x) for x in page.entries)
        )
        for page in cap._directory_pages("jc", "shared")
    )
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: pages)
    latest = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    assert latest["complete"] and latest["model_version"] != draft["model_version"]
    assert latest["saved_draft"] == {
        "revision": 1,
        "model_version": draft["model_version"],
    }
    request = {
        **DRAFT_SCOPE,
        "base_revision": 1,
        "model_version": latest["model_version"],
    }
    return draft, pages, request


def test_directory_review_only_proposes_unchanged_items_and_never_writes(
    env, monkeypatch
):
    from dataclasses import replace

    from fdg import capabilities as cap

    app, c, _ = env
    draft, pages, req = _prior_draft(c, monkeypatch)
    expected = {
        **req,
        "previous_model_version": draft["model_version"],
        "patch": draft["patch"],
        "blocked": 0,
    }

    def snapshot():
        with app.state.connect() as db:
            return tuple(
                db.execute("SELECT * FROM cap_directory_drafts").fetchone()
            ), db.execute(
                "SELECT COUNT(*) FROM events WHERE action LIKE 'cap.%'"
            ).fetchone()[0]

    initial = snapshot()
    for _ in range(2):
        result = c.post(DRAFT_REVIEW, json=req)
        assert result.status_code == 200, result.text
        assert result.json() == expected
    assert "patch" not in c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
    monkeypatch.setattr(
        cap,
        "_directory_pages",
        lambda *_: tuple(replace(page, entries=page.entries[::-1]) for page in pages),
    )
    fresh = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    assert fresh["model_version"] == req["model_version"]
    retry = c.post(DRAFT_REVIEW, json=req).json()
    assert retry["patch"]["removed"][0]["from"] == "quality"
    assert retry["blocked"] == 0
    assert snapshot() == initial
    body = {**req, "patch": retry["patch"]}
    assert c.post(DRAFTS, json=body).json()["saved_draft"]["revision"] == 2
    assert c.post(DRAFT_REVIEW, json=req).status_code == 409
    assert c.post(DRAFT_REVIEW, json={**req, "base_revision": 2}).status_code == 409


@pytest.mark.parametrize(
    "case",
    [
        "name",
        "kind",
        "path",
        "fields",
        "instance",
        "suggestion",
        "basis",
        "relation",
        "other",
        "collision",
        "scope",
    ],
)
def test_directory_review_blocks_only_changed_sources(env, monkeypatch, case):
    from fdg import capabilities as cap

    _, c, _ = env

    def change(row):
        target = "quality" if case in {"other", "collision"} else "service"
        if row[6] == "south" and (row[1] == target or case == "instance"):
            at, value = {
                "name": (2, "不同的客服"),
                "kind": (3, "business"),
                "path": (4, "/new"),
                "fields": (5, ("conversation_id",)),
                "instance": (7, "南方实例"),
                "other": (2, "新质检"),
                "collision": (2, "售后中心"),
            }.get(case, (2, row[2]))
            return (*row[:at], value, *row[at + 1 :])
        if case == "scope" and row[6] == "north":
            return ("other.invalid", *row[1:])
        return row

    draft, _, req = _prior_draft(c, monkeypatch, change)
    original = cap._directory_report

    def current(body, u):
        report = original(body, u)
        south = next(
            s
            for s in report["systems"]
            if s["instance_id"] == "south" and s["id"] == "service"
        )
        if case == "suggestion":
            south["suggestion"]["signals"].append("new")
        if case == "basis":
            south["basis"].append("核对依据已变")
        if case == "relation":
            next(r for r in report["candidates"] if r["from_instance"] == "south")[
                "basis"
            ] = "关系依据已变"
        return report

    monkeypatch.setattr(cap, "_directory_report", current)
    result = c.post(DRAFT_REVIEW, json=req)
    assert result.status_code == 200, result.text
    retain = case in {"other", "relation"}
    assert result.json() == {
        **req,
        "previous_model_version": draft["model_version"],
        "patch": {
            "systems": draft["patch"]["systems"] if retain else [],
            "removed": [],
        },
        "blocked": 1 if retain else 2,
    }
    if not retain:
        assert "售后中心" not in result.text and "工单管理" not in result.text


def test_directory_review_private_scope_current_grant_and_read_consistency(
    env, monkeypatch
):
    from dataclasses import replace

    from fdg import capabilities as cap

    app, c, io = env
    draft, pages, req = _prior_draft(c, monkeypatch)
    for client, body, status in [
        (io, {**req, "tenant": "hl"}, 403),
        (client_for(app, "expert1"), req, 403),
        (c, {**req, "tenant": "hl"}, 403),
        (c, {**req, "base_revision": 0}, 409),
        (c, {**req, "base_revision": 2}, 409),
        (c, {**req, "model_version": draft["model_version"]}, 409),
        (c, {**req, "base_revision": True}, 422),
        (c, {**req, "patch": draft["patch"]}, 422),
    ]:
        denied = client.post(DRAFT_REVIEW, json=body)
        assert denied.status_code == status and "售后中心" not in denied.text
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE user_id='expert1' AND tenant='jc'"
        )
    assert client_for(app, "expert1").post(DRAFT_REVIEW, json=req).status_code == 409
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: (pages[0],))
    partial = c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    assert not partial["complete"]
    assert (
        c.post(
            DRAFT_REVIEW, json={**req, "model_version": partial["model_version"]}
        ).status_code
        == 409
    )
    monkeypatch.setattr(
        cap,
        "_directory_pages",
        lambda *_: (pages[0], replace(pages[1], authorized=False)),
    )
    assert c.post(DRAFT_REVIEW, json=req).status_code == 403
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: pages)
    assert c.post(DRAFT_REVIEW, json=req).json()["patch"] == draft["patch"]


def test_directory_review_upgrade_never_recreates_missing_evidence(env, monkeypatch):
    from fdg import capabilities as cap

    app, c, _ = env
    draft, _, req = _prior_draft(c, monkeypatch)
    with app.state.connect(write=True) as db:
        db.execute("ALTER TABLE cap_directory_drafts RENAME TO old_drafts")
        db.execute("""CREATE TABLE cap_directory_drafts(
            tenant TEXT NOT NULL, owner TEXT NOT NULL, platform TEXT NOT NULL, model_version TEXT NOT NULL,
            revision INTEGER NOT NULL, patch TEXT NOT NULL, PRIMARY KEY(tenant,owner,platform)) WITHOUT ROWID""")
        db.execute("""INSERT INTO cap_directory_drafts
            SELECT tenant,owner,platform,model_version,revision,patch FROM old_drafts""")
        cap.init(db)
        cap.init(db)
        row = db.execute("SELECT * FROM cap_directory_drafts").fetchone()
        assert json.loads(row["patch"]) == draft["patch"] and row["revision"] == 1
    result = c.post(DRAFT_REVIEW, json=req)
    assert result.status_code == 200
    assert result.json()["blocked"] == 2 and result.json()["patch"] == {
        "systems": [],
        "removed": [],
    }
    assert "售后中心" not in result.text


@pytest.mark.parametrize(
    "fault",
    [
        "instance",
        "removed",
        "revision",
        "fingerprints",
        "other-owner",
        "duplicate-patch",
        "duplicate-proof",
    ],
)
def test_directory_current_draft_checks_stored_evidence_before_replay(env, fault):
    app, c, _ = env
    body = _draft_body(c)
    saved = c.post(DRAFTS, json=body).json()["saved_draft"]
    with app.state.connect(write=True) as db:
        row = db.execute("SELECT * FROM cap_directory_drafts").fetchone()
        patch, proof = row["patch"], row["fingerprints"]
        revision = row["revision"]
        owner = row["owner"]
        if fault == "instance":
            wrong = json.loads(patch)
            wrong["systems"][0]["instance_id"] = "north"
            patch = json.dumps(wrong)
        elif fault == "removed":
            wrong = json.loads(patch)
            wrong["removed"][0].update(from_instance="north", to_instance="north")
            patch = json.dumps(wrong)
        elif fault == "revision":
            revision += 1
        elif fault == "fingerprints":
            proof = "{}"
        elif fault == "other-owner":
            db.execute(
                "UPDATE memberships SET role='fde' WHERE user_id='expert1' AND tenant='jc'"
            )
            owner = "expert1"
        elif fault == "duplicate-patch":
            patch = '{"systems":[],' + patch[1:]
        elif fault == "duplicate-proof":
            proof = '{"scope":"other",' + proof[1:]
        assert (
            db.execute(
                """UPDATE cap_directory_drafts SET owner=?,revision=?,patch=?,fingerprints=?""",
                (owner, revision, patch, proof),
            ).rowcount
            == 1
        )
    reader = client_for(app, owner)
    response = reader.post(PREVIEW_MODELS, json=DRAFT_SCOPE)
    assert response.status_code == 200 and len(response.json()["systems"]) == 4
    assert response.json()["saved_draft"] == {
        "revision": revision,
        "model_version": body["model_version"],
    }
    assert "售后中心" not in response.text
    assert reader.post(DRAFTS, json=body).status_code == 409
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                """UPDATE cap_directory_drafts SET owner=?,revision=?,patch=?,fingerprints=?""",
                (row["owner"], row["revision"], row["patch"], row["fingerprints"]),
            ).rowcount
            == 1
        )
    assert c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"] == saved
    assert c.post(DRAFTS, json=body).json()["saved_draft"] == saved


def test_directory_current_draft_preserves_legacy_and_allows_explicit_repair(env):
    app, c, _ = env
    body = _draft_body(c)
    saved = c.post(DRAFTS, json=body).json()["saved_draft"]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE cap_directory_drafts SET fingerprints=NULL")
    assert c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"] == saved
    with app.state.connect(write=True) as db:
        db.execute("UPDATE cap_directory_drafts SET fingerprints='{'")
    assert "patch" not in c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
    assert c.post(DRAFTS, json=body).status_code == 409
    answer = c.post(DRAFTS, json={**body, "base_revision": 1})
    assert answer.status_code == 200
    assert answer.json()["saved_draft"] == {**saved, "revision": 2}
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]
        == answer.json()["saved_draft"]
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize("field", ["patch", "fingerprints"])
def test_directory_review_rejects_duplicate_stored_fields(env, monkeypatch, field):
    app, c, _ = env
    _, _, req = _prior_draft(c, monkeypatch)
    with app.state.connect(write=True) as db:
        record = db.execute(
            "SELECT patch,fingerprints FROM cap_directory_drafts"
        ).fetchone()
        broken = '{"systems":[],' + record[field][1:]
        db.execute(f"UPDATE cap_directory_drafts SET {field}=?", (broken,))
    response = c.post(DRAFT_REVIEW, json=req)
    assert response.status_code == 409 and "售后中心" not in response.text


def test_directory_review_refuses_damaged_patch_or_fingerprints(env, monkeypatch):
    app, c, _ = env
    draft, _, req = _prior_draft(c, monkeypatch)
    with app.state.connect() as db:
        record = db.execute("SELECT * FROM cap_directory_drafts").fetchone()
        assert "fingerprints" in dict(record)
        assert not any(
            word in record["fingerprints"]
            for word in (
                "售后中心",
                "智能客服",
                "office.invalid",
                "conversation_id",
                "/service",
            )
        )
    draft["patch"]["systems"][0]["name"] = "不能回传"
    for patch, proof in [
        ("oops", record["fingerprints"]),
        (json.dumps(draft["patch"]), record["fingerprints"]),
        (record["patch"], "{}"),
        (record["patch"], "broken"),
    ]:
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE cap_directory_drafts SET patch=?,fingerprints=?", (patch, proof)
            )
        result = c.post(DRAFT_REVIEW, json=req)
        assert result.status_code == 409
        assert "售后中心" not in result.text and "不能回传" not in result.text


def test_directory_review_broken_fingerprint_types_are_a_conflict(env, monkeypatch):
    app, c, _ = env
    _, _, req = _prior_draft(c, monkeypatch)
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE cap_directory_drafts SET fingerprints='{"scope":NaN}'""")
    response = c.post(DRAFT_REVIEW, json=req)
    assert response.status_code == 409
    assert "售后中心" not in response.text


def _history(c, **params):
    response = c.get(ROOT + "/catalog", params=params)
    assert response.status_code == 200, response.text
    return response.json()


def test_import_history_distinguishes_snapshot_from_current_result(env):
    from fdg.result_access import set_access
    from tests.test_result_grant_closure import BODY

    app, c, other = env
    with app.state.connect(write=True) as db:
        set_access(db, "jc", True)
    admin = client_for(app, "admin", "jc")
    target = admin.post("/api/targets", json=BODY).json()["id"]
    first = commit(c, request_body(sample("same", events=[])))
    result = commit(
        c, request_body(sample("same", environment="test", events=[]), target=target)
    )

    def rows():
        return {row["id"]: row for row in _history(c)["imports"]}

    start = rows()
    assert start[first["id"]]["stats_basis"] == "at_import"
    assert start[result["id"]]["stats_basis"] == "current_result"
    assert start[first["id"]]["stats"] == start[result["id"]]["stats"]
    fill = request_body(
        dict(
            sample_id=result["first_sample"],
            sample_revision=1,
            request_id="same",
            replied_at=TIME,
            environment="test",
            events=[PENDING],
        ),
        target=target,
    )
    assert commit(c, fill)["id"] == result["id"]
    after = rows()
    assert after[first["id"]] == start[first["id"]]
    assert after[result["id"]]["stats"]["false_claims"] == 1
    assert after[result["id"]]["created_at"] == start[result["id"]]["created_at"]
    assert _history(c, import_target=target)["imports"] == [after[result["id"]]]
    assert not _history(other, import_target=target)["imports"]
    with app.state.connect(write=True) as db:
        set_access(db, "jc", False)
    assert _history(c, import_target=target)["imports"] == []
    assert list(rows()) == [first["id"]]


@pytest.mark.parametrize(
    "malformed",
    [
        "{",
        "null",
        "{}",
        '{"requests":1}',
        "invalid_ratio",
        "negative",
        "bool",
        "conflict",
        "sum",
    ],
)
def test_import_history_bad_snapshot_never_fabricates_ratio(env, malformed):
    app, c, _ = env
    good = commit(c, request_body(sample("valid")))
    damaged = commit(c, request_body(sample("damaged")))
    changes = {
        "invalid_ratio": {"false_claims": 2},
        "negative": {"false_claims": -1},
        "bool": {"eligible": True},
        "conflict": {"conflicts": 1},
        "sum": {"unknown": 1},
    }
    raw = (
        json.dumps({**damaged["stats"], **changes[malformed]})
        if malformed in changes
        else malformed
    )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE cap_imports SET stats=? WHERE id=?", (raw, damaged["id"]))
    rows = {r["id"]: r for r in _history(c)["imports"]}
    assert rows[good["id"]]["stats"] == good["stats"]
    assert rows[damaged["id"]]["stats"] is None
    assert rows[damaged["id"]]["stats_basis"] == "at_import"


@pytest.mark.parametrize(
    "fault", ["missing", "foreign", "wrong_request", "wrong_target", "wrong_instance"]
)
def test_import_history_rejects_partial_or_rebound_snapshot(env, fault):
    app, c, _ = env
    group = commit(c, request_body(sample("shared"), sample("second")))
    clean = commit(c, request_body(sample("shared", reply="还在等待确认。")))
    with app.state.connect(write=True) as db:
        if fault == "missing":
            db.execute(
                "DELETE FROM cap_links WHERE batch=? AND request_id='shared'",
                (group["id"],),
            )
        elif fault == "foreign":
            db.execute(
                "UPDATE cap_links SET sample=? WHERE batch=? AND request_id='shared'",
                (clean["first_sample"], group["id"]),
            )
        elif fault == "wrong_request":
            db.execute(
                "UPDATE cap_links SET request_id='orphan' WHERE batch=? AND request_id='shared'",
                (group["id"],),
            )
        elif fault == "wrong_instance":
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.target_instance_id','elsewhere') WHERE id=?",
                (group["first_sample"],),
            )
        else:
            db.execute(
                "UPDATE cap_imports SET target='service' WHERE id=?", (group["id"],)
            )
    assert [r["id"] for r in _history(c)["imports"]] == [clean["id"]]
    assert group["id"] not in str(_history(c, before_import=group["id"])["imports"])


def test_import_history_reaches_older_batches_without_mixing_pages(env):
    app, c, other = env
    groups = [commit(c, request_body(sample(f"sample-{i}"))) for i in range(52)]
    with app.state.connect(write=True) as db:
        db.execute("DELETE FROM cap_links WHERE batch=?", (groups[20]["id"],))
    first = _history(c)
    assert len(first["imports"]) == 50
    assert first["next_import"] == first["imports"][-1]["id"] == groups[1]["id"]
    late = commit(c, request_body(sample("late")))
    tail = _history(c, before_import=first["next_import"])
    assert [row["id"] for row in tail["imports"]] == [groups[0]["id"]]
    assert tail["next_import"] is None and not tail["imports_stale"]
    assert late["id"] not in str(tail["imports"])
    assert _history(other, before_import=first["next_import"])["imports_stale"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id=?",
            (groups[1]["first_sample"],),
        )
    discarded = _history(c, before_import=first["next_import"])
    assert (
        discarded["imports_stale"]
        and not discarded["imports"]
        and discarded["next_import"] is None
    )
    assert [r["id"] for r in _history(c)["imports"]][-1] == groups[2]["id"]


def test_import_history_never_attributes_snapshot_to_replaced_target(env):
    app, c, _ = env
    earlier = commit(c, request_body(sample("T-1")))
    assert _history(c)["imports"][0]["id"] == earlier["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET created_at='2032-01-01',name='新绑定' WHERE tenant='jc' AND id='booking'"
        )
    current = commit(c, request_body(sample("T-1")))
    assert current["id"] != earlier["id"]
    assert [b["id"] for b in _history(c)["imports"]] == [current["id"]]


@pytest.mark.parametrize(
    "fault",
    [
        "drift",
        "duplicate_key",
        "missing_audit",
        "duplicate_audit",
        "damaged_audit",
        "foreign_audit",
    ],
)
def test_import_history_checks_original_statistics_before_display(env, fault):
    app, c, _ = env
    good = commit(c, request_body(sample("other")))
    damaged = commit(c, request_body(sample("stale")))
    args = (damaged["id"],)
    with app.state.connect(write=True) as db:
        if fault == "drift":
            assert damaged["stats"]["false_claims"] == 1
            db.execute(
                "UPDATE cap_imports SET stats=json_set(stats,'$.false_claims',0) WHERE id=?",
                args,
            )
        elif fault == "duplicate_key":
            db.execute(
                "UPDATE cap_imports SET stats=? WHERE id=?",
                ('{"eligible":0,' + json.dumps(damaged["stats"])[1:], *args),
            )
        elif fault == "duplicate_audit":
            db.execute(
                "INSERT INTO events(tenant, actor, role, action, resource, detail, created_at) SELECT tenant, actor, role, action, resource, detail, created_at FROM events WHERE action='snapshot.import' AND resource=?",
                args,
            )
        elif fault == "missing_audit":
            db.execute(
                "DELETE FROM events WHERE action='snapshot.import' AND resource=?", args
            )
        elif fault == "damaged_audit":
            db.execute(
                "UPDATE events SET detail='{' WHERE action='snapshot.import' AND resource=?",
                args,
            )
        else:
            db.execute(
                "UPDATE events SET tenant='elsewhere' WHERE action='snapshot.import' AND resource=?",
                args,
            )
    rows = {r["id"]: r for r in _history(c)["imports"]}
    assert rows[good["id"]]["stats"] == good["stats"]
    assert rows[damaged["id"]]["stats"] is None


@pytest.mark.parametrize("fault", ["none", "changed_mode", "changed_instance"])
def test_import_history_respects_both_target_and_effective_mode(env, fault):
    app, c, _ = env
    _, baseline = _discovery(c)
    existing = commit(c, request_body(sample("internal")))

    def tenant_mode(mode):
        with app.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))

    tenant_mode("io")
    data = request_body(sample("io-only"))
    check = preview(c, data)
    assert check["mode"] == "io"
    item = commit(c, data)
    assert commit(c, data)["duplicate"]
    saved = c.post(
        ROOT + "/imports/receipt",
        json=dict(data, preview_digest=check["preview_digest"]),
    ).json()
    assert saved["status"] == "recorded" and saved["id"] == item["id"]
    if fault == "changed_mode":
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.source_mode','io') WHERE id=?",
                (existing["first_sample"],),
            )
    if fault == "changed_instance":
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE targets SET created_at='2030-01-02' WHERE tenant='jc' AND id='booking'"
            )
        assert not _history(c)["imports"]
        return
    rows = _history(c)["imports"]
    assert [x["id"] for x in rows] == [item["id"]]
    assert rows[0]["stats"] == {
        "requests": 1,
        "eligible": 0,
        "false_claims": 0,
        "conflicts": 0,
        "unknown": 1,
    }
    tenant_mode("full")
    restored = _history(c)["imports"]
    assert restored[0] == rows[0]
    assert len(restored) == (1 if fault == "changed_mode" else 2)
    systems, missing = _discovery(c)
    assert systems["booking"]["samples"] == len(restored)
    assert systems["booking"]["evidence"] == (0 if fault == "changed_mode" else 1)
    assert missing == baseline + (fault == "changed_mode")


def _restricted_mapping():
    # The mapping editor omits event/rule fields when the tenant is IO-only.
    return dict(
        request_body(sample("mode-switch", user="预约")),
        mapping={k: k for k in ("request_id", "user", "reply", "replied_at")},
    )


def _switch_mode(app, mode):
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))


def _lookup_or_submit(c, data, digest, *, submit):
    action = "commit" if submit else "receipt"
    body = dict(data, preview_digest=digest)
    if submit:
        body["confirmed_mapping"] = True
    return c.post(ROOT + "/imports/" + action, json=body)


@pytest.mark.parametrize("first,second", [("full", "io"), ("io", "full")])
@pytest.mark.parametrize("saved", [True, False])
def test_import_mode_switch_invalidates_identical_mapping(env, first, second, saved):
    app, c, other = env
    data = _restricted_mapping()
    _switch_mode(app, first)
    start = preview(c, data)
    assert start["mode"] == first
    previous = commit(c, data) if saved else None
    _switch_mode(app, second)
    fresh = preview(c, data)
    assert fresh["mode"] == second and fresh["stats"] == start["stats"]
    for submit in (False, True):
        stale = _lookup_or_submit(c, data, start["preview_digest"], submit=submit)
        assert stale.status_code == 409
    assert fresh["preview_digest"] != start["preview_digest"]
    result = _lookup_or_submit(c, data, fresh["preview_digest"], submit=False)
    assert result.json() == {"status": "unconfirmed"}
    current = commit(c, data)
    assert not current["duplicate"] and (
        not previous or previous["id"] != current["id"]
    )
    assert commit(c, data)["id"] == current["id"]
    assert (
        _lookup_or_submit(c, data, fresh["preview_digest"], submit=False).json()["id"]
        == current["id"]
    )
    assert current["id"] in {item["id"] for item in _history(c)["imports"]}
    _switch_mode(app, first)
    if saved:
        retry = commit(c, data)
        assert retry["duplicate"] and retry["id"] == previous["id"]
    assert not _history(other)["imports"]
    with app.state.connect() as db:
        assert db.execute(
            "SELECT count(*) FROM cap_imports WHERE tenant='jc'"
        ).fetchone()[0] == 1 + int(saved)


def _prior_import_keys(app, data, mode):
    from fdg.cap_alignment import digest
    from fdg.capabilities import ImportBody, _prepare, _target, _target_fingerprint

    args = ImportBody(**data)
    with app.state.connect() as db:
        view, cases = _prepare(args, {"tenant": "jc", "mode": mode}, db, True)
        before_binding = digest(
            [
                "jc",
                _target(db, "jc", args.target),
                view["mapping"],
                args.status_map,
                cases,
                "booking@1",
            ]
        )
        old_bound = digest([before_binding, _target_fingerprint(db, "jc", args.target)])
    return before_binding, old_bound


@pytest.mark.parametrize("old_mode", ["io", "full"])
@pytest.mark.parametrize("bound", [True, False])
def test_import_mode_switch_retries_only_matching_old_snapshot(env, old_mode, bound):
    app, c, _ = env
    data = _restricted_mapping()
    _switch_mode(app, old_mode)
    legacy, previous = _prior_import_keys(app, data, old_mode)
    old = commit(c, data)
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE cap_imports SET fingerprint=?,
               mapping=CASE WHEN ? THEN mapping ELSE json_remove(mapping,'$.target_digest') END
               WHERE tenant='jc' AND id=?""",
            (previous if bound else legacy, bound, old["id"]),
        )
    assert commit(c, data)["id"] == old["id"]
    if bound:
        for submit in (False, True):
            assert (
                _lookup_or_submit(c, data, previous, submit=submit).json()["id"]
                == old["id"]
            )
    _switch_mode(app, "io" if old_mode == "full" else "full")
    for submit in (False, True):
        assert _lookup_or_submit(c, data, previous, submit=submit).status_code == 409
    current = preview(c, data)["preview_digest"]
    assert _lookup_or_submit(c, data, current, submit=False).json() == {
        "status": "unconfirmed"
    }
    new = commit(c, data)
    assert new["id"] != old["id"] and not new["duplicate"]
    _switch_mode(app, old_mode)
    assert commit(c, data)["id"] == old["id"]


def test_import_mode_switch_rejects_uncommitted_pre_upgrade_preview(env):
    app, c, _ = env
    data = _restricted_mapping()
    _, previous = _prior_import_keys(app, data, "full")
    for submit in (False, True):
        assert _lookup_or_submit(c, data, previous, submit=submit).status_code == 409
    assert not _history(c)["imports"]


@pytest.mark.parametrize(
    "fault",
    ["digest", "target", "mode", "instance", "io_trace", "mapping", "missing_binding"],
)
def test_import_mode_switch_rechecks_receipt_against_original_binding(env, fault):
    app, c, _ = env
    if fault == "io_trace":
        _switch_mode(app, "io")
    data = _restricted_mapping()
    token = preview(c, data)["preview_digest"]
    item = commit(c, data)
    with app.state.connect(write=True) as db:
        stmt = {
            "digest": "UPDATE cap_imports SET mapping=json_set(mapping,'$.target_digest','other') WHERE id=?",
            "target": "UPDATE cap_imports SET target='service' WHERE id=?",
            "mode": "UPDATE samples SET meta=json_set(meta,'$.source_mode','io') WHERE id=?",
            "instance": "UPDATE samples SET meta=json_set(meta,'$.target_instance_id','service') WHERE id=?",
            "io_trace": """UPDATE samples SET trace='{"events":[]}' WHERE id=?""",
            "mapping": "UPDATE cap_imports SET mapping='{' WHERE id=?",
            "missing_binding": "UPDATE cap_imports SET mapping=json_remove(mapping,'$.target_digest') WHERE id=?",
        }[fault]
        key = item["first_sample"] if "UPDATE samples" in stmt else item["id"]
        assert db.execute(stmt, (key,)).rowcount == 1
    for submit in (False, True):
        assert _lookup_or_submit(c, data, token, submit=submit).status_code == 409
    with app.state.connect() as db:
        assert (
            db.execute("SELECT count(*) FROM cap_imports WHERE tenant='jc'").fetchone()[
                0
            ]
            == 1
        )


@pytest.mark.parametrize("fault", ["reinstalled", "unlinked", "wrong_binding"])
def test_import_mode_switch_graph_tools_and_impact_follow_snapshot(env, fault):
    app, c, _ = env
    first = commit(c, request_body(sample("prior", environment="test")))
    sid = first["first_sample"]

    def graph(selected):
        response = c.get(ROOT + "/ontology", params={"sample_id": selected})
        assert response.status_code == 200
        return response.json()

    def tool(key):
        return c.post(ROOT + "/tools/" + key + "/invoke", json={"sample_id": sid})

    assert tool("receipts").json()["output"]["events"]
    assert graph(sid)["evidence"]["mode"] == "full"
    with app.state.connect(write=True) as db:
        if fault == "reinstalled":
            db.execute(
                "UPDATE targets SET created_at='2031-01-01' WHERE tenant='jc' AND id='booking'"
            )
        elif fault == "unlinked":
            db.execute(
                "DELETE FROM cap_links WHERE tenant='jc' AND batch=?", (first["id"],)
            )
        else:
            db.execute(
                "UPDATE cap_imports SET mapping=json_set(mapping,'$.target_digest','prior') WHERE tenant='jc' AND id=?",
                (first["id"],),
            )
    other = commit(c, request_body(sample("current", environment="test")))
    current = graph(other["first_sample"])
    choices = {item["id"]: item for item in current["items"]}
    assert "scope" not in choices[sid]
    assert choices[other["first_sample"]]["scope"]["target"] == "booking"
    assert current["impact_scope"]["global"] == 1
    assert [entry["request_id"] for entry in current["impact_scope"]["items"]] == [
        "current"
    ]
    old = graph(sid)
    assert old["evidence"]["mode"] == "io" and not old["evidence"]["events"]
    assert "impact_scope" not in old
    assert tool("receipts").status_code == tool("alignment").status_code == 409
    assert tool("turns").status_code == 200


def _receipt_tool_binding(c):
    return next(
        tool["binding_digest"]
        for tool in _history(c)["plugins"]
        if tool["id"] == "receipts" and tool["ready"]
    )


def _source_change(app):
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                """UPDATE targets SET config=json_set(config,'$.source','new-source')
               WHERE tenant='jc' AND id='booking'"""
            ).rowcount
            == 1
        )


def test_explicit_historical_receipts_require_current_tool_and_preserve_projection(env):
    app, c, other = env
    batch = commit(c, request_body(sample("snapshot"), sample("sibling")))
    sid = batch["first_sample"]
    url = ROOT + "/tools/receipts/invoke"
    original = _receipt_tool_binding(c)

    def evidence():
        result = c.get(
            ROOT + "/ontology", params={"batch": batch["id"], "sample_id": sid}
        ).json()
        return result["evidence"]

    assert "historical_receipts" not in evidence()
    _source_change(app)
    assert (
        c.post(url, json={"sample_id": sid, "expected_binding": original}).status_code
        == 409
    )
    current = _receipt_tool_binding(c)
    assert original != current
    e = evidence()
    assert e.get("historical_receipts") is True
    assert e["mode"] == "io" and not e["events"] and e["status_at_reply"] == "UNKNOWN"
    assert e["false_claim"] is None and not e["rule_id"]
    assert batch["id"] not in str(_history(c)["imports"])
    assert _discovery(c)[0]["booking"]["evidence"] == 0
    group = next(
        x
        for x in c.get("/api/dashboard/sample-groups?dimension=origin").json()
        if x["bucket"] == "import"
    )
    assert group["known"] == 0
    historical = {
        "sample_id": sid,
        "expected_binding": current,
        "historical_receipts": True,
    }
    for params in (
        {"sample_id": sid, "expected_binding": current},
        dict(historical, expected_binding=None),
        dict(historical, expected_binding=original),
    ):
        assert c.post(url, json=params).status_code == 409
    assert (
        c.post(url, json=dict(historical, historical_receipts="true")).status_code
        == 422
    )
    for tool in ("turns", "alignment"):
        assert (
            c.post(
                ROOT + f"/tools/{tool}/invoke",
                json={"sample_id": sid, "historical_receipts": True},
            ).status_code
            == 409
        )
    assert other.post(url, json=historical).status_code in (403, 404)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.invoke'"
            ).fetchone()[0]
            == 0
        )
        mapping = db.execute(
            "SELECT mapping FROM cap_imports WHERE id=?", (batch["id"],)
        ).fetchone()[0]
        assert '"industry"' not in mapping and '"local"' not in mapping
    result = c.post(url, json=historical)
    assert result.status_code == 200
    data = result.json()
    assert data["historical_receipts"] and data["binding_digest"] == current
    assert (
        data["mode"] == "snapshot_only"
        and data["external_calls"] == 0
        and not data["external_verified"]
    )
    assert list(data["output"]) == ["events"]
    assert [event["status"] for event in data["output"]["events"]] == [
        "PENDING",
        "CONFIRMED",
    ]
    assert evidence() == e
    with app.state.connect() as db:
        audit = db.execute(
            "SELECT detail FROM events WHERE action='tool.invoke'"
        ).fetchall()
        assert (
            len(audit) == 1 and json.loads(audit[0][0])["historical_receipts"] is True
        )
        assert "CONFIRMED" not in audit[0][0]
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE targets SET config=json_set(config,'$.source','local') WHERE tenant='jc' AND id='booking'"""
        )
    assert c.post(url, json=historical).status_code == 409
    assert (
        c.post(url, json=dict(historical, expected_binding=original)).status_code == 409
    )
    normal = c.post(url, json={"sample_id": sid, "expected_binding": original}).json()
    assert "historical_receipts" not in normal and normal["output"] == data["output"]


@pytest.mark.parametrize(
    "fault",
    [
        "replaced",
        "other_config",
        "missing_source",
        "target_mode",
        "tenant_mode",
        "missing_binding",
        "changed_binding",
        "missing_proof",
        "wrong_link",
        "sample_revision",
        "changed_trace",
        "changed_chat",
        "missing_sibling",
        "registry",
        "disabled",
    ],
)
def test_explicit_historical_receipts_recheck_before_read(env, fault):
    app, c, _ = env
    data = request_body(
        sample(
            "past",
            events=[dict(PENDING, source_event_id="event1", source_revision="rev1")],
        ),
        sample("second"),
    )
    saved = commit(c, data)
    sid = saved["first_sample"]
    _source_change(app)

    def available():
        graph = c.get(ROOT + "/ontology", params={"sample_id": sid})
        assert graph.status_code == 200
        return graph.json()["evidence"].get("historical_receipts", False)

    assert available() is True
    prior = _receipt_tool_binding(c)
    changes = {
        "replaced": "UPDATE targets SET created_at='2031-02-03' WHERE tenant='jc' AND id='booking'",
        "other_config": "UPDATE targets SET config=json_set(config,'$.industry','another') WHERE tenant='jc' AND id='booking'",
        "missing_source": "UPDATE targets SET config=json_remove(config,'$.source') WHERE tenant='jc' AND id='booking'",
        "target_mode": "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'",
        "tenant_mode": "UPDATE tenants SET mode='io' WHERE id='jc'",
        "missing_binding": "UPDATE cap_imports SET mapping=json_remove(mapping,'$.target_digest') WHERE id=:batch",
        "changed_binding": "UPDATE cap_imports SET mapping=json_set(mapping,'$.target_digest','updated') WHERE id=:batch",
        "missing_proof": "UPDATE cap_imports SET mapping=json_remove(mapping,'$.receipt_history') WHERE id=:batch",
        "wrong_link": "UPDATE cap_links SET request_id='wrong' WHERE sample=:sid",
        "sample_revision": "UPDATE samples SET revision=revision+1 WHERE id=:sid",
        "changed_trace": "UPDATE samples SET trace=json_set(trace,'$.events[0].status','CONFIRMED') WHERE id=:sid",
        "changed_chat": "UPDATE samples SET chat='[]' WHERE id=:sid",
        "missing_sibling": "DELETE FROM cap_links WHERE batch=:batch AND sample!=:sid",
        "registry": "UPDATE cap_source_events SET fingerprint='changed' WHERE tenant='jc' AND event_id='event1'",
        "disabled": "UPDATE cap_registry SET enabled=0 WHERE tenant='jc' AND id='receipts'",
    }
    with app.state.connect(write=True) as db:
        assert (
            db.execute(changes[fault], {"batch": saved["id"], "sid": sid}).rowcount == 1
        )
    assert not available()
    if fault not in ("tenant_mode", "target_mode", "disabled"):
        prior = _receipt_tool_binding(c)
    response = c.post(
        ROOT + "/tools/receipts/invoke",
        json={"sample_id": sid, "expected_binding": prior, "historical_receipts": True},
    )
    assert response.status_code in (403, 409)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.invoke'"
            ).fetchone()[0]
            == 0
        )


def test_directory_rebuild_only_replaces_unreadable_same_revision_and_retries_once(env):
    app, c, _ = env
    original = _draft_body(c)
    stored = c.post(DRAFTS, json=original).json()["saved_draft"]
    update = json.loads(json.dumps(original))
    update["patch"]["systems"][0]["name"] = "南区服务中心"
    update.update(repair_unverified=True, base_revision=1)

    def read():
        return c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]

    with app.state.connect(write=True) as db:
        proof = db.execute("SELECT fingerprints FROM cap_directory_drafts").fetchone()[
            0
        ]
        db.execute("UPDATE cap_directory_drafts SET fingerprints='{'")
    assert "patch" not in read()
    with app.state.connect(write=True) as db:
        db.execute("UPDATE cap_directory_drafts SET fingerprints=?", (proof,))
    assert c.post(DRAFTS, json=update).status_code == 409
    assert read() == stored
    with app.state.connect(write=True) as db:
        db.execute("UPDATE cap_directory_drafts SET fingerprints='{'")
    for bad in (
        {"base_revision": 0},
        {"base_revision": 2},
        {"platform": "branches"},
        {"model_version": "0123456789ab"},
    ):
        assert c.post(DRAFTS, json={**update, **bad}).status_code == 409
    assert (
        c.post(DRAFTS, json={**update, "repair_unverified": "true"}).status_code == 422
    )
    assert "patch" not in read()
    for _ in range(2):
        accepted = c.post(DRAFTS, json=update)
        assert accepted.status_code == 200 and accepted.json()["saved_draft"] == read()
    assert read() == dict(
        revision=2, model_version=stored["model_version"], patch=update["patch"]
    )
    assert c.post(DRAFTS, json={**update, "base_revision": 2}).status_code == 409
    assert (
        c.post(DRAFTS, json={**update, "patch": original["patch"]}).status_code == 409
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 2
        )


def test_directory_rebuild_blocks_older_catalog_and_absent_draft(env, monkeypatch):
    _, c, _ = env
    first = _draft_body(c)
    assert c.post(DRAFTS, json={**first, "repair_unverified": True}).status_code == 409
    assert "saved_draft" not in c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()
    old, _, current = _prior_draft(c, monkeypatch)
    assert (
        c.post(
            DRAFTS, json={**current, "patch": old["patch"], "repair_unverified": True}
        ).status_code
        == 409
    )
    assert (
        c.post(PREVIEW_MODELS, json=DRAFT_SCOPE).json()["saved_draft"]["revision"] == 1
    )
