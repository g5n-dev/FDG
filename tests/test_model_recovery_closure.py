"""A provider may have consumed the request even when its caller loses the receipt."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import httpx
import pytest

from fdg import cap_models
from fdg.main import create_app
from tests.support import client_for
from tests.test_capabilities import ROOT, commit, request_body, sample
from tests.test_optimization import ok

API = ROOT + "/models"
EP = "http://127.0.0.1:31786/v1/chat/completions"


def register(admin):
    return ok(
        admin.post(
            API,
            json=dict(
                name="本机合成回执",
                adapter="openai_local",
                model="offline-engine",
                unit="tokens",
                quota=1000,
                endpoint=EP,
                terms_confirmed=True,
            ),
        )
    )["id"]


def inference(model):
    return dict(model_id=model, text="合成输入不落库", operation_id="same-issue-12")


@pytest.fixture
def desk(tmp_path, monkeypatch):
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", EP)
    path = tmp_path / "ledger.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app) as fde, client_for(app, "admin") as admin:
        model = register(admin)
        yield app, path, fde, admin, inference(model)


def counts(c, model):
    item = next(p for p in ok(c.get(API))["items"] if p["id"] == model)
    return item["held"], item["spent"], item["available"]


def events(c, rid):
    return [
        e["action"]
        for e in ok(c.get("/api/audit", params={"q": rid}))
        if e["resource"] == rid
    ]


def _same_loop_client(app, desk):
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://testserver",
        cookies=desk.cookies,
        headers={k: desk.headers[k] for k in ("X-Tenant", "X-CSRF-Token")},
    )


@pytest.fixture
def original_receipts(desk):
    app, _, c, _, _ = desk
    model = {"operation_id": "receipt-control", "samples": 2, "model_id": "local-rules"}
    reservation = ok(c.post(API + "/reserve", json=model))
    payload = request_body(sample())
    batch = commit(c, payload)
    lookup = dict(payload, preview_digest=batch["preview_digest"])

    async def check(client):
        model_reply, import_reply = await asyncio.gather(
            client.post(API + "/receipt", json=model),
            client.post(ROOT + "/imports/receipt", json=lookup),
        )
        assert ok(model_reply)["reservation"] == reservation["reservation"]
        assert ok(import_reply)["id"] == batch["id"]

    yield check
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 1
        audit_count = "SELECT count(*) FROM events WHERE action='snapshot.import'"
        assert db.execute(audit_count).fetchone()[0] == 1
    assert events(c, reservation["reservation"]) == ["model.reserve"]


def test_model_and_import_receipts_do_not_queue_behind_writer(desk, original_receipts):
    app, _, c, _, _ = desk

    async def check():
        async with _same_loop_client(app, c) as client:
            async with app.state.write_limit():
                await asyncio.wait_for(original_receipts(client), timeout=2)

    asyncio.run(check())


@pytest.mark.parametrize("timeout", [False, True])
def test_slow_provider_releases_writer_until_settlement(
    desk, original_receipts, monkeypatch, timeout
):
    app, _, c, _, args = desk
    waiting, release = Event(), Event()
    calls = []

    def provider(plan, prompt):
        calls.append(prompt)
        waiting.set()
        assert release.wait(10)
        if timeout:
            raise TimeoutError
        return "仅本次显示", 19

    monkeypatch.setattr(cap_models, "_local_completion", provider)

    async def check():
        async with _same_loop_client(app, c) as client:
            pending = asyncio.create_task(client.post(API + "/infer", json=args))
            try:
                assert await asyncio.to_thread(waiting.wait, 3)
                manual = {"model_id": "local-rules", "operation_id": "other-request"}
                receipt, retry, reserved, evaluated, _ = await asyncio.wait_for(
                    asyncio.gather(
                        client.post(API + "/receipt", json=args),
                        client.post(API + "/infer", json=args),
                        client.post(API + "/reserve", json=manual),
                        client.post(
                            "/api/samples/MC-01/evaluate",
                            json={"sample_revision": 1, "gold_version": 1},
                        ),
                        original_receipts(client),
                    ),
                    timeout=3,
                )
                assert ok(receipt)["status"] == ok(retry)["status"] == "pending"
                assert ok(reserved)["status"] == "reserved" and ok(evaluated)["id"]
                assert not pending.done()
                # Both success and timeout must reacquire the sole writer.
                writer = app.state.write_limit()
                async with asyncio.timeout(2), writer:
                    release.set()
                    while not writer.statistics().tasks_waiting:
                        await asyncio.sleep(0.01)
                    reply = await client.post(API + "/receipt", json=args)
                    assert ok(reply)["status"] == "pending"
            finally:
                release.set()
                result = ok(await pending)
            assert result["reservation"] == ok(receipt)["reservation"]
            assert result["status"] == ("unconfirmed" if timeout else "settled")
            return result["reservation"]

    rid = asyncio.run(check())
    assert calls == [args["text"]]
    if timeout:
        assert events(c, rid) == ["model.reconcile", "model.reserve"]
        held, spent, available = counts(c, args["model_id"])
        assert spent == 0 and held > 0 and held + available == 1000
    else:
        assert events(c, rid) == ["model.settle", "model.reserve"]
        assert counts(c, args["model_id"]) == (0, 19, 981)


def test_dispatched_inference_survives_settlement_rollback_and_restart(
    desk, monkeypatch
):
    app, path, c, admin, args = desk
    calls = []

    def accepted(plan, prompt):
        calls.append(prompt)
        return "仅本次显示的合成文本", 27

    monkeypatch.setattr(cap_models, "_local_completion", accepted)
    with app.state.connect(write=True) as db:
        db.execute("""CREATE TRIGGER stop_settle BEFORE UPDATE ON cap_ledger WHEN NEW.status='settled'
                      BEGIN SELECT RAISE(ABORT,'simulated interrupted accounting'); END""")
    assert c.post(API + "/infer", json=args).status_code == 409
    assert calls == [args["text"]]
    with app.state.connect(write=True) as db:
        db.execute("DROP TRIGGER stop_settle")
    fresh = create_app(path, testing=True)
    with client_for(fresh) as later:
        answer = ok(later.post(API + "/infer", json=args))
        assert calls == [args["text"]], "结算中断后同一操作再次到达模拟端"
        assert answer["duplicate"] and answer["status"] in {"pending", "unconfirmed"}
        rid = answer["reservation"]
        assert counts(later, args["model_id"])[0] > 0
        assert events(later, rid) == ["model.reserve"]
        with fresh.state.connect(write=True) as db:
            db.execute(
                "UPDATE cap_ledger SET created_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                (rid,),
            )
        receipt = ok(later.post(API + "/receipt", json=args))
        assert receipt["status"] == "unconfirmed" and receipt["reservation"] == rid
        body = {"reservation": rid, "actual": 27}
        assert later.post(API + "/settle", json=body).status_code == 403
        assert ok(admin.post(API + "/settle", json=body))["status"] == "settled"
        assert ok(later.post(API + "/receipt", json=args))["actual"] == 27
        assert counts(later, args["model_id"]) == (0, 27, 973)
        assert events(later, rid) == ["model.settle", "model.reserve"]


def test_waiting_provider_has_visible_hold_and_no_second_dispatch(desk, monkeypatch):
    app, path, c, admin, args = desk
    rows = []

    def accepted(plan, prompt):
        with app.state.connect() as db:
            rows.extend(
                db.execute(
                    "SELECT id,status,reserved FROM cap_ledger WHERE tenant='jc'"
                ).fetchall()
            )
        if rows:
            assert (
                admin.post(
                    API + "/settle", json=dict(reservation=rows[0][0], actual=0)
                ).status_code
                == 409
            )
        return "仅本次显示", 19

    monkeypatch.setattr(cap_models, "_local_completion", accepted)
    result = ok(c.post(API + "/infer", json=args))
    assert len(rows) == 1 and rows[0][1] == "pending" and rows[0][2] >= 19
    assert result["actual"] == 19 and result["output"] == "仅本次显示"
    receipt = ok(c.post(API + "/receipt", json=args))
    assert (
        receipt["actual"] == 19
        and receipt["unit"] == "tokens"
        and "output" not in receipt
    )
    assert c.post(API + "/receipt", json=dict(args, text="另一项")).status_code == 409
    assert c.post(API + "/receipt", json=dict(args, operation_id="missing")).json() == {
        "status": "missing"
    }
    with client_for(app, tenant="hl") as other:
        assert ok(other.post(API + "/receipt", json=args)) == {"status": "missing"}
    with client_for(app, "expert1") as expert:
        assert expert.post(API + "/receipt", json=args).status_code == 403
    with app.state.connect() as db:
        assert not any(
            "仅本次显示" in str(tuple(row)) or args["text"] in str(tuple(row))
            for table in ["cap_ledger", "events"]
            for row in db.execute("SELECT * FROM " + table)
        )


def test_unresolved_model_receipt_cannot_disappear_beyond_sixty_rows(desk, monkeypatch):
    app, path, c, admin, args = desk
    hits = []

    def timeout(*_):
        hits.append(1)
        raise TimeoutError

    monkeypatch.setattr(cap_models, "_local_completion", timeout)
    rid = ok(c.post(API + "/infer", json=args))["reservation"]
    for i in range(62):
        item = {
            "model_id": "local-rules",
            "text": "尚未成功。",
            "operation_id": f"completed-{i}",
        }
        assert ok(c.post(API + "/infer", json=item))["status"] == "settled"
    assert not any(x["id"] == rid for x in ok(admin.get(API))["ledger"])
    pending = ok(admin.get(API, params={"open_only": True}))["ledger"]
    assert [x["id"] for x in pending] == [rid]
    assert pending[0]["can_settle"] is True
    assert not ok(c.get(API, params={"open_only": True}))["ledger"][0]["can_settle"]
    assert len(ok(c.get(API, params={"offset": 60}))["ledger"]) == 3
    assert ok(c.post(API + "/infer", json=args))["status"] == "unconfirmed"
    assert hits == [1]
    body = {"reservation": rid, "actual": 24}
    with ThreadPoolExecutor(max_workers=2) as pool:
        writes = list(
            pool.map(lambda n: admin.post(API + "/settle", json=body), range(2))
        )
    assert sorted(ok(r)["duplicate"] for r in writes) == [False, True]
    assert admin.post(API + "/settle", json=dict(body, actual=21)).status_code == 409
    assert counts(c, args["model_id"]) == (0, 24, 976)
    assert events(c, rid) == ["model.settle", "model.reconcile", "model.reserve"]
    assert not ok(admin.get(API, params={"open_only": True}))["ledger"]


def test_manual_quota_recovery_matches_plan_without_spending_again(desk):
    app, _, c, admin, args = desk
    q = {"operation_id": "manual-12", "samples": 4, "model_id": "local-rules"}
    one = ok(c.post(API + "/reserve", json=q))
    match = ok(c.post(API + "/receipt", json=q))
    assert match["reservation"] == one["reservation"] and match["status"] == "reserved"
    assert c.post(API + "/receipt", json=dict(q, samples=3)).status_code == 409
    assert (
        c.post(API + "/receipt", json=dict(args, operation_id="manual-12")).status_code
        == 409
    )
    assert ok(c.post(API + "/reserve", json=q))["duplicate"]
    assert counts(c, "local-rules") == (4, 0, 9996)
    assert events(c, one["reservation"]) == ["model.reserve"]


@pytest.mark.parametrize("timeout", [False, True])
def test_model_role_changed_while_waiting_accounts_without_returning_output(
    desk, monkeypatch, timeout
):
    app, path, c, admin, args = desk
    calls = []

    def withdraw(plan, prompt):
        calls.append(prompt)
        with app.state.connect(write=True) as db:
            changed = db.execute(
                "UPDATE memberships SET role='fde_summary' WHERE user_id='fde' AND tenant='jc'"
            )
            assert changed.rowcount == 1
        if timeout:
            raise TimeoutError
        return "合成输出已撤权", 31

    monkeypatch.setattr(cap_models, "_local_completion", withdraw)
    response = c.post(API + "/infer", json=args)
    assert response.status_code == 401 and "合成输出已撤权" not in response.text
    if timeout:
        held, spent, available = counts(admin, args["model_id"])
        assert spent == 0 and held > 0 and held + available == 1000
    else:
        assert counts(admin, args["model_id"]) == (0, 31, 969)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE user_id='fde' AND tenant='jc'"
        )
    with client_for(app) as back:
        receipt = ok(back.post(API + "/infer", json=args))
        assert receipt["status"] == ("unconfirmed" if timeout else "settled")
        assert (
            receipt["actual"] == (None if timeout else 31) and "output" not in receipt
        )
        assert calls == [args["text"]]


@pytest.mark.parametrize("kind", ["manual", "inference"])
def test_closed_model_form_recovers_only_its_own_receipt_without_the_prompt(
    desk, monkeypatch, kind
):
    from tests.test_dashboard_review_closure import add_manager

    app, path, c, admin, args = desk
    with app.state.connect(write=True) as db:
        add_manager(db)
    calls = []

    def local(plan, prompt):
        calls.append(prompt)
        return "合成输出不留存", 27

    monkeypatch.setattr(cap_models, "_local_completion", local)
    op = args["operation_id"]
    lookup = {"kind": kind, "operation_id": op}
    missing = dict(lookup, status="missing")
    if kind == "manual":
        body = {"model_id": "local-rules", "operation_id": op, "samples": 4}
        action = "/reserve"
    else:
        body, action = args, "/infer"
    rid = ok(c.post(API + action, json=body))["reservation"]
    before = events(c, rid)
    fresh = create_app(path, testing=True)
    with client_for(fresh) as restored:
        receipt = ok(restored.post(API + "/receipt", json=lookup))
        assert receipt["reservation"] == rid and receipt["operation_id"] == op
        assert receipt["kind"] == kind and receipt["model_id"] == body["model_id"]
        assert receipt["duplicate"] and "output" not in receipt
        assert args["text"] not in str(receipt) and "digest" not in receipt
        assert receipt["actual"] == (27 if kind == "inference" else None)
        assert receipt["status"] == ("settled" if kind == "inference" else "reserved")
        other = dict(lookup, kind="manual" if kind == "inference" else "inference")
        assert ok(restored.post(API + "/receipt", json=other)) == dict(
            other, status="missing"
        )
        assert (
            restored.post(
                API + "/receipt", json=dict(lookup, text="未提交")
            ).status_code
            == 422
        )
        assert (
            restored.post(
                API + action,
                json=body
                | ({"text": "别的试判"} if kind == "inference" else {"samples": 5}),
            ).status_code
            == 409
        )
        assert events(restored, rid) == before
    with client_for(fresh, "second-fde") as peer:
        assert ok(peer.post(API + "/receipt", json=lookup)) == missing
    with client_for(fresh, tenant="hl") as other_tenant:
        assert ok(other_tenant.post(API + "/receipt", json=lookup)) == missing
        assert other_tenant.get(API, params={"reservation": rid}).status_code == 404
    with client_for(fresh, "expert1") as expert:
        assert expert.post(API + "/receipt", json=lookup).status_code == 403
    assert admin.post(API + "/receipt", json=lookup).status_code == 403
    assert calls == ([args["text"]] if kind == "inference" else [])


def test_model_receipt_link_pins_the_ledger_across_later_reservations(desk):
    _, _, c, admin, _ = desk
    ids = [
        ok(
            c.post(
                API + "/reserve",
                json=dict(model_id="local-rules", operation_id=f"older-{i}", samples=4),
            )
        )["reservation"]
        for i in range(62)
    ]
    assert ids[0] not in str(ok(c.get(API))["ledger"])
    params = {"reservation": ids[0]}
    for user in (c, admin):
        page = ok(user.get(API, params=params))
        assert [row["id"] for row in page["ledger"]] == ids[:1]
        assert page["ledger"][0]["can_settle"]
        assert not page["previous_after"] and not page["next_before"]
    for extra in [
        {"offset": 1},
        {"open_only": True},
        {"before": ids[3]},
        {"after": ids[3]},
    ]:
        assert c.get(API, params=params | extra).status_code == 422
    ok(c.post(API + "/settle", json=params | {"actual": 2}))
    (entry,) = ok(c.get(API, params=params))["ledger"]
    assert (
        entry["status"] == "settled"
        and entry["actual"] == 2
        and not entry["can_settle"]
    )
