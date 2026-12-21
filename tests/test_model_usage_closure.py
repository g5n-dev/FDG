"""A credible late or oversized receipt must not vanish behind a zero settlement."""

from concurrent.futures import ThreadPoolExecutor

import pytest

from fdg import cap_models
from fdg.main import create_app
from tests.support import client_for
from tests.test_model_recovery_closure import API, counts, desk as model_desk, events
from tests.test_optimization import ok

desk = model_desk


def late(app, admin, amount):
    with app.state.connect(write=True) as db:
        row = db.execute("SELECT id FROM cap_ledger WHERE status='pending'").fetchone()
        assert row
        db.execute(
            "UPDATE cap_ledger SET created_at='2020-01-01T00:00:00+00:00' WHERE id=?",
            (row[0],),
        )
    ok(admin.post(API + "/settle", json=dict(reservation=row[0], actual=amount)))
    return row[0]


@pytest.mark.parametrize("reported,prior", [(27, 0), (18, 19), (551, None), (1200, 0)])
def test_verified_late_or_oversized_receipt_reopens_only_the_original_ledger(
    desk, monkeypatch, reported, prior
):
    app, path, fde, admin, body = desk
    calls = []

    def provider(*args):
        calls.append(1)
        if prior is not None:
            late(app, admin, prior)
        return "仅在合成适配器出现", reported

    monkeypatch.setattr(cap_models, "_local_completion", provider)
    result = ok(fde.post(API + "/infer", json=body))
    assert result["status"] == "unconfirmed" and result.get("reported") == reported
    assert "output" not in result
    rid = result["reservation"]
    with client_for(create_app(path, testing=True)) as resumed:
        for endpoint in ("/receipt", "/infer"):
            receipt = ok(resumed.post(API + endpoint, json=body))
            assert receipt["reservation"] == rid and receipt["reported"] == reported
            assert (
                receipt["status"] == "unconfirmed" and receipt["prior_actual"] == prior
            )
        assert calls == [1]
        [entry] = ok(admin.get(API + "?open_only=true"))["ledger"]
        assert (
            entry["id"] == rid
            and entry["reported"] == reported
            and entry["prior_actual"] == prior
        )
        assert entry["can_settle"] and entry["actual"] is None
        assert counts(resumed, body["model_id"]) == (entry["reserved"], 0, 0)
        assert (
            resumed.post(
                API + "/infer", json={**body, "operation_id": "another-try"}
            ).status_code
            == 409
        )
        assert calls == [1]
        claim = dict(reservation=rid, actual=reported, reported=reported)
        assert resumed.post(API + "/settle", json=claim).status_code == 403
        with client_for(app, "admin", "hl") as other:
            assert other.post(API + "/settle", json=claim).status_code == 404
        for stale in [
            dict(reservation=rid, actual=0),
            dict(reservation=rid, actual=reported),
            {**claim, "actual": 0},
            {**claim, "reported": reported + 1},
        ]:
            assert admin.post(API + "/settle", json=stale).status_code == 409
        with client_for(app, "admin") as peer, ThreadPoolExecutor(2) as pool:
            results = list(
                pool.map(
                    lambda client: ok(client.post(API + "/settle", json=claim)),
                    [peer, admin],
                )
            )
        assert sorted(r["duplicate"] for r in results) == [False, True]
        assert counts(resumed, body["model_id"]) == (
            0,
            reported,
            max(0, 1000 - reported),
        )
        assert ok(resumed.post(API + "/receipt", json=body))["actual"] == reported
        assert not ok(admin.get(API + "?open_only=true"))["ledger"]
        assert events(resumed, rid) == ["model.settle", "model.reconcile"] + (
            ["model.settle"] if prior is not None else []
        ) + ["model.reserve"]
        with app.state.connect() as db:
            assert not any(
                "仅在合成适配器出现" in str(tuple(r)) or body["text"] in str(tuple(r))
                for table in ["cap_ledger", "events"]
                for r in db.execute("SELECT * FROM " + table)
            )


