"""A page prepared before a membership change must be checked before it is displayed."""

import json
from threading import Event

import pytest
from playwright.sync_api import expect

from fdg import workbench
from fdg.core import connect
from tests.browser.test_audit_snapshot_handoff import (
    MODE,
    OUT,
    URL,
    open_scan,
    resources,
)
from tests.browser.test_cap_browser import button, fits, go
from tests.test_audit_snapshot_closure import insert


def change_scope(admin, restricted):
    scope = admin.locator("[data-fde-scope='fde']")
    expect(scope).to_have_text("设为仅汇总" if restricted else "授予完整 FDE")
    scope.click()
    with admin.expect_response("**/api/members/fde/fde-scope") as response:
        button(admin, "确认调整").click()
    role = "fde_summary" if restricted else "fde"
    assert response.value.ok and response.value.json()["role"] == role
    expect(scope).to_have_text("授予完整 FDE" if restricted else "设为仅汇总")


def login_again(page):
    page.get_by_label("账号", exact=True).fill("fde")
    page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
    button(page, "登录").click()
    page.locator(".wb-view").wait_for()


@pytest.mark.parametrize("width", [390, 1440])
def test_slow_audit_page_after_scope_change_clears_then_recovers(
    logged_page, fdg_url, tmp_path, width, monkeypatch
):
    page, path, names = open_scan(logged_page, fdg_url, tmp_path, width, 201)
    resources(page, names[:100])
    admin = logged_page("admin", width=width)
    prepared = []
    checks = []
    page.on(
        "response",
        lambda r: checks.append(r.status) if r.url.endswith("/api/session") else None,
    )
    # Catch even a transient render before a later redirect discards the DOM.
    page.evaluate(
        """resource => {
        window.auditRendered = false
        const observer = new MutationObserver(() => {
            if (document.querySelector('#auditRows')?.textContent.includes(resource)) {
                window.auditRendered = true
            }
        })
        observer.observe(document.body, {subtree:true, childList:true, characterData:true})
        window.stopAuditObserver = () => observer.disconnect()
    }""",
        names[100],
    )

    # Hold the old read transaction while the administrator commits the
    # scope change. Serve the original query, response and headers unmodified.
    ready, release = Event(), Event()
    actual_rows = workbench.rows

    def delayed(db, query, args=()):
        result = actual_rows(db, query, args)
        if result and result[0].get("resource") == names[100]:
            prepared.append([r["resource"] for r in result[:100]])
            ready.set()
            assert release.wait(15)
        return result

    with monkeypatch.context() as scoped:
        scoped.setattr(workbench, "rows", delayed)
        with page.expect_response(URL, timeout=20000) as slow:
            button(page, "下一页").click()
            try:
                assert ready.wait(5)
                change_scope(admin, True)
            finally:
                release.set()
    assert slow.value.status == 200 and prepared == [names[100:200]]
    assert [r["resource"] for r in slow.value.json()["items"]] == names[100:200]
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT role FROM memberships WHERE tenant='jc' AND user_id='fde'"
            ).fetchone()[0]
            == "fde_summary"
        )
        assert not db.execute(
            "SELECT 1 FROM sessions WHERE tenant='jc' AND user_id='fde'"
        ).fetchone()
    login = page.get_by_label("账号", exact=True)
    expect(login.or_(page.locator("#auditRows tbody tr").first).first).to_be_visible()
    expect(page.locator("#auditRows tbody tr")).to_have_count(0, timeout=800)
    expect(login).to_be_visible()
    assert checks == [401]
    assert (
        page.evaluate(
            "() => { window.stopAuditObserver(); return window.auditRendered }"
        )
        is False
    )
    login_again(page)
    expect(page.get_by_role("heading", name="问卷汇总")).to_be_visible()
    expect(page.locator("#auditRows, a[href='#audit']")).to_have_count(0)
    page.reload()
    expect(page.get_by_role("heading", name="问卷汇总")).to_be_visible()
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    stem = OUT / f"round36-audit-{MODE}-{width}"
    page.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    change_scope(admin, False)
    page.reload()
    expect(login).to_be_visible()
    login_again(page)
    go(page, fdg_url, "audit", "操作审计")
    page.locator("input[name=q]").fill("SCAN-")
    button(page, "搜索").click()
    resources(page, names[:100])
    button(page, "下一页").click()
    resources(page, names[100:200])
    button(page, "下一页").click()
    resources(page, names[200:])
    with connect(path) as db:
        events = [
            json.loads(r[0])["role"]
            for r in db.execute(
                "SELECT detail FROM events WHERE tenant='jc' AND actor='admin' AND action='member.fde_scope' AND resource='fde' ORDER BY id"
            )
        ]
    assert events == ["fde_summary", "fde"]
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "renderer": MODE,
                "width": width,
                "tenant": "jc",
                "prepared": slow.value.status,
                "prepared_count": len(prepared[0]),
                "scope_read": checks[0],
                "transient_render": False,
                "permissions": events,
                "restored": len(names),
                "last": names[-1],
                "stale_rows": 0,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_page_requires_fresh_workspace_and_retries_original_cursor(
    logged_page, fdg_url, tmp_path, width
):
    page, path, names = open_scan(logged_page, fdg_url, tmp_path, width, 101)
    resources(page, names[:100])
    reads = []
    checks = []

    def capture(response):
        if "/api/audit?" in response.url:
            reads.append(response.url)
        if response.url.endswith("/api/session"):
            checks.append(response.status)

    page.on("response", capture)
    page.route(
        "**/api/session",
        lambda route: route.fulfill(status=503, json={"detail": "合成核对中断"}),
        times=1,
    )
    with page.expect_response(URL) as prepared:
        button(page, "下一页").click()
    assert prepared.value.ok and [
        row["resource"] for row in prepared.value.json()["items"]
    ] == ["SCAN-000"]
    box = page.locator("#auditRows")
    expect(
        box.get_by_role("alert").or_(box.locator("tbody tr").first).first
    ).to_be_visible()
    expect(box.locator("tbody tr")).to_have_count(0, timeout=800)
    expect(box).to_contain_text("合成核对中断")

    with connect(path, write=True) as db:
        insert(db, "jc", ["SCAN-NEW"])
    with page.expect_response("**/api/session") as confirmed:
        button(page, "重试").click()
    assert confirmed.value.ok and confirmed.value.json()["user"]["tenant"] == "jc"
    resources(page, ["SCAN-000"])
    assert reads == [prepared.value.url] * 2
    assert checks == [503, 200]
    button(page, "上一页").click()
    resources(page, names[:100])
    button(page, "搜索").click()
    resources(page, ["SCAN-NEW"] + names[:99])
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"round36-audit-{MODE}-{width}-retry.json").write_text(
        json.dumps(
            {
                "renderer": MODE,
                "width": width,
                "tenant": "jc",
                "prepared": prepared.value.status,
                "read_retry": confirmed.value.status,
                "same_page": True,
                "scope_reads": checks[:2],
                "latest": "SCAN-NEW",
                "stale_rows": 0,
            },
            indent=2,
        )
    )


