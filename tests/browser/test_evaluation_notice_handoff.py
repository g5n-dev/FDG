"""Saving one report must not make a read-only recomputation look persisted."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, go
from tests.browser.test_insights_recompute_handoff import MODE, capture, details


@pytest.mark.parametrize("width", [390, 1440])
def test_evaluation_receipt_stays_with_saved_report_on_immediate_recompute(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#samples/MC-01/eval")
    with page.expect_response("**/api/samples/MC-01/evaluate") as result:
        button(page, "运行评测").click()
    saved = result.value.json()
    expect(page.locator("#result")).to_contain_text("已保存")
    expect(page.locator("#result code").filter(has_text=saved["id"])).to_be_visible()
    go(page, fdg_url, "insights", "评测与分析")
    details(page)
    with page.expect_response("**/evaluations/" + saved["id"] + "/recompute") as check:
        button(page, "按原条件复算").click()
    assert check.value.json()["draft"] is True
    expect(page.locator("[data-recompute]")).to_contain_text("未保存")
    capture(page, "receipt", width)
    # Check immediately. Waiting for the toast to time out would hide this error.
    dangling = page.locator(".toast").filter(has_text="已保存").is_visible()
    page.go_back()
    expect(page.locator("code").filter(has_text=saved["id"]).first).to_be_visible()
    assert not dangling, MODE