def test_late_identical_amount_does_not_create_a_false_dispute(desk, monkeypatch):
    app, path, fde, admin, body = desk

    def provider(*args):
        late(app, admin, 27)
        return "本地合成", 27

    monkeypatch.setattr(cap_models, "_local_completion", provider)
    result = ok(fde.post(API + "/infer", json=body))
    assert result["status"] == "settled" and result["actual"] == 27
    assert events(fde, result["reservation"]) == ["model.settle", "model.reserve"]
    assert counts(fde, body["model_id"]) == (0, 27, 973)


def test_report_above_local_numeric_range_preserves_exact_evidence_and_blocks_only_its_plan(
    desk, monkeypatch
):
    app, path, fde, admin, body = desk
    total = 10**28 + 273
    monkeypatch.setattr(cap_models, "_local_completion", lambda *_: ("合成超限", total))
    receipt = ok(fde.post(API + "/infer", json=body))
    rid = receipt["reservation"]
    assert receipt["reported"] == str(total) and "output" not in receipt
    [entry] = ok(admin.get(API + "?open_only=true"))["ledger"]
    assert entry["reported"] == str(total) and not entry["can_settle"]
    assert (
        admin.post(API + "/settle", json={"reservation": rid, "actual": 0}).status_code
        == 409
    )
    assert (
        admin.post(
            API + "/settle",
            json={"reservation": rid, "actual": total, "reported": total},
        ).status_code
        == 422
    )
    assert counts(fde, body["model_id"]) == (entry["reserved"], 0, 0)
    other = {**body, "operation_id": "local-unchanged", "model_id": "local-rules"}
    assert ok(fde.post(API + "/infer", json=other))["status"] == "settled"
    assert counts(fde, "local-rules") == (0, 1, 9999)
    assert events(fde, rid) == ["model.reconcile", "model.reserve"]


def test_disputed_usage_survives_revocation_without_returning_a_provider_answer(
    desk, monkeypatch
):
    app, path, fde, admin, body = desk
    calls = []

    def provider(*args):
        calls.append(1)
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE memberships SET role='fde_summary' WHERE user_id='fde' AND tenant='jc'"
                ).rowcount
                == 1
            )
        return "合成不应回显的争议输出", 719

    monkeypatch.setattr(cap_models, "_local_completion", provider)
    response = fde.post(API + "/infer", json=body)
    assert (
        response.status_code == 401
        and "合成不应" not in response.text
        and "719" not in response.text
    )
    [entry] = ok(admin.get(API + "?open_only=true"))["ledger"]
    assert entry["reported"] == 719 and entry["can_settle"]
    assert counts(admin, body["model_id"])[2] == 0
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE memberships SET role='fde' WHERE user_id='fde' AND tenant='jc'"
            ).rowcount
            == 1
        )
    with client_for(app) as restored:
        receipt = ok(restored.post(API + "/infer", json=body))
        assert receipt["reported"] == 719 and receipt["reservation"] == entry["id"]
        assert "output" not in receipt and calls == [1]
        assert (
            ok(
                admin.post(
                    API + "/settle",
                    json={"reservation": entry["id"], "actual": 719, "reported": 719},
                )
            )["status"]
            == "settled"
        )
        assert counts(restored, body["model_id"]) == (0, 719, 281)


