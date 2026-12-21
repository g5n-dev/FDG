"""The summary projection must revalidate a returning tab and forget old reads."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import fill, fits, seal
from tests.browser.test_review_draft_handoff import dispatch
from tests.browser.test_summary_role import switch

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.environ.get("FDG_TEST_FRONTEND", "native")
TOTALS = "**/api/reviews/summary"


def observer(logged_page, path, width):
    with connect(path, write=True) as db:
        db.execute("""INSERT INTO users SELECT 'r24-view','r24-view','汇总核对',password_hash,1
                    FROM users WHERE id='fde'""")
        db.executemany(
            "INSERT INTO memberships VALUES (?,'r24-view','fde_summary')",
            [("jc",), ("hl",)],
        )
    page = logged_page("r24-view", width=width)
    expect(page.locator("[data-summary]")).to_be_visible()
    return page


def counters(page, pending, submitted, campaigns):
    summary = page.locator("[data-summary]")
    expect(summary.locator(".rev-stat strong")).to_have_text(
        [str(pending), str(submitted), "0"], timeout=2300
    )
    expect(summary).to_contain_text(f"共 {campaigns} 个活动")
    expect(page.locator(".wb-view")).not_to_contain_text("MC-01")
    expect(
        page.locator(
            "[data-preview],[data-link],[data-send],a[href^='#reviews'],a[href^='#samples']"
        )
    ).to_have_count(0)
    fits(page)


def foreground(page):
    # Headless Chromium keeps tabs visible. Exercise the same focus handler
    # as a foregrounded browser window, with a real server response.
    page.evaluate("window.dispatchEvent(new Event('focus'))")


def record(page, width, step, data):
    OUT.mkdir(exist_ok=True, parents=True)
    target = OUT / f"round24-summary-{MODE}-{step}-{width}"
    page.screenshot(path=target.with_suffix(".png"), animations="disabled")
    target.with_suffix(".json").write_text(
        json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_summary_returns_to_fresh_counts_after_submission_and_holdout(
    logged_page, fdg_url, tmp_path, width
):
    dbfile = tmp_path / "browser.sqlite3"
    fde, expert, campaign = dispatch(logged_page, fdg_url, width)
    page = observer(logged_page, dbfile, width)
    counters(page, 2, 0, 1)
    hits = []
    page.on(
        "response",
        lambda r: hits.append(r) if r.url.endswith("/reviews/summary") else None,
    )
    fill(expert, "周日")
    with expert.expect_response("**/invite/*/submit") as sent:
        seal(expert)
    assert sent.value.ok and sent.value.json()["receipt"]
    with connect(dbfile) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE campaign=? AND tenant='jc' AND status='submitted'",
                (campaign["id"],),
            ).fetchone()[0]
            == 1
        )
    portfolio = fde.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()["portfolio"]
    dashboard = next(r for r in portfolio if r["id"] == "jc")
    assert (dashboard["pending"], dashboard["submitted"]) == (1, 1)
    foreground(page)
    counters(page, 1, 1, 1)
    expected = {"campaigns": 1, "submitted": 1, "pending": 1, "conflicts": 0}
    assert (
        hits
        and hits[-1].request.headers["x-tenant"] == "jc"
        and hits[-1].json() == expected
    )
    record(
        page,
        width,
        "submitted",
        {
            "tenant": "jc",
            "campaign": campaign["id"],
            "summary": expected,
            "dashboard": {k: dashboard[k] for k in expected},
        },
    )
    with connect(dbfile, write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    with page.expect_response(TOTALS) as hidden:
        foreground(page)
    assert hidden.value.json() == dict.fromkeys(expected, 0)
    counters(page, 0, 0, 0)
    with connect(dbfile, write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_remove(meta,'$.holdout') WHERE tenant='jc' AND id='MC-01'"
        )
    page.reload()
    counters(page, 1, 1, 1)
    with connect(dbfile, write=True) as db:
        db.execute("DELETE FROM memberships WHERE user_id='r24-view' AND tenant='jc'")
    with page.expect_response(TOTALS) as lost:
        foreground(page)
    assert lost.value.status == 401
    expect(page.locator("[data-summary]")).to_have_count(0)
    expect(page.get_by_label("账号", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [390, 1440])
def test_summary_older_read_never_overwrites_retry_or_other_tenant(
    logged_page, fdg_url, tmp_path, width
):
    dbfile = tmp_path / "browser.sqlite3"
    _, expert, campaign = dispatch(logged_page, fdg_url, width)
    page = observer(logged_page, dbfile, width)
    counters(page, 2, 0, 1)
    held = []

    def intercept(route):
        held.append(route)
        if len(held) == 2:
            route.fulfill(status=503, json={"detail": "合成读取中断"})
        elif len(held) > 2:
            route.continue_()

    page.route(TOTALS, intercept)
    with page.expect_request(TOTALS, timeout=2100):
        foreground(page)
    expect(page.locator("[data-summary] .rev-stat")).to_have_count(0)
    (original,) = held
    old = original.fetch()
    assert old.ok and old.json()["pending"] == 2
    fill(expert, "周日")
    seal(expert)
    with page.expect_response(TOTALS) as interrupted:
        foreground(page)
    assert interrupted.value.status == 503
    expect(page.locator("[data-summary] .rev-stat")).to_have_count(0)
    retry = page.get_by_role("button", name="重新读取汇总")
    expect(retry).to_be_visible()
    with page.expect_response(TOTALS) as resumed:
        retry.click()
    assert resumed.value.json()["submitted"] == 1
    counters(page, 1, 1, 1)
    with page.expect_response(TOTALS) as delayed:
        original.fulfill(response=old)
    assert delayed.value.json()["submitted"] == 0
    page.evaluate(
        "new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(()=>resolve())))"
    )
    counters(page, 1, 1, 1)
    assert switch(page, "hl")["user"]["role"] == "fde_summary"
    counters(page, 0, 0, 0)
    with page.expect_response(TOTALS) as fresh:
        foreground(page)
    assert (
        fresh.value.request.headers["x-tenant"] == "hl"
        and fresh.value.json()["campaigns"] == 0
    )
    counters(page, 0, 0, 0)
    record(
        page,
        width,
        "tenant",
        {
            "campaign": campaign["id"],
            "original": old.json(),
            "failed": 503,
            "retry": resumed.value.json(),
            "delayed": delayed.value.json(),
            "other_tenant": fresh.value.json(),
        },
    )
    switch(page, "jc")
    counters(page, 1, 1, 1)


@pytest.mark.parametrize("width", [390, 1440])
def test_summary_background_and_incomplete_projection_never_look_current(
    logged_page, tmp_path, width
):
    page = observer(logged_page, tmp_path / "browser.sqlite3", width)
    counters(page, 0, 0, 0)

    def broken(route):
        reply = route.fetch()
        assert reply.ok
        data = reply.json()
        del data["conflicts"]
        route.fulfill(response=reply, json=data)

    page.route(TOTALS, broken, times=1)
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable:true,value:true});
        document.dispatchEvent(new Event("visibilitychange"));
    }""")
    expect(page.locator("[data-summary] .rev-stat")).to_have_count(0, timeout=1800)
    with page.expect_response(TOTALS) as reply:
        page.evaluate("""() => {
            delete document.hidden;
            document.dispatchEvent(new Event("visibilitychange"));
        }""")
    assert reply.value.ok and "conflicts" not in reply.value.json()
    expect(page.locator("[data-summary] .rev-stat")).to_have_count(0)
    expect(page.locator("[data-summary] [role=alert]")).to_be_visible()
    page.get_by_role("button", name="重新读取汇总").click()
    counters(page, 0, 0, 0)


