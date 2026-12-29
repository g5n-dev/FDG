"""Real browser input, queue checkpoint, broken import association and explicit recovery."""

import asyncio
import json
import sqlite3
import threading

import pytest
from playwright.sync_api import expect

from fdg import optimization
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_opt_browser import request
from tests.next.test_optimization_evidence import EVIDENCE, create, screenshot
from tests.test_domain_closure import request as record


@pytest.fixture
def deferred_worker(monkeypatch):
    release = threading.Event()
    real = optimization.automation_worker

    async def delayed(connection):
        while not release.is_set():
            await asyncio.sleep(0.02)
        await real(connection)

    monkeypatch.setattr(optimization, "automation_worker", delayed)
    return release


@pytest.mark.parametrize("width,review_only", [(390, True), (1440, False)])
def test_storage_retry_describes_only_the_next_authorized_step(
    deferred_worker, logged_page, fdg_url, tmp_path, monkeypatch, width, review_only
):
    page = logged_page(width=width)
    database = tmp_path / "browser.sqlite3"
    page.goto(fdg_url + "/#automation")
    run = create(page, True)
    ident = run["id"]

    def fail(*args, **kwargs):
        if review_only:
            raise RuntimeError("internal error")
        raise sqlite3.OperationalError("internal error")

    with connect(database, write=True) as db:
        db.execute("""CREATE TRIGGER reject_review BEFORE INSERT ON delivery_work
                      WHEN NEW.kind='review' BEGIN SELECT RAISE(ABORT,'private error'); END""")
    with monkeypatch.context() as changes:
        changes.setattr(optimization.engine, "search", fail)
        assert optimization.run_automation_once(lambda **kw: connect(database, **kw))
    label = "复核回执待写入" if review_only else "等待重试"
    step = "仅重试写入复核回执" if review_only else "重试原步骤"
    expect(page.get_by_role("status")).to_have_text(label)
    expect(page.locator("main")).to_contain_text(step)
    expect(button(page, "启动后台迭代")).to_have_count(0)
    field = page.get_by_label("追问本次任务")
    field.fill("什么时候重试？")
    field.press("Enter")
    answer = page.locator("[data-run-answer]")
    expect(answer).to_contain_text(step)
    expect(answer).to_contain_text("第 1 次重试时间")
    expect(page.locator("main")).not_to_contain_text("internal error")
    expect(page.locator("main")).not_to_contain_text("由服务端继续执行")
    if review_only:
        button(page, "停止任务").click()
        expect(page.locator("main")).to_contain_text("取消补写本次复核回执")
        button(page, "取消").click()
    fits(page)
    screenshot(page, f"storage-retry-{width}")
    page.goto(fdg_url + "/#optimization/" + ident)
    expect(page.locator(".opt-root [role=status]")).to_contain_text(step)
    expect(page.locator(".opt-track .current")).to_have_count(0 if review_only else 1)
    selected = page.locator("[data-open] option:checked")
    expect(selected).to_contain_text(label)
    assert selected.inner_text().startswith(label + " · ")
    expect(page.locator("[data-opt=search]")).to_be_disabled()
    fits(page)
    page.goto(fdg_url + "/#automation")
    row = page.locator(f'a[href="#automation/{ident}"]')
    expect(row).to_contain_text(label)
    row.click()
    expect(page.get_by_role("status")).to_have_text(label)
    with connect(database, write=True) as db:
        db.execute("DROP TRIGGER reject_review")
        db.execute("UPDATE opt_retries SET next_at='2000-01-01'")
    deferred_worker.set()
    expect(page.get_by_role("status")).to_have_text(
        "待复核" if review_only else "待审批", timeout=12000
    )
    final = request(page, fdg_url, "/" + ident).json()
    assert "storage_retry" not in final and final["used"] == (0 if review_only else 9)
    assert ("gate" in final) == (not review_only)
    assert final["target"]["pct"] == 0
    page.goto(fdg_url + "/#optimization/" + ident)
    expect(page.locator(".opt-kicker").first).to_contain_text(ident)
    expect(page.locator(".opt-track .current")).to_have_count(0 if review_only else 1)
    expect(page.locator("[data-open] option:checked")).not_to_contain_text(label)