def test_estimated_and_reported_amounts_keep_their_source_after_restart(desk):
    app, path, fde, admin, _ = desk
    mid = ok(
        fde.post(
            API,
            json=dict(
                name="金额核对",
                model="claim-rules",
                unit="cents",
                quota=500,
                max_cents_per_call=7,
                terms_confirmed=True,
            ),
        )
    )["id"]
    request = dict(model_id=mid, operation_id="rule-price", text="申请待确认。")
    manual = dict(model_id=mid, operation_id="manual-price")
    trial = ok(fde.post(API + "/infer", json=request))
    assert trial["estimated"] and trial["actual"] == 7
    hold = ok(fde.post(API + "/reserve", json=manual))
    settlement = dict(reservation=hold["reservation"], actual=3)
    ok(fde.post(API + "/settle", json=settlement))
    assert ok(admin.post(API + "/settle", json=settlement))["duplicate"]
    assert counts(fde, mid) == (0, 10, 490)
    with client_for(create_app(path, testing=True)) as later:
        detailed = ok(later.post(API + "/receipt", json={**manual, "samples": 1}))
        assert detailed["estimated"] is False
        assert ok(later.post(API + "/receipt", json=manual)) == detailed
        for body, value, source, estimated in [
            (request, 7, "ceiling", True),
            (manual, 3, "manual", False),
        ]:
            rec = ok(later.post(API + "/receipt", json=body))
            rid = rec["reservation"]
            [row] = ok(later.get(API, params={"reservation": rid}))["ledger"]
            assert row["id"] == rid and events(later, rid) == [
                "model.settle",
                "model.reserve",
            ]
            for item in (row, rec):
                assert (item["actual"], item["usage_source"], item["estimated"]) == (
                    value,
                    source,
                    estimated,
                )
            assert (
                ok(
                    later.post(
                        API + "/receipt",
                        json={
                            "kind": rec["kind"],
                            "operation_id": body["operation_id"],
                        },
                    )
                )
                == rec
            )
        assert ok(later.post(API + "/infer", json=request))["usage_source"] == "ceiling"
        assert counts(later, mid) == (0, 10, 490)
        with client_for(app, "fde", "hl") as other:
            assert other.get(API, params={"reservation": rid}).status_code == 404
            assert all(p["id"] != mid for p in ok(other.get(API))["items"])
    with app.state.connect() as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT actual,usage_source FROM cap_ledger WHERE tenant='jc' AND model_id=? ORDER BY rowid",
                (mid,),
            )
        ] == [(7, "ceiling"), (3, "manual")]


@pytest.mark.parametrize("manual_amount", [0, 3, 7])
def test_late_cost_ceiling_does_not_replace_verified_amount(
    desk, monkeypatch, manual_amount
):
    app, _, fde, admin, body = desk
    from tests.test_model_recovery_closure import EP

    mid = ok(
        admin.post(
            API,
            json=dict(
                name="人工核价",
                model="offline-engine",
                adapter="openai_local",
                endpoint=EP,
                unit="cents",
                quota=500,
                max_cents_per_call=7,
                terms_confirmed=True,
            ),
        )
    )["id"]
    body = {**body, "model_id": mid}
    calls = []

    def provider(*args):
        calls.append(late(app, admin, manual_amount))
        return "本机模拟结果", 37

    monkeypatch.setattr(cap_models, "_local_completion", provider)
    result = ok(fde.post(API + "/infer", json=body))
    assert (
        result["status"] == "settled"
        and result["actual"] == manual_amount
        and not result["estimated"]
    )
    assert result["usage_source"] == "manual" and "reported" not in result
    again = ok(fde.post(API + "/infer", json=body))
    assert calls == [result["reservation"]]
    assert again["usage_source"] == "manual" and again["actual"] == manual_amount
    assert events(fde, calls[0]) == ["model.settle", "model.reserve"]
    assert counts(fde, mid) == (0, manual_amount, 500 - manual_amount)


