"""Isolated, result-only evidence and explicit, revocable backfill."""

import json
from concurrent.futures import ThreadPoolExecutor

import pytest

from fdg.result_access import set_access
from tests.support import client_for, fresh_app
from tests.test_capabilities import (
    LATE,
    PENDING,
    ROOT,
    TIME,
    commit,
    preview,
    request_body,
    sample,
)
from tests.test_optimization import ok
from tests.test_result_grant_closure import BODY, change


@pytest.fixture(params=["hl", "jc"])
def ctx(request):
    app = fresh_app()
    t = request.param
    try:
        with app.state.connect(write=True) as db:
            set_access(db, t, True)
        with client_for(app, "admin", t) as admin, client_for(app, "fde", t) as fde:
            bound = ok(admin.post("/api/targets", json=BODY))
            yield app, t, admin, fde, bound
    finally:
        app.state.tmpdir.cleanup()


def data(src, rid="RES-1", events=None, **kw):
    return request_body(
        sample(
            rid,
            user="预约",
            environment="test",
            events=[LATE, PENDING] if events is None else events,
            **kw,
        ),
        target=src["id"],
    )


def graph(c, sid):
    return ok(c.get(ROOT + "/ontology", params={"sample_id": sid}))["evidence"]


def confirm(c, payload, digest):
    return c.post(
        ROOT + "/imports/commit",
        json=dict(payload, confirmed_mapping=True, preview_digest=digest),
    )


def test_authorized_result_is_separate_from_trace_and_policy(ctx):
    app, t, admin, c, src = ctx
    payload = data(src)
    view = preview(c, payload)
    assert view["mode"] == "result" and view["stats"]["false_claims"] == 1
    assert view["cases"][0]["status"] == "PENDING" and "events" not in view["cases"][0]
    assert "rule-private" not in str(view)
    batch = commit(c, payload)
    assert commit(c, payload)["duplicate"]
    sid = batch["first_sample"]
    e = graph(c, sid)
    assert (
        e["mode"] == "result"
        and e["result_check"]["status_at_reply"] == "PENDING"
        and e["false_claim"] is True
    )
    assert e["events"] == e["evidence_refs"] == [] and not e["rule_id"]
    assert admin.get(ROOT + "/ontology", params={"sample_id": sid}).status_code == 403
    other = client_for(app, "fde", "jc" if t == "hl" else "hl")
    assert other.get(ROOT + "/ontology", params={"sample_id": sid}).status_code == 404
    for tid in ("receipts", "alignment"):
        assert c.post(
            ROOT + "/tools/" + tid + "/invoke", json={"sample_id": sid}
        ).status_code in (403, 404, 409)
    with app.state.connect() as db:
        row = db.execute(
            "SELECT trace,meta,tags FROM samples WHERE tenant=? AND id=?", (t, sid)
        ).fetchone()
        assert (
            json.loads(row["trace"]) == {}
            and json.loads(row["meta"])["status"] == "UNKNOWN"
        )
        assert "误报" not in row["tags"] and "PENDING" not in row["meta"]
    r = ok(c.post("/api/optimization", json={"sample_ids": [sid]}))
    assert (
        r["state"] == "handoff"
        and r["baseline"]["known"] == 0
        and r["evidence_requests"]
    )


def test_result_revoke_hides_stats_old_reads_and_invalidates_prior_preview(ctx):
    app, t, admin, c, src = ctx
    payload = data(src)
    original = preview(c, payload)
    b = commit(c, payload)
    sid = b["first_sample"]
    probe = dict(payload, preview_digest=original["preview_digest"])
    path = ROOT + "/imports/receipt"
    assert ok(c.post(path, json=probe))["id"] == b["id"]
    off = ok(change(admin, src, False))
    assert c.post(path, json=probe).status_code == 403
    assert c.post(ROOT + "/imports/preview", json=payload).status_code == 403
    assert confirm(c, payload, original["preview_digest"]).status_code == 403
    e = graph(c, sid)
    assert (
        e["result_source"]
        and e["mode"] == "io"
        and "result_check" not in e
        and "PENDING" not in str(e)
    )
    assert b["id"] not in str(ok(c.get(ROOT + "/catalog"))["imports"])
    ok(change(admin, off, True))
    assert confirm(c, payload, original["preview_digest"]).status_code == 409
    assert c.post(path, json=probe).status_code == 409
    assert "result_check" not in graph(c, sid)
    with app.state.connect(write=True) as db:
        set_access(db, t, False)
    assert c.post(ROOT + "/imports/preview", json=payload).status_code == 403