@pytest.mark.parametrize("width", [390, 1440])
def test_queued_source_break_never_becomes_a_candidate_after_reopening(
    deferred_worker, logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    dbfile = tmp_path / "browser.sqlite3"
    key = "RECOVER-29"
    go(page, fdg_url, "connections", "数据接入与工具")
    page.locator("#cap-source select[name=target]").select_option("booking")
    page.get_by_label("数据内容").fill(record(key)["content"])
    with page.expect_response("**/imports/preview") as preview:
        button(page, "探测字段").click()
    assert preview.value.ok and preview.value.json()["stats"]["false_claims"] == 1
    page.locator("#cap-confirm").check()
    with page.expect_response("**/imports/commit") as imported:
        button(page, "保存到样本库").click()
    batch = imported.value.json()
    sid = batch["first_sample"]
    expect(page.get_by_role("heading", name="证据关系")).to_be_visible()

    def start():
        page.goto(fdg_url + "/#automation")
        page.get_by_label("样本来源", exact=True).select_option(batch["id"])
        expect(page.locator(f'[data-scope-sample="{sid}"]')).to_be_checked()
        page.get_by_label("达标后自动提交一次独立验收").uncheck()
        run = create(page, True)
        assert run["config"]["sample_ids"] == [sid]
        assert run["snapshot"][0]["request_id"] == key
        assert run["automation"]["status"] == "queued"
        return run["id"]

    first = start()

    def bind(old, new):
        with connect(dbfile, write=True) as db:
            assert (
                db.execute(
                    "UPDATE cap_links SET request_id=? WHERE tenant='jc' AND sample=? AND batch=? AND request_id=?",
                    (new, sid, batch["id"], old),
                ).rowcount
                == 1
            )

    bind(key, "MISMATCH")
    page.close()
    deferred_worker.set()
    page = logged_page(width=width)
    page.goto(fdg_url + "/#automation/" + first)
    expect(page.get_by_role("status")).to_have_text("待复核", timeout=6500)
    expect(page.locator("main")).to_contain_text("来源")
    expect(page.locator("[data-candidate]")).to_have_count(0)
    page.reload()
    expect(page.get_by_role("status")).to_have_text("待复核")
    stopped = request(page, fdg_url, "/" + first).json()
    assert stopped["restricted"] and stopped["automation"]["status"] == "failed"
    assert stopped["history"][0]["detail"]["replays"] == 0
    fits(page)
    screenshot(page, f"round29-queue-blocked-{width}")
    bind("MISMATCH", key)
    page.reload()
    expect(page.get_by_role("status")).to_have_text("待复核")
    expect(page.locator("main")).to_contain_text("来源")
    previous = request(page, fdg_url, "/" + first).json()
    assert previous["used"] == 0 and previous["rounds"] == [] and "gate" not in previous
    second = start()
    assert second != first
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=7000)
    page.reload()
    expect(page.get_by_role("status")).to_have_text("待独立验收")
    result = request(page, fdg_url, "/" + second).json()
    assert result["automation"]["status"] == "completed" and result["used"] > 0
    assert "gate" not in result and result["target"]["pct"] == 0
    listing = request(page, fdg_url, "").json()
    assert listing["summary"] == {"runs": 2, "active": 0, "waiting": 0}
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
        assert (
            db.execute(
                "SELECT count(*) FROM opt_automations WHERE checkpoint IS NOT NULL"
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM opt_history WHERE action='auto_failed' AND run_id=?",
                (first,),
            ).fetchone()[0]
            == 1
        )
    fits(page)
    screenshot(page, f"round29-queue-recovered-{width}")
    (EVIDENCE / f"round29-queue-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                batch=batch["id"],
                sample=sid,
                request=key,
                environment="test",
                source="booking",
                original=first,
                fresh=second,
                original_status=previous["state"],
                failure=previous["reason"],
                original_used=previous["used"],
                new_status=result["state"],
                new_used=result["used"],
                summary=listing["summary"],
                refreshed=True,
                real_messages=0,
            ),
            indent=2,
            ensure_ascii=False,
        )
    )


def candidate_monitor(page, fdg_url):
    page.goto(fdg_url + "/#automation")
    page.get_by_label("任务名称", exact=True).fill("交接前核对未确认的承诺")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    created = create(page, True)
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    result = request(page, fdg_url, "/" + created["id"]).json()
    assert (
        result["state"] == "candidate" and result["automation"]["status"] == "completed"
    )
    assert result["version"] > created["version"] and result["target"]["pct"] == 0
    assert "gate" not in result
    return created, result