@pytest.mark.parametrize(
    "unit,source,actual",
    [("requests", "request", 1), ("tokens", "rule_bytes", 6), ("slots", "release", 0)],
)
def test_usage_source_survives_retry_and_distinguishes_zero(desk, unit, source, actual):
    _, _, fde, _, _ = desk
    mid = ok(
        fde.post(
            API,
            json=dict(
                name="其他计量",
                model="claim-rules",
                unit=unit,
                quota=500,
                terms_confirmed=True,
            ),
        )
    )["id"]
    args = dict(model_id=mid, operation_id="other-unit", text="合成")
    result = ok(fde.post(API + "/infer", json=args))
    receipt = ok(fde.post(API + "/receipt", json=args))
    [row] = ok(fde.get(API))["ledger"]
    for item in (result, receipt, row):
        assert item["actual"] == actual and item["usage_source"] == source
        assert item["estimated"] is (unit == "tokens")
    assert counts(fde, mid) == (0, actual, 500 - actual)


def test_old_ledger_upgrade_keeps_usage_with_unknown_source(desk):
    app, path, fde, _, _ = desk
    mid = ok(
        fde.post(
            API,
            json=dict(
                name="旧账",
                model="claim-rules",
                unit="cents",
                quota=500,
                max_cents_per_call=7,
                terms_confirmed=True,
            ),
        )
    )["id"]
    args = dict(model_id=mid, operation_id="migrate", text="模拟")
    before = ok(fde.post(API + "/infer", json=args))
    with app.state.connect(write=True) as db:
        if "usage_source" in {
            col[1] for col in db.execute("PRAGMA table_info(cap_ledger)")
        }:
            db.execute("ALTER TABLE cap_ledger DROP COLUMN usage_source")
    for _ in range(2):
        with client_for(create_app(path, testing=True)) as upgraded:
            result = ok(upgraded.post(API + "/receipt", json=args))
            assert (
                result["reservation"] == before["reservation"] and result["actual"] == 7
            )
            assert result["estimated"] is None and result["usage_source"] == "unknown"
            data = ok(upgraded.get(API))
            assert data["ledger"][0]["usage_source"] == "unknown"
            assert (
                next(x for x in data["items"] if x["id"] == mid)["unknown_count"] == 1
            )
            assert counts(upgraded, mid) == (0, 7, 493)


def test_minimal_reservation_receipt_is_not_an_empty_inference(desk):
    _, _, fde, _, _ = desk
    body = dict(model_id="local-rules", operation_id="minimal-reservation")
    hold = ok(fde.post(API + "/reserve", json=body))
    receipt = ok(fde.post(API + "/receipt", json=body))
    assert receipt["reservation"] == hold["reservation"] and receipt["kind"] == "manual"
    assert receipt["actual"] is None and receipt["usage_source"] is None
    assert (
        fde.post(API + "/receipt", json={**body, "text": "别的调用"}).status_code == 409
    )
    assert fde.post(API + "/receipt", json={**body, "samples": 2}).status_code == 409


def test_verified_token_usage_and_reconciled_dispute_are_distinct(desk, monkeypatch):
    _, _, fde, admin, body = desk
    monkeypatch.setattr(cap_models, "_local_completion", lambda *_: ("本机模拟", 37))
    ok(fde.post(API + "/infer", json=body))
    assert (
        ok(fde.post(API + "/receipt", json=body))["usage_source"] == "provider_tokens"
    )
    body = {**body, "operation_id": "oversize-usage"}
    monkeypatch.setattr(cap_models, "_local_completion", lambda *_: (None, 72))
    conflict = ok(fde.post(API + "/infer", json=body))
    assert conflict["status"] == "unconfirmed" and conflict["usage_source"] is None
    ok(
        admin.post(
            API + "/settle",
            json=dict(reservation=conflict["reservation"], actual=72, reported=72),
        )
    )
    assert ok(fde.post(API + "/receipt", json=body))["usage_source"] == "reconciled"
    assert counts(fde, body["model_id"]) == (0, 109, 891)


def _usage_totals(c):
    return {r["id"]: r for r in ok(c.get("/api/dashboard"))["portfolio"]}