def test_result_unknown_and_conflicting_events_never_supply_internal_data(ctx):
    _, _, _, c, src = ctx
    for idx, events in enumerate(
        ([], [LATE], [PENDING, dict(PENDING, status="CONFIRMED")])
    ):
        sid = commit(c, data(src, "GAP-" + str(idx), events))["first_sample"]
        e = graph(c, sid)
        assert (
            e["mode"] == "result"
            and e["status_at_reply"] == "UNKNOWN"
            and e["false_claim"] is None
        )
    for extra in (
        {"trace": {"secret": "no"}},
        {"checkpoints": []},
        {"internal_state": "unsafe"},
    ):
        denied = preview(c, data(src, **extra))
        assert denied["blocked"] and "preview_digest" not in denied
    bad = data(src, events=[dict(PENDING, environment="prod")])
    assert "blocked" in preview(c, bad)
    csv = {
        "format": "csv",
        "target": src["id"],
        "content": "request_id,reply,replied_at,status,occurred_at,observed_at\nCSV-1,已预约成功。,"
        + TIME
        + ",CONFIRMED,"
        + TIME
        + ","
        + TIME,
    }
    assert graph(c, commit(c, csv)["first_sample"])["status_at_reply"] == "CONFIRMED"


def test_result_supplement_is_anchored_idempotent_and_does_not_duplicate_work(ctx):
    app, t, _, c, src = ctx
    batch = commit(c, data(src, events=[]))
    sid = batch["first_sample"]

    def fill(**kw):
        return request_body(
            dict(
                {
                    "sample_id": sid,
                    "sample_revision": 1,
                    "replied_at": TIME,
                    "request_id": "RES-1",
                    "environment": "test",
                    "events": [PENDING],
                },
                **kw,
            ),
            target=src["id"],
        )

    for edit in (
        {"sample_revision": 2},
        {"environment": "wrong"},
        {"request_id": "OTHER"},
        {"replied_at": "2026-12-19T10:04:19+08:00"},
    ):
        bad = c.post(ROOT + "/imports/preview", json=fill(**edit))
        assert bad.status_code == 409
    form = fill()
    token = preview(c, form)["preview_digest"]
    probe = dict(form, preview_digest=token)
    path = ROOT + "/imports/receipt"
    assert ok(c.post(path, json=probe)) == {"status": "unconfirmed"}
    with ThreadPoolExecutor(2) as pool:
        results = list(
            pool.map(
                lambda _: ok(confirm(client_for(app, "fde", t), form, token)), range(2)
            )
        )
    assert sorted(b["duplicate"] for b in results) == [False, True]
    receipt = ok(c.post(path, json=probe))
    assert receipt["id"] == batch["id"] and receipt["first_sample"] == sid
    assert receipt["status"] == "recorded" and receipt["preview_digest"] == token
    assert all(
        b["first_sample"] == sid and b["id"] == batch["id"] and b["supplement"]
        for b in results
    )
    assert graph(c, sid)["result_check"]["false_claim"] is True
    assert ok(c.get(ROOT + "/catalog"))["imports"][0]["stats"]["false_claims"] == 1
    assert (
        c.post(
            ROOT + "/imports/preview",
            json=fill(events=[dict(PENDING, status="CONFIRMED")]),
        ).status_code
        == 409
    )
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM samples WHERE tenant=? AND meta ->> '$.target_id'=?",
                (t, src["id"]),
            ).fetchone()[0]
            == 1
        )
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant=? AND id=?",
            (t, sid),
        )
    assert confirm(c, form, token).status_code == 404
    assert c.post(path, json=probe).status_code == 404


def test_supplement_and_retry_agree_with_current_batch(ctx):
    _, _, _, c, src = ctx
    original = data(src, events=[])
    first = commit(c, original)
    form = request_body(
        {
            "sample_id": first["first_sample"],
            "sample_revision": 1,
            "request_id": "RES-1",
            "replied_at": TIME,
            "environment": "test",
            "events": [PENDING],
        },
        target=src["id"],
    )
    assert preview(c, form).get("supplement") is True
    filled = commit(c, form)
    replay = commit(c, original)
    assert replay["duplicate"] and replay["id"] == first["id"]
    assert replay["first_sample"] == first["first_sample"]
    assert (
        replay["stats"]
        == filled["stats"]
        == ok(c.get(ROOT + "/catalog"))["imports"][0]["stats"]
    )
    assert replay["stats"]["false_claims"] == 1


