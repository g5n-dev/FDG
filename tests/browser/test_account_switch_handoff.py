"""A switch in flight must not render a late sample under the wrong tenant."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_workspace_session_handoff import desk, events

OLD = "客服预约改期 · 日期与时刻核对"
NEW = "服务质检 · 预约改期回复核对"


@pytest.mark.parametrize("width", [390, 1440])
def test_workspace_switch_suspends_late_detail_before_confirmation(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    peer = logged_page(width=width)
    link = fdg_url + "/#samples/MC-01"
    # Pause consumption only, keeping the real response, cookie and request.
    page.evaluate("""
    () => {
      const read = Response.prototype.json
      const held = new Set()
      Response.prototype.json = async function (...args) {
        const data = await read.apply(this, args)
        const path = new URL(this.url).pathname
        const key = path === '/api/switch' ? 'switch'
          : path === '/api/samples/MC-01' ? 'sample' : null
        if (key && this.ok && !held.has(key)) {
          held.add(key)
          document.documentElement.dataset[key] =
            key === 'sample' ? data.sample.title : data.user.tenant
          await new Promise(done => { window['resume_' + key] = done })
        }
        return data
      }
    }
    """)
    page.goto(link)
    expect(page.locator("html")).to_have_attribute("data-sample", OLD)
    peer.goto(link)
    expect(peer.locator(".wb-view")).to_contain_text(OLD)
    page.get_by_label("切换租户").select_option("hl")
    expect(page.locator("html")).to_have_attribute("data-switch", "hl")
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    page.evaluate("resume_sample()")
    try:
        expect(page.locator(".wb-view")).not_to_be_visible(timeout=1500)
        expect(page.get_by_text(OLD, exact=True).first).not_to_be_visible()
        expect(page.get_by_role("status")).to_contain_text("正在切换工作区")
    finally:
        page.evaluate("resume_switch()")
    desk(page, "hl")
    page.goto(link)
    expect(page.locator(".wb-view")).to_contain_text(NEW)
    page.reload()
    expect(page.locator(".wb-view")).to_contain_text(NEW)
    expect(page.locator(".wb-view")).not_to_contain_text(OLD)
    peer.reload()
    expect(peer.get_by_label("切换租户")).to_have_value("jc")
    expect(peer.locator(".wb-view")).to_contain_text(OLD)
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