def test_dashboard_disputes_follow_outstanding_receipts_not_plan_flags(
    desk, monkeypatch
):
    app, path, fde, admin, body = desk
    monkeypatch.setattr(cap_models, "_local_completion", lambda *_: (None, 37))
    response = ok(fde.post(API + "/infer", json=body))
    rid = response["reservation"]
    assert response["reported"] == 37 and response["status"] == "unconfirmed"
    assert ok(fde.post(API + "/infer", json=body))["duplicate"]
    # Manual holds still need action, but have no provider receipt to challenge.
    ok(
        fde.post(
            API + "/reserve", json=dict(model_id="local-rules", operation_id="other")
        )
    )
    rows = _usage_totals(fde)
    assert rows["jc"]["model_disputes"] == 1 and rows["hl"]["model_disputes"] == 0
    assert rows["jc"]["model_estimated"] == 0 and rid not in str(rows)
    assert admin.get("/api/dashboard").status_code == 403
    with client_for(app, "fde", "hl") as other:
        assert not ok(other.get(API, params={"usage": "disputes"}))["ledger"]
    with client_for(app, "expert1") as expert:
        assert expert.get(API, params={"usage": "disputes"}).status_code == 403
    (entry,) = ok(fde.get(API, params={"usage": "disputes"}))["ledger"]
    assert entry["id"] == rid and entry["reported"] == 37 and not entry["can_settle"]
    ok(admin.post(API + "/settle", json=dict(reservation=rid, actual=37, reported=37)))
    assert not ok(fde.get(API, params={"usage": "disputes"}))["ledger"]
    assert _usage_totals(fde)["jc"]["model_disputes"] == 0
    assert len(ok(fde.get(API, params={"open_only": True}))["ledger"]) == 1
    assert counts(fde, body["model_id"]) == (0, 37, 963)


def test_dashboard_estimates_count_receipts_across_units_and_whole_ledger(desk):
    app, path, fde, admin, _ = desk
    truth = []
    for unit, n in (("cents", 60), ("tokens", 1)):
        mid = ok(
            fde.post(
                API,
                json=dict(
                    name="同名估算",
                    model="claim-rules",
                    unit=unit,
                    quota=100000,
                    max_cents_per_call=7 if unit == "cents" else 0,
                    terms_confirmed=True,
                ),
            )
        )["id"]
        for i in range(n):
            rec = ok(
                fde.post(
                    API + "/infer",
                    json=dict(
                        model_id=mid, text="合成对话", operation_id=f"{unit}-{i}"
                    ),
                )
            )
            assert rec["estimated"]
            truth.insert(0, rec["reservation"])
        held = ok(
            fde.post(API + "/reserve", json=dict(model_id=mid, operation_id=unit))
        )
        ok(
            fde.post(
                API + "/settle", json=dict(reservation=held["reservation"], actual=0)
            )
        )
    query = {"usage": "estimated"}
    page = ok(fde.get(API, params=query))
    assert [r["id"] for r in page["ledger"]] == truth[:60]
    tail = ok(fde.get(API, params=dict(query, before=page["next_before"])))
    assert [r["id"] for r in tail["ledger"]] == truth[60:]
    assert tail["previous_after"] == truth[60] and not tail["has_more"]
    first = ok(fde.get(API, params=dict(query, after=tail["previous_after"])))
    assert first["ledger"] == page["ledger"] and first["previous_after"] is None
    rows = _usage_totals(fde)
    assert rows["jc"]["model_estimated"] == 61 and rows["hl"]["model_estimated"] == 0
    for params in (
        dict(query, open_only=True),
        dict(query, reservation=truth[0]),
        {"usage": "bogus"},
    ):
        assert fde.get(API, params=params).status_code == 422
    # Legacy accounting retained the total but not its origin.
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE cap_ledger SET usage_source=NULL WHERE tenant='jc' AND id=?",
            (truth[0],),
        )
    assert _usage_totals(fde)["jc"]["model_estimated"] == 60
    assert [r["id"] for r in ok(fde.get(API, params=query))["ledger"]] == truth[1:]