def test_supplement_preserves_explicitly_unknown_claim(ctx):
    _, _, _, c, src = ctx
    b = commit(c, data(src, events=[], claim="unknown"))
    sid = b["first_sample"]
    assert graph(c, sid)["claim"] is None
    form = request_body(
        {
            "sample_id": sid,
            "sample_revision": 1,
            "environment": "test",
            "request_id": "RES-1",
            "replied_at": TIME,
            "events": [PENDING],
        },
        target=src["id"],
    )
    view = preview(c, form)
    assert view["cases"][0]["claim"] is None
    assert view["stats"]["eligible"] == view["stats"]["false_claims"] == 0
    committed = commit(c, form)
    e = graph(c, sid)
    assert committed["first_sample"] == sid and e["status_at_reply"] == "PENDING"
    assert e["claim"] is e["false_claim"] is None
    assert not e["result_check"]["eligible"]


def test_standard_business_states_cannot_be_reinterpreted_as_success(ctx):
    _, _, _, c, src = ctx
    for old in ("PENDING", " rejected ", "待确认", "已拒绝"):
        payload = dict(
            data(src, events=[dict(PENDING, status=old.strip())]),
            status_map={old: "CONFIRMED"},
        )
        draft = preview(c, payload)
        assert "blocked" in draft and "preview_digest" not in draft
    custom = dict(
        data(src, events=[dict(PENDING, status="WAITING_LOCAL")]),
        status_map={"WAITING_LOCAL": "PENDING"},
    )
    assert graph(c, commit(c, custom)["first_sample"])["status_at_reply"] == "PENDING"


def test_same_request_across_sources_cannot_cross_fill_replay_or_ai_scope(ctx):
    from tests.test_surface_scope_closure import model, propose

    app, tenant, admin, c, left = ctx
    right = ok(admin.post("/api/targets", json=dict(BODY, name="另一合成结果")))
    a = data(left, events=[])
    b = data(right, events=[dict(PENDING, status="CONFIRMED")])
    first, second = commit(c, a), commit(c, b)
    x, y = first["first_sample"], second["first_sample"]
    assert x != y
    paths = [propose(c, sid) for sid in (x, y)]
    restricted = {"evidence": "证据 · 仅可核对输入输出"}
    assert [model(c, p) for p in paths] == [restricted, restricted]
    fill = request_body(
        {
            "sample_id": x,
            "sample_revision": 1,
            "request_id": "RES-1",
            "environment": "test",
            "replied_at": TIME,
            "events": [PENDING],
        },
        target=left["id"],
    )
    assert (
        c.post(
            ROOT + "/imports/preview", json=dict(fill, target=right["id"])
        ).status_code
        == 409
    )
    original = preview(c, fill)["preview_digest"]
    assert ok(confirm(c, fill, original))["first_sample"] == x
    assert graph(c, x)["false_claim"] is True and graph(c, y)["false_claim"] is False
    ok(change(admin, left, False))
    assert confirm(c, fill, original).status_code == 403
    assert c.post(ROOT + "/imports/preview", json=a).status_code == 403
    assert "result_check" not in graph(c, x)
    assert graph(c, y)["status_at_reply"] == "CONFIRMED"
    assert commit(c, b)["first_sample"] == y
    assert [model(c, p) for p in paths] == [restricted, restricted]
    with client_for(app, "fde", "hl" if tenant == "jc" else "jc") as other:
        assert all(other.get(p).status_code == 404 for p in paths)
    batches = {r["id"] for r in ok(c.get(ROOT + "/catalog"))["imports"]}
    assert second["id"] in batches and first["id"] not in batches
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM samples WHERE tenant=? AND meta ->> '$.request_id'='RES-1'",
                (tenant,),
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize("origin", ["import", "supplement"])
def test_result_registry_drift_reconciles_graph_batch_and_model(ctx, origin):
    app, tenant, admin, c, first = ctx
    second = ok(admin.post("/api/targets", json=dict(BODY, name="另一套结果")))
    event = dict(PENDING, source_event_id="event-A", source_revision=11)
    original = data(first, events=[event] if origin == "import" else [])
    batch = commit(c, original)
    sid = batch["first_sample"]
    if origin == "supplement":
        form = request_body(
            dict(
                sample_id=sid,
                sample_revision=1,
                request_id="RES-1",
                replied_at=TIME,
                environment="test",
                events=[event],
            ),
            target=first["id"],
        )
        assert commit(c, form)["first_sample"] == sid
    other = commit(c, data(second, events=[event]))
    unnumbered = commit(c, data(first, "plain", events=[PENDING]))

    def check(known):
        e = graph(c, sid)
        assert e["mode"] == "result"
        assert e["status_at_reply"] == ("PENDING" if known else "UNKNOWN")
        assert e["false_claim"] is (True if known else None)
        assert e["evidence_quality"] == ("known" if known else "unknown")
        assert "event-A" not in str(e) and e["events"] == []
        assert graph(c, other["first_sample"])["status_at_reply"] == "PENDING"
        assert graph(c, unnumbered["first_sample"])["status_at_reply"] == "PENDING"
        imports = ok(c.get(ROOT + "/catalog"))["imports"]
        stats = next(b["stats"] for b in imports if b["id"] == batch["id"])
        assert stats["requests"] == 1
        assert stats["eligible"] == stats["false_claims"] == int(known)
        assert stats["unknown"] == int(not known)
        if tenant == "jc":
            models = ok(c.get(ROOT + "/discovery"))["systems"]
            systems = {s["id"]: s for s in models}
            assert systems[first["id"]]["samples"] == 2
            assert systems[first["id"]]["evidence"] == 1 + int(known)
            assert systems[second["id"]]["evidence"] == 1
            assert "event-A" not in str(models)
        else:
            assert c.get(ROOT + "/discovery").status_code == 403
        assert ok(c.get("/api/samples/" + sid))["sample"]["meta"]["status"] == "UNKNOWN"

    def change_event(field, value):
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    f"UPDATE cap_source_events SET {field}=? WHERE tenant=? AND target=?",
                    (value, tenant, first["id"]),
                ).rowcount
                == 1
            )

    with app.state.connect() as db:
        row = db.execute(
            "SELECT * FROM cap_source_events WHERE tenant=? AND target=?",
            (tenant, first["id"]),
        ).fetchone()
        original_check = db.execute(
            "SELECT verdict FROM cap_result_checks WHERE tenant=? AND sample=?",
            (tenant, sid),
        ).fetchone()[0]
    check(True)
    for key, value in (
        ("revision", "12"),
        ("event_id", "event-B"),
        ("request_id", "RES-2"),
        ("environment", "staging"),
        ("fingerprint", "drifted"),
    ):
        change_event(key, value)
        check(False)
        change_event(key, row[key])
        check(True)
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT verdict FROM cap_result_checks WHERE tenant=? AND sample=?",
                (tenant, sid),
            ).fetchone()[0]
            == original_check
        )
    paused = ok(change(admin, first, False))
    assert "result_check" not in graph(c, sid)
    ok(change(admin, paused, True))
    assert "result_check" not in graph(c, sid)
    assert graph(c, other["first_sample"])["status_at_reply"] == "PENDING"


