"""Regressions for concurrent writes, scoped SQL pagination and dashboard aggregates."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from threading import Event

import httpx
import pytest
from fastapi.testclient import TestClient

from fdg import main
from tests.support import client_for, fresh_app


@pytest.fixture()
def app():
    instance = fresh_app()
    yield instance
    instance.state.tmpdir.cleanup()


def test_dashboard_excludes_related_holdouts_in_one_tenant_only(app):
    jc, hl = client_for(app), client_for(app, tenant="hl")
    with app.state.connect(write=True) as db:
        db.execute("""INSERT INTO samples
            SELECT tenant,'shadow',title,turns,score,uncertainty,tags,chat,outputs,trace,
                   json_set(meta,'$.holdout',1),revision,created_at
              FROM samples WHERE tenant='jc' AND id='MC-01'""")
    data = jc.get("/api/dashboard").json()
    tenants = {row["id"]: row for row in data["portfolio"]}
    assert [
        (tenants[t]["samples"], tenants[t]["ready"], tenants[t]["known"])
        for t in ("jc", "hl")
    ] == [
        (3, 2, 2),
        (1, 1, 0),
    ]
    assert [s["id"] for s in data["samples"]] == ["LC-07", "MC-02", "MC-03"]
    assert jc.get("/api/samples/MC-01").status_code == 404
    assert hl.get("/api/samples/MC-01").status_code == 200
    assert jc.get("/api/samples?q=改写").json() == []
    assert hl.get("/api/samples?filter=missing").json()[0]["id"] == "MC-01"


def test_sample_pagination_filters_and_literal_text(app):
    client = client_for(app)
    path = "/api/samples"
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET title='保留_下划线和 %' WHERE id='MC-03' AND tenant='jc'"
        )
    initial = client.get(path).json()
    page1 = client.get(path, params={"limit": 2, "include_total": True})
    page2 = client.get(path, params={"limit": 2, "offset": 2})
    assert page1.headers["x-total-count"] == "4"
    assert "x-total-count" not in page2.headers
    assert page1.json() + page2.json() == initial
    for q in ["%", "_", "mc-03", "插轮"]:
        assert [s["id"] for s in client.get(path, params={"q": q}).json()] == ["MC-03"]
    for kind, expected in [
        ("all", 4),
        ("long", 1),
        ("priority", 3),
        ("missing", 1),
    ]:
        params = {"filter": kind, "limit": 1, "offset": 7, "include_total": True}
        page = client.get(path, params=params)
        assert page.json() == []
        assert int(page.headers["x-total-count"]) == expected
    for params in (
        {"limit": 501},
        {"offset": -1},
        {"filter": "unknown"},
        {"q": "x" * 101},
    ):
        assert client.get(path, params=params).status_code == 422
    assert client_for(app, "expert1").get(path, params={"limit": 1}).status_code == 403


def test_case_history_query_count_does_not_scale_with_list_size(app, monkeypatch):
    client = client_for(app)
    path = "/api/cases"
    ids = []
    for n in range(8):
        response = client.post(
            path,
            json={"sample_id": "MC-01", "title": f"测试问题{n}", "reason": "核查状态"},
        )
        ids.append(response.json()["id"])
    assert (
        client.post(
            f"{path}/{ids[-1]}",
            json={
                "version": 1,
                "state": "diagnosis",
                "note": "核查中",
            },
        ).status_code
        == 200
    )
    connect = app.state.connect
    queries = []

    @contextmanager
    def trace(write=False):
        with connect(write) as db:
            db.set_trace_callback(queries.append)
            yield db

    monkeypatch.setattr(app.state, "connect", trace)
    all_cases = client.get(path).json()
    assert len(all_cases) == 8
    assert len([q for q in queries if "case_updates" in q.lower()]) == 1
    assert all_cases[0]["id"] == ids[-1]
    assert [h["version"] for h in all_cases[0]["history"]] == [2, 1]
    assert all(
        item["id"] == h["case_id"] for item in all_cases for h in item["history"]
    )
    assert client.get(path, params={"limit": 3, "offset": 2}).json() == all_cases[2:5]
    assert client.get(path, params={"id": ids[-1]}).json() == all_cases[:1]
    assert (
        client.get(path, params={"state": "diagnosis", "q": "mc-01"}).json()
        == all_cases[:1]
    )
    assert client.get(path, params={"state": "new", "q": "问题7"}).json() == []
    assert client.get(path, params={"q": "%"}).json() == []
    assert client.get(path, params={"state": "unknown"}).status_code == 422
    assert client_for(app, tenant="hl").get(path, params={"id": ids[-1]}).json() == []


def test_writer_commits_during_read_snapshot_and_rollback_is_atomic(app):
    with app.state.connect() as reader:
        assert reader.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
        query = "SELECT count(*) FROM events"
        n = reader.execute(query).fetchone()[0]
        with app.state.connect(write=True) as writer:
            writer.execute("PRAGMA busy_timeout=50")
            writer.execute("INSERT INTO events(tenant,action) VALUES('jc','snapshot')")
        assert reader.execute(query).fetchone()[0] == n
    with pytest.raises(RuntimeError), app.state.connect(write=True) as writer:
        writer.execute("INSERT INTO events(tenant,action) VALUES('jc','rollback')")
        raise RuntimeError("cancel")
    with app.state.connect() as db:
        assert db.execute(query).fetchone()[0] == n + 1


def test_large_write_burst_is_serialized_before_worker_thread_allocation(app):
    async def burst():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            login = await client.post(
                "/api/login", json={"username": "fde", "password": "Fdg-test-2026!"}
            )
            client.headers.update(
                {"X-Tenant": "jc", "X-CSRF-Token": login.json()["csrf"]}
            )
            case = await client.post(
                "/api/cases",
                json={"sample_id": "MC-01", "title": "并发测试", "reason": "重复提交"},
            )
            cid = case.json()["id"]
            responses = await asyncio.wait_for(
                asyncio.gather(
                    *(
                        client.post(
                            f"/api/cases/{cid}",
                            json={
                                "version": 1,
                                "state": "diagnosis",
                                "note": f"检查{n}",
                            },
                        )
                        for n in range(60)
                    )
                ),
                timeout=8,
            )
            statuses = [r.status_code for r in responses]
            assert statuses.count(200) == 1 and statuses.count(409) == 59
            items = (await client.get("/api/cases")).json()
            assert [h["version"] for h in items[0]["history"]] == [2, 1]

    asyncio.run(burst())


def test_password_check_does_not_block_writes_or_issue_session_after_revocation(
    app, monkeypatch
):
    entered, release = Event(), Event()
    verify = main.verify

    def slow_verify(*args):
        entered.set()
        assert release.wait(timeout=5)
        return verify(*args)

    monkeypatch.setattr(main, "verify", slow_verify)
    with TestClient(app) as client, ThreadPoolExecutor(max_workers=1) as executor:
        response = executor.submit(
            client.post,
            "/api/login",
            json={
                "username": "fde",
                "password": "Fdg-test-2026!",
                "tenant": "jc",
            },
        )
        try:
            assert entered.wait(timeout=3)
            with app.state.connect(write=True) as db:
                db.execute("UPDATE users SET active=0 WHERE id='fde'")
        finally:
            release.set()
        assert response.result().status_code == 401
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM sessions").fetchone()[0] == 0


def test_password_rotation_rechecks_csrf_and_revokes_previous_sessions(app):
    first, other = client_for(app), client_for(app)
    body = {"current": "Fdg-test-2026!", "new": "Fdg-new-password-2026!"}
    assert (
        first.post(
            "/api/password", json=body, headers={"X-CSRF-Token": "wrong"}
        ).status_code
        == 403
    )
    assert (
        first.post("/api/password", json=body, headers={"X-Tenant": "hl"}).status_code
        == 409
    )
    changed = first.post("/api/password", json=body)
    assert changed.status_code == 200
    assert changed.json()["csrf"] != first.headers["X-CSRF-Token"]
    assert other.get("/api/session").status_code == 401
    assert first.get("/api/session").status_code == 200
    assert first.post("/api/logout").status_code == 403


def test_rubric_selection_uses_latest_revision_of_each_requested_field(app):
    owner = client_for(app, "owner")
    fde = client_for(app)
    for field, n, method in [
        ("日期", 0, "normalize"),
        ("时刻", 0, "contains"),
        ("日期", 1, "exact"),
    ]:
        response = owner.post(
            "/api/rubrics",
            json={
                "field": field,
                "previous": n,
                "method": method,
                "rationale": "字段规则验证",
            },
        )
        assert response.status_code == 200
    response = fde.post(
        "/api/samples/MC-01/evaluate", json={"sample_revision": 1, "gold_version": 1}
    )
    assert response.json()["report"]["rules"] == {
        "日期": {"method": "exact", "revision": 2},
        "时刻": {"method": "contains", "revision": 1},
    }
    history = fde.get("/api/samples/MC-01").json()["history"]
    assert history[0]["created_at"] == response.json()["created_at"]
    entries = fde.get("/api/rubrics", params={"field": "日期"}).json()
    assert [r["revision"] for r in entries] == [2, 1]
    assert all(r["field"] == "日期" for r in entries)
    assert fde.get("/api/rubrics", params={"field": "日"}).json() == []
    assert (
        client_for(app, tenant="hl")
        .get("/api/rubrics", params={"field": "日期"})
        .json()
        == []
    )


def test_review_poll_only_loads_the_selected_sample_and_checks_siblings(
    app, monkeypatch
):
    from fdg import reviews
    from tests.test_reviews import publish, invitation

    fde = client_for(app)
    campaign = publish(fde)
    packet = campaign["packets"][0]
    client = client_for(app, packet["expert"])
    url = invitation(packet)
    assert client.post(url + "/claim").status_code == 200
    seen = []
    decode = reviews.sample_dict

    def track(row):
        seen.append(row["id"])
        return decode(row)

    monkeypatch.setattr(reviews, "sample_dict", track)
    assert client.get(url + "/status").status_code == 200
    assert seen == ["MC-01"]
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1,'$.family','MC-01')
                      WHERE tenant='jc' AND id='MC-03'""")
    assert client.get(url + "/status").status_code == 409
    assert seen == ["MC-01"]


