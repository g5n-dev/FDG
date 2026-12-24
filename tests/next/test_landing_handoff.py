"""The first sidebar click after login must survive the framework's URL update."""

from time import monotonic

import pytest
from playwright.sync_api import expect


def test_reading_the_dashboard_does_not_rewrite_the_history_entry(logged_page):
    page = logged_page()
    panel = page.get_by_role("region", name="指标分析")
    expect(panel).to_be_visible()
    page.locator('nav a[href="#reviews"]').click()
    expect(page.locator(".wb-view h1").first).to_have_text("问卷评测")
    page.go_back()
    expect(panel).to_be_visible()
    # Let mount effects run. No choices have been made on this entry, and
    # writing its URL again would let the router overwrite a fast Forward.
    page.evaluate(
        "new Promise(done => requestAnimationFrame(() => requestAnimationFrame(done)))"
    )
    assert page.evaluate("history.state?.fdgAnalysis === undefined")
    page.go_forward()
    expect(page.locator(".wb-view h1").first).to_have_text("问卷评测")
    assert page.url.endswith("#reviews")


@pytest.mark.parametrize("from_task_link", [False, True], ids=["home", "task-link"])
@pytest.mark.parametrize(
    "view,heading", [("reviews", "问卷评测"), ("models", "模型与额度")]
)
def test_first_sidebar_click_survives_landing_and_history(
    browser, fdg_url, view, heading, from_task_link
):
    with browser.new_context(viewport={"width": 1440, "height": 900}) as context:
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(fdg_url)
        if from_task_link:
            # A same-document link creates a browser history entry with no
            # framework state. An FDE landing on an expert link goes home.
            page.get_by_label("账号", exact=True).wait_for()
            page.goto(fdg_url + "/#tasks")
            assert page.evaluate("history.state === null")
        page.get_by_label("账号", exact=True).fill("fde")
        page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
        # Click the real link in the first microtask after landing, before any
        # deferred framework navigation can finish. Do not write the URL in the test.
        page.evaluate(
            """view => {
            window.landingTrace = []
            window.addEventListener('hashchange', () => {
                window.landingTrace.push(location.hash)
                if (location.hash === '#dashboard' && window.landingTrace.length === 1) {
                    queueMicrotask(() => document.querySelector('a[href="#' + view + '"]').click())
                }
            })
        }""",
            view,
        )
        page.get_by_role("button", name="登录", exact=True).click()
        title = page.locator(".wb-view h1").first
        expect(title).to_have_text(heading)
        assert page.evaluate("window.landingTrace.slice(0,2)") == [
            "#dashboard",
            "#" + view,
        ]
        assert page.url == fdg_url + "/#" + view
        page.go_back()
        expect(title).to_have_text("FDE 大盘")
        assert page.url == fdg_url + "/#dashboard"
        page.go_forward()
        expect(title).to_have_text(heading)
        assert page.url == fdg_url + "/#" + view
        page.get_by_role("button", name="退出登录", exact=True).click()
        expect(page.get_by_label("账号", exact=True)).to_be_visible()
        # wait_for_function polls via main-world eval, blocked by the strict
        # CSP. Read location.hash with a CDP evaluate (CSP-exempt) from Python.
        until = monotonic() + 5
        while page.evaluate("location.hash") != "" and monotonic() < until:
            page.wait_for_timeout(20)
        assert page.evaluate("location.hash") == ""
        page.go_back()
        expect(page.get_by_label("账号", exact=True)).to_be_visible()
        expect(page.locator(".wb-view")).to_have_count(0)