@pytest.mark.parametrize("width", [390, 1440])
def test_monitor_requires_verified_traffic_in_list_detail_and_answers(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    _, prior = candidate_monitor(page, fdg_url)
    ident = prior["id"]
    reads = []

    # Only change the read projection. A target receipt can expire without
    # advancing the stored run version or changing the completed worker.
    def project(route):
        response = route.fetch()
        data = response.json()
        run = data["runs"][0] if "runs" in data else data
        assert run["id"] == ident
        run["state"] = "running" if worker == "completed" else "ready"
        run["automation"]["status"] = worker
        if verified is None:
            run.pop("traffic_verified", None)
        else:
            run["traffic_verified"] = verified
        if worker == "completed" and not verified:
            run["reason"] = "上一条回执显示分流中"
        route.fulfill(response=response, json=data)

    path = fdg_url + "/api/optimization"
    page.route(path, project)
    page.route(path + "/" + ident, project)
    page.on(
        "request",
        lambda req: reads.append(req.method) if req.url.startswith(path) else None,
    )
    for worker, verified, expected in (
        ("completed", True, "分流中"),
        ("completed", False, "回执待核对"),
        ("completed", None, "回执待核对"),
        ("queued", None, "已排队"),
        ("running", None, "后台运行中"),
    ):
        page.goto(fdg_url + "/#automation")
        link = page.locator(f'a[href="#automation/{ident}"]')
        expect(link).to_contain_text(expected)
        link.click()
        expect(page.get_by_role("status")).to_have_text(expected)
        button(page, "下一步怎么做？").click()
        answer = page.locator("[data-run-answer]")
        expect(answer).to_contain_text("当前" + expected)
        if expected == "回执待核对":
            field = page.get_by_label("追问本次任务")
            field.fill("现在能确认分流吗？")
            field.press("Enter")
            expect(answer).to_contain_text("无法确认当前分流")
            expect(page.locator("main")).not_to_contain_text("分流中")
        if verified is True:
            verified = False
            button(page, "核对状态").click()
            expect(page.get_by_role("status")).to_have_text("回执待核对")
        fits(page)
    assert set(reads) == {"GET"}


def assert_only_stopped(tmp_path, ident, version):
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(x)
            for x in db.execute(
                "SELECT id,version,state FROM opt_runs WHERE tenant='jc'"
            )
        ] == [(ident, version, "stopped")]
        assert (
            db.execute(
                "SELECT count(*) FROM opt_history WHERE tenant='jc' AND run_id=? AND action='stop'",
                (ident,),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND resource=? AND action='optimization.stop'",
                (ident,),
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 1


@pytest.mark.parametrize("width", [390, 1440])
def test_finished_queue_rechecks_stop_on_return_before_offering_gate(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    _, prior = candidate_monitor(page, fdg_url)
    ident = prior["id"]
    page.get_by_label("追问本次任务").fill("已经停止了吗")
    button(page, "停止任务").click()
    expect(button(page, "确认停止")).to_be_visible()
    other = logged_page()
    other.goto(fdg_url + "/#automation/" + ident)
    button(other, "停止任务").click()
    with other.expect_response("**/" + ident + "/stop") as reply:
        button(other, "确认停止").click()
    assert reply.value.ok and reply.value.json()["state"] == "stopped"
    assert_only_stopped(tmp_path, ident, prior["version"] + 1)
    reads = []
    page.on("request", lambda r: reads.append(r.method) if ident in r.url else None)
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    try:
        expect(page.get_by_role("status")).to_have_text("已停止", timeout=2300)
    finally:
        screenshot(page, f"round44-monitor-{width}-return")
    assert reads == ["GET"]
    expect(page.get_by_label("追问本次任务")).to_have_value("已经停止了吗")
    expect(button(page, "确认停止")).to_have_count(0)
    expect(button(page, "提交一次独立验收")).to_have_count(0)
    expect(page.locator("main")).to_contain_text(
        ident + " · v" + str(prior["version"] + 1)
    )
    fits(page)
    page.reload()
    expect(page.get_by_role("status")).to_have_text("已停止")
    assert_only_stopped(tmp_path, ident, prior["version"] + 1)


@pytest.mark.parametrize("width", [390, 1440])
def test_stop_with_missing_reply_and_stalled_read_retries_only_original_run(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    _, prior = candidate_monitor(page, fdg_url)
    ident = prior["id"]
    page.clock.install()
    detail = "**/api/optimization/" + ident
    held = []
    methods = []
    page.on("request", lambda r: methods.append(r.method) if ident in r.url else None)

    def stall(route):
        response = route.fetch()
        assert response.ok and response.json()["state"] == "stopped"
        held.append(route)
        page.evaluate("n => document.documentElement.dataset.held = n", len(held))

    page.route(detail + "/stop", stall, times=1)
    page.route(detail, stall, times=1)
    button(page, "停止任务").click()
    button(page, "确认停止").click()
    expect(page.locator("html")).to_have_attribute("data-held", "1")
    assert_only_stopped(tmp_path, ident, prior["version"] + 1)
    page.clock.fast_forward(16000)
    try:
        expect(page.locator("main")).to_contain_text("核对", timeout=1500)
        expect(button(page, "确认停止")).to_have_count(0, timeout=1500)
        expect(page.locator("html")).to_have_attribute("data-held", "2", timeout=2000)
        page.clock.fast_forward(16000)
        expect(page.locator("main").get_by_role("alert")).to_contain_text("超时")
    finally:
        screenshot(page, f"round44-monitor-{width}-timeout")
    expect(button(page, "提交一次独立验收")).to_have_count(0)
    retry = button(page, "重试")
    retry.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(retry).to_be_focused()
    assert retry.evaluate(
        "el => el.getBoundingClientRect().height >= 44 && getComputedStyle(el).outlineStyle !== 'none'"
    )
    with page.expect_response(detail) as fresh:
        page.keyboard.press("Enter")
    assert fresh.value.ok and fresh.value.json()["id"] == ident
    expect(page.get_by_role("status")).to_have_text("已停止")
    expect(page.locator("main").get_by_role("alert")).to_have_count(0)
    assert methods == ["POST", "GET", "GET"]
    fits(page)
    screenshot(page, f"round44-monitor-{width}-recovered")
    assert_only_stopped(tmp_path, ident, prior["version"] + 1)


@pytest.mark.parametrize("fault", ["wrong-run", "stale-version"])
def test_monitor_discards_wrong_run_or_superseded_snapshot(logged_page, fdg_url, fault):
    page = logged_page(width=390)
    _, prior = candidate_monitor(page, fdg_url)
    ident = prior["id"]
    detail = "**/api/optimization/" + ident
    invalid = dict(prior, id="opt_unrelated") if fault == "wrong-run" else prior

    def substitute(route):
        real = route.fetch()
        assert real.ok and real.json()["id"] == ident
        route.fulfill(response=real, json=invalid)

    page.route(detail, substitute, times=1)
    with page.expect_response(detail) as response:
        if fault == "wrong-run":
            page.reload()
        else:
            button(page, "停止任务").click()
            with page.expect_response(detail + "/stop") as stop:
                button(page, "确认停止").click()
            assert stop.value.json()["version"] == prior["version"] + 1
    assert response.value.json() == invalid
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "核对", timeout=2000
    )
    expect(page.locator("main")).not_to_contain_text("opt_unrelated")
    expect(button(page, "提交一次独立验收")).to_have_count(0)
    button(page, "重试").click()
    if fault == "wrong-run":
        expect(page.get_by_role("status")).to_have_text("待独立验收")
        expect(button(page, "提交一次独立验收")).to_be_enabled()
    else:
        expect(page.get_by_role("status")).to_have_text("已停止")
        expect(button(page, "提交一次独立验收")).to_have_count(0)


def test_stop_without_commit_never_claims_success_or_repeats(logged_page, fdg_url):
    page = logged_page(width=390)
    _, prior = candidate_monitor(page, fdg_url)
    detail = "**/api/optimization/" + prior["id"]
    methods = []
    page.on(
        "request", lambda r: methods.append(r.method) if prior["id"] in r.url else None
    )
    page.clock.install()
    held = []

    def missing(route):
        held.append(route)
        page.evaluate("document.documentElement.dataset.held = 'yes'")

    page.route(detail + "/stop", missing, times=1)
    button(page, "停止任务").click()
    with page.expect_request(detail + "/stop"):
        button(page, "确认停止").click()
    expect(page.locator("html")).to_have_attribute("data-held", "yes")
    assert len(held) == 1
    page.clock.fast_forward(16000)
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "未确认", timeout=2300
    )
    expect(page.get_by_role("status")).to_have_text("待独立验收")
    expect(button(page, "确认停止")).to_have_count(0)
    expect(button(page, "停止任务")).to_be_enabled()
    current = request(page, fdg_url, "/" + prior["id"]).json()
    assert current["version"] == prior["version"] and current["state"] == "candidate"
    assert "gate" not in current and methods == ["POST", "GET"]