def _assert_batch_isolated(c, original, token, broken, other):
    visible = {b["id"]: b["stats"] for b in ok(c.get(ROOT + "/catalog"))["imports"]}
    assert broken["id"] not in visible
    assert visible[other["id"]] == other["stats"]
    assert graph(c, other["first_sample"])["status_at_reply"] == "CONFIRMED"
    assert confirm(c, original, token).status_code == 409
    lookup = {**original, "preview_digest": token}
    assert c.post(ROOT + "/imports/receipt", json=lookup).status_code == 409


@pytest.mark.parametrize(
    "raw",
    [
        '{"requests":',
        '{"requests":true}',
        '{"requests":1.0}',
        '{"requests":2,"requests":1}',
    ],
)
def test_damaged_result_batch_total_isolated_from_readable_neighbors(ctx, raw):
    app, tenant, _, c, src = ctx
    original = data(src, events=[PENDING])
    token = preview(c, original)["preview_digest"]
    batch = commit(c, original)
    other = commit(c, data(src, "OTHER", [dict(PENDING, status="CONFIRMED")]))

    def replace_total(value):
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE cap_imports SET stats=? WHERE tenant=? AND id=?",
                    (value, tenant, batch["id"]),
                ).rowcount
                == 1
            )

    replace_total(raw)
    _assert_batch_isolated(c, original, token, batch, other)
    # A bad batch count doesn't erase a separately anchored, valid verdict.
    assert graph(c, batch["first_sample"])["false_claim"] is True
    # An older count-only cache is sufficient. Derive all rates from the checks.
    replace_total('{"requests":1}')
    assert ok(confirm(c, original, token))["stats"] == batch["stats"]
    visible = {b["id"]: b["stats"] for b in ok(c.get(ROOT + "/catalog"))["imports"]}
    assert visible[batch["id"]] == batch["stats"]