def audit_shot(page, width, stage):
    import os
    from pathlib import Path

    fits(page)
    if folder := os.getenv("FDG_AUDIT_SHOTS"):
        page.screenshot(
            path=Path(folder) / f"{MODE}-{width}-{stage}.png", animations="disabled"
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_read_deadline_recovers_same_snapshot_after_interrupted_confirmation(
    logged_page, fdg_url, tmp_path, width
):
    from datetime import UTC, datetime, timedelta

    page, path, sequence = open_scan(logged_page, fdg_url, tmp_path, width, 101)
    resources(page, sequence[:100])
    now = datetime.now(UTC)
    page.clock.install(time=now)
    page.clock.pause_at(now + timedelta(seconds=5))
    box = page.locator("#auditRows")
    held = []

    def stall(route):
        held.append(route)
        page.evaluate("console.debug('audit-read-held')")

    page.route("**/api/session", stall, times=1)
    # Each leg may hang. First let the real page arrive and stall only its
    # permission check, then stall the read on the first explicit retry.
    with (
        page.expect_console_message(lambda m: m.text == "audit-read-held"),
        page.expect_response(URL) as original,
    ):
        button(page, "下一页").click()
    assert original.value.ok and [
        r["resource"] for r in original.value.json()["items"]
    ] == ["SCAN-000"]
    assert len(held) == 1 and held[0].request.url.endswith("/api/session")
    assert held[0].fetch().json()["user"]["role"] == "fde"
    page.clock.fast_forward(14999)
    expect(box.locator("tbody tr,button")).to_have_count(0)
    page.clock.fast_forward(1)
    try:
        expect(box).to_contain_text("超时", timeout=1500)
    finally:
        page.evaluate("window.scrollTo(0,0)")
        audit_shot(page, width, "timeout")
    expect(box.locator("tbody tr")).to_have_count(0)
    with connect(path, write=True) as db:
        insert(db, "jc", ["SCAN-NEW"])
    page.route(URL, stall, times=1)
    with page.expect_console_message(lambda m: m.text == "audit-read-held"):
        button(page, "重试").click()
    assert len(held) == 2 and held[1].request.url == original.value.url
    page.clock.fast_forward(15000)
    expect(box).to_contain_text("超时")
    expect(box.locator("tbody tr")).to_have_count(0)
    page.clock.resume()
    retry = button(page, "重试")
    retry.focus()
    with page.expect_response(URL) as restored:
        page.keyboard.press("Enter")
    assert restored.value.ok and restored.value.url == original.value.url
    resources(page, ["SCAN-000"])
    expect(box).to_contain_text("第 2 页")
    expect(button(page, "下一页")).to_be_disabled()
    audit_shot(page, width, "recovered")
    button(page, "上一页").click()
    resources(page, sequence[:100])
    button(page, "搜索").click()
    resources(page, ["SCAN-NEW"] + sequence[:99])


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_foreground_rechecks_case_link_and_current_reader(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_case_verification_handoff import move
    from tests.browser.test_issue_optimization import new_issue

    page = logged_page(width=width)
    cid = new_issue(page, fdg_url, "合成审计核对")
    move(page, cid, "转为诊断中", "合成变更内容")
    go(page, fdg_url, "audit", "操作审计")
    query = page.locator("input[name=q]")
    query.fill(cid)
    with page.expect_response(URL) as found:
        button(page, "搜索").click()
    assert found.value.ok and len(found.value.json()["items"]) == 2
    box = page.locator("#auditRows")
    links = box.locator("a")
    expect(links).to_have_count(2)
    audit_shot(page, width, "visible")
    admin = logged_page("admin", width=width)
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    observed = []
    page.on(
        "response",
        lambda response: (
            observed.append(response) if "/api/audit?" in response.url else None
        ),
    )
    page.evaluate("window.dispatchEvent(new Event('focus'))")
    try:
        expect(links).to_have_count(0, timeout=1400)
    finally:
        if links.count():
            audit_shot(page, width, "holdout")
    expect(box.locator("tbody tr")).to_have_count(2)
    expect(box).not_to_contain_text("合成变更内容")
    expect(links).to_have_count(0)
    expect(query).to_have_value(cid)
    assert len(observed) == 1 and observed[0].ok and observed[0].url == found.value.url
    audit_shot(page, width, "holdout")
    for el in (
        query,
        button(page, "搜索"),
        button(page, "清除"),
        button(page, "上一页"),
        button(page, "下一页"),
    ):
        assert el.bounding_box()["height"] >= 44
    query.focus()
    page.keyboard.press("Tab")
    expect(button(page, "搜索")).to_be_focused()
    assert button(page, "搜索").evaluate(
        "el=>getComputedStyle(el).outlineStyle!=='none'"
    )
    page.evaluate("""() => {Object.defineProperty(document, 'hidden',{configurable:true,value:true});
            document.dispatchEvent(new Event('visibilitychange'))}""")
    expect(box.locator("tbody tr")).to_have_count(0)
    change_scope(admin, True)
    page.evaluate(
        """() => {delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))}"""
    )
    expect(page.get_by_label("账号", exact=True)).to_be_visible()
    expect(page.locator("#auditRows")).to_have_count(0)
    login_again(page)
    expect(page.get_by_role("heading", name="问卷汇总")).to_be_visible()
    expect(page.locator("a[href='#audit']")).to_have_count(0)
    with connect(path) as db:
        assert [
            x[0]
            for x in db.execute(
                "SELECT action FROM events WHERE resource=? AND tenant='jc' ORDER BY id",
                (cid,),
            )
        ] == ["case.create", "case.diagnosis"]