def test_auth_failure_budget_counts_simultaneous_attempts_and_recovers(
    app, monkeypatch
):
    mark = 1000
    monkeypatch.setattr(main, "monotonic", lambda: mark)
    monkeypatch.setattr(main, "verify", lambda *_: False)

    async def attempts():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:

            async def attempt():
                return await client.post(
                    "/api/login", json={"username": "fde", "password": "wrong"}
                )

            failed = await asyncio.gather(*(attempt() for _ in range(16)))
            return [r.status_code for r in failed]

    statuses = asyncio.run(attempts())
    assert statuses.count(401) == 12
    assert statuses.count(429) == 4
    mark += 61
    assert asyncio.run(attempts()).count(401) == 12


def test_commit_precedes_streaming_and_failed_handlers_roll_back(app):
    from fastapi import Depends, HTTPException
    from fastapi.responses import StreamingResponse

    from fdg.core import get_db

    def read_committed():
        with app.state.connect() as reader:
            total = reader.execute(
                "SELECT count(*) FROM events WHERE action='stream.test'"
            ).fetchone()[0]
        yield str(total)

    @app.post("/stream-test/{outcome}")
    def handler(outcome: str, db=Depends(get_db)):
        db.execute("INSERT INTO events(tenant,action) VALUES('jc','stream.test')")
        if outcome == "fail":
            raise HTTPException(409, "版本冲突")
        return StreamingResponse(read_committed())

    with TestClient(app) as client:
        assert client.post("/stream-test/fail").status_code == 409
        assert client.post("/stream-test/ok").text == "1"
    assert list(read_committed()) == ["1"]


def test_saturated_read_slots_do_not_block_writer(tmp_path, monkeypatch):
    from fastapi import Depends
    from fdg.core import get_db

    monkeypatch.setenv("FDG_READ_CONCURRENCY", "1")
    app = main.create_app(tmp_path / "readers.sqlite3", testing=True)

    async def run():
        first_read, release = asyncio.Event(), asyncio.Event()

        @app.get("/hold-reader")
        async def hold_reader(db=Depends(get_db)):
            first_read.set()
            await release.wait()
            return {"ready": True}

        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport, base_url="http://testserver"
        ) as client:
            held = asyncio.create_task(client.get("/hold-reader"))
            await asyncio.wait_for(first_read.wait(), timeout=3)
            queued = asyncio.create_task(client.get("/api/health"))
            try:
                response = await asyncio.wait_for(
                    client.post(
                        "/api/login",
                        json={"username": "fde", "password": "Fdg-test-2026!"},
                    ),
                    timeout=3,
                )
                assert response.status_code == 200
                assert not queued.done()
            finally:
                release.set()
                pending = await asyncio.gather(held, queued)
            assert all(r.status_code == 200 for r in pending)

    asyncio.run(run())