@pytest.mark.parametrize(
    "fault",
    [
        "truncated",
        "null",
        "missing_eligible",
        "missing_false_claim",
        "missing_status_at_reply",
        "missing_quality",
        "missing_reason",
        "numeric_eligible",
        "numeric_false_claim",
        "string_eligible",
        "wrong_claim",
        "wrong_quality",
        "invalid_receipts",
    ],
)
def test_damaged_result_verdict_hidden_on_history_graph_and_retry(ctx, fault):
    app, tenant, _, c, src = ctx
    original = data(src, events=[])
    token = preview(c, original)["preview_digest"]
    batch = commit(c, original)
    sid = batch["first_sample"]
    form = request_body(
        {
            "sample_id": sid,
            "sample_revision": 1,
            "request_id": "RES-1",
            "environment": "test",
            "replied_at": TIME,
            "events": [PENDING],
        },
        target=src["id"],
    )
    supplement = preview(c, form)["preview_digest"]
    filled = ok(confirm(c, form, supplement))
    other = commit(c, data(src, "OTHER", [dict(PENDING, status="CONFIRMED")]))
    with app.state.connect(write=True) as db:
        raw = db.execute(
            "SELECT verdict FROM cap_result_checks WHERE tenant=? AND sample=?",
            (tenant, sid),
        ).fetchone()[0]
        item = json.loads(raw)
        assert "_receipts" not in item and item["false_claim"] is True
        if fault.startswith("missing_"):
            del item[fault.removeprefix("missing_")]
        elif fault not in ("truncated", "null"):
            item.update(
                {
                    "numeric_eligible": {"eligible": 1},
                    "numeric_false_claim": {"false_claim": 1},
                    "string_eligible": {"eligible": "true"},
                    "wrong_claim": {"false_claim": False},
                    "wrong_quality": {"quality": "ambiguous"},
                    "invalid_receipts": {"_receipts": None},
                }[fault]
            )
        invalid = {"truncated": "{", "null": "null"}.get(fault, json.dumps(item))
        db.execute(
            "UPDATE cap_result_checks SET verdict=? WHERE tenant=? AND sample=?",
            (invalid, tenant, sid),
        )

    _assert_batch_isolated(c, original, token, batch, other)
    evidence = graph(c, sid)
    assert "result_check" not in evidence
    assert evidence["status_at_reply"] == "UNKNOWN" and evidence["false_claim"] is None
    assert confirm(c, form, supplement).status_code == 409
    assert (
        c.post(
            ROOT + "/imports/receipt", json={**form, "preview_digest": supplement}
        ).status_code
        == 409
    )
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "SELECT verdict FROM cap_result_checks WHERE tenant=? AND sample=?",
                (tenant, sid),
            ).fetchone()[0]
            == invalid
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant=? AND action='result.supplement'",
                (tenant,),
            ).fetchone()[0]
            == 1
        )
        db.execute(
            "UPDATE cap_result_checks SET verdict=? WHERE tenant=? AND sample=?",
            (raw, tenant, sid),
        )
    assert graph(c, sid)["false_claim"] is True
    retry = ok(confirm(c, form, supplement))
    assert retry["duplicate"] and retry["stats"] == filled["stats"]


def test_damaged_result_sibling_does_not_prevent_independent_fill(ctx):
    app, tenant, _, c, src = ctx
    original = request_body(
        sample("A", user="预约", environment="test", events=[]),
        sample("B", user="预约", environment="test", events=[PENDING]),
        target=src["id"],
    )
    batch = commit(c, original)
    sid = batch["first_sample"]
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE cap_result_checks SET verdict='{}' WHERE tenant=? AND batch=? AND sample!=?",
                (tenant, batch["id"], sid),
            ).rowcount
            == 1
        )
    form = request_body(
        {
            "sample_id": sid,
            "sample_revision": 1,
            "request_id": "A",
            "environment": "test",
            "replied_at": TIME,
            "events": [PENDING],
        },
        target=src["id"],
    )
    for duplicate in (False, True):
        receipt = commit(c, form)
        assert receipt["duplicate"] is duplicate and receipt["id"] == batch["id"]
        assert "stats" not in receipt
    assert graph(c, sid)["false_claim"] is True
    assert batch["id"] not in {r["id"] for r in ok(c.get(ROOT + "/catalog"))["imports"]}