def summary_capture(page, width, step, record=None):
    fits(page)
    if folder := os.environ.get("FDG_SUMMARY_SHOTS"):
        target = Path(folder) / f"{MODE}-{width}-{step}"
        target.parent.mkdir(exist_ok=True, parents=True)
        page.screenshot(path=target.with_suffix(".png"), animations="disabled")
        if record is not None:
            target.with_suffix(".json").write_text(
                json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8"
            )


@pytest.mark.parametrize("width", [390, 1440])
def test_summary_stalled_read_during_arbitration_can_resume_without_claiming_completion(
    logged_page, fdg_url, tmp_path, width
):
    from datetime import UTC, datetime, timedelta

    from tests.browser.test_review_browser import claim

    path = tmp_path / "browser.sqlite3"
    fde, first, campaign = dispatch(logged_page, fdg_url, width)
    (item,) = campaign["items"]
    assert item["sample"] == "MC-01" and item["revision"] == 1
    page = observer(logged_page, path, width)
    counters(page, 2, 0, 1)
    summary_capture(page, width, "pending")
    fill(first, "周日")
    seal(first)
    code = first.locator(".rev-receipt code").inner_text()
    second = logged_page(campaign["packets"][1]["expert"], width=width)
    blind = json.dumps(claim(second), ensure_ascii=False)
    assert code not in blind and "周日" not in blind
    fill(second, "周六")
    seal(second)
    other = second.locator(".rev-receipt code").inner_text()
    assert code != other
    with page.expect_response(TOTALS) as dispute:
        foreground(page)
    expected = {"campaigns": 1, "submitted": 2, "pending": 0, "conflicts": 1}
    assert dispute.value.json() == expected
    area = page.locator("[data-summary]")
    expect(area.locator(".rev-stat strong")).to_have_text(["0", "2", "1"])
    summary_capture(page, width, "dispute", expected)
    arbiter = logged_page("arbiter", width=width)
    with arbiter.expect_response("**/reviews/items/*") as opened:
        arbiter.locator("[data-open]").click()
    original = opened.value.json()
    assert original["id"] == item["id"] and "answers" not in original
    held = []
    now = datetime.now(UTC)
    page.clock.install(time=now)
    page.clock.pause_at(now + timedelta(seconds=3))

    def hold(route):
        held.append(route)
        page.evaluate("console.debug('summary-blocked')")

    page.route(TOTALS, hold, times=1)
    with page.expect_console_message(lambda m: m.text == "summary-blocked"):
        foreground(page)
    assert len(held) == 1 and held[0].request.method == "GET"
    stored = held[0].fetch()
    assert stored.ok and stored.json() == expected
    expect(area.locator(".rev-stat")).to_have_count(0)
    arbiter.locator("[data-comment]").fill("需补充日期依据。")
    with arbiter.expect_response("**/decision") as decision:
        arbiter.locator("[data-return]").click()
    assert (
        item["id"] in decision.value.url
        and decision.value.json()["state"] == "needs_evidence"
    )
    dashboard = fde.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    work = dashboard["review_work"]
    updated = {**expected, "conflicts": 0}
    assert work["missing_evidence"] == 1 and work["focus"] == campaign["id"]
    assert {k: work[k] for k in updated} == updated
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT state FROM rev_items WHERE id=? AND campaign=? AND tenant='jc'",
                (item["id"], campaign["id"]),
            ).fetchone()[0]
            == "needs_evidence"
        )
        assert {
            row[0]
            for row in db.execute(
                "SELECT receipt FROM rev_packets WHERE tenant='jc' AND campaign=? AND status='submitted'",
                (campaign["id"],),
            )
        } == {code, other}
    page.clock.fast_forward(14_999)
    expect(area.locator("[role=alert]")).to_have_count(0)
    page.clock.fast_forward(1)
    try:
        expect(area.locator("[role=alert]")).to_contain_text("超时", timeout=1800)
    finally:
        summary_capture(page, width, "timeout")
    expect(area.locator(".rev-stat")).to_have_count(0)
    page.clock.resume()
    retry = page.get_by_role("button", name="重新读取汇总")
    retry.focus()
    assert retry.evaluate("el=>el.getBoundingClientRect().height>=44")
    with page.expect_response(TOTALS) as recovered:
        page.keyboard.press("Enter")
    assert (
        recovered.value.json() == updated
        and recovered.value.request.headers["x-tenant"] == "jc"
    )
    counters(page, 0, 2, 1)
    expect(area).to_contain_text("补证")
    expect(area).not_to_contain_text("已全部完成")
    expect(area).not_to_contain_text("需补充日期依据")
    held[0].fulfill(response=stored)
    refresh = page.get_by_role("button", name="刷新汇总")
    expect(refresh).to_be_focused()
    assert refresh.evaluate("el=>getComputedStyle(el).outlineStyle!=='none'")
    counters(page, 0, 2, 1)
    with page.expect_response(TOTALS) as reread:
        page.keyboard.press("Enter")
    assert reread.value.request.method == "GET" and reread.value.json() == updated
    page.reload()
    counters(page, 0, 2, 1)
    summary_capture(
        page,
        width,
        "returned",
        {
            "tenant": "jc",
            "campaign": campaign["id"],
            "revision": item["revision"],
            "before": expected,
            "after": updated,
            "missing_evidence": work["missing_evidence"],
            "distinct_receipts": 2,
            "state": "needs_evidence",
            "deadline_ms": 15000,
        },
    )


@pytest.mark.parametrize("counts", [(1, 0, 0), (0, 1, 0), (0, 0, 1)])
def test_summary_rejects_work_without_any_visible_campaign(
    logged_page, tmp_path, counts
):
    page = observer(logged_page, tmp_path / "browser.sqlite3", 390)
    counters(page, 0, 0, 0)
    pending, submitted, conflicts = counts
    invalid = {
        "campaigns": 0,
        "pending": pending,
        "submitted": submitted,
        "conflicts": conflicts,
    }

    def inconsistent(route):
        result = route.fetch()
        assert result.ok and result.json() == dict.fromkeys(invalid, 0)
        route.fulfill(response=result, json=invalid)

    page.route(TOTALS, inconsistent, times=1)
    with page.expect_response(TOTALS) as intercepted:
        foreground(page)
    assert intercepted.value.ok and intercepted.value.json() == invalid
    area = page.locator("[data-summary]")
    expect(area.locator("[role=alert]")).to_be_visible(timeout=1500)
    expect(area.locator(".rev-stat")).to_have_count(0)
    page.get_by_role("button", name="重新读取汇总").click()
    counters(page, 0, 0, 0)
