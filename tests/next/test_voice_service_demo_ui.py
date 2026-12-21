"""Scenario shortcuts, SLA evidence, multi-turn quality and project selection."""

import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen


def test_dashboard_qa_drilldown_and_service_switch(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    page.get_by_role("link", name="智能质检演示", exact=True).click()
    expect(page.locator("main h2").first).to_have_text("智能质检")
    button(page, "载入智能质检演示").click()
    expect(page.get_by_text("可判 7 / 8 通", exact=True)).to_be_visible()
    expect(page.get_by_label("切换语音项目").locator("option")).to_have_count(1)
    rows = page.locator("tbody tr")
    controls = page.get_by_role("group", name="按时间质检结果筛选")
    for text, n in [
        ("全部", 8),
        ("时间异常", 5),
        ("未见回复", 1),
        ("坐席抢话", 1),
        ("长静默", 1),
        ("待标注", 4),
        ("响应超时", 3),
    ]:
        item = controls.get_by_role(
            "button", name=re.compile(r"^" + text + r"\s*" + str(n) + r"$")
        )
        item.click()
        expect(rows).to_have_count(n)
        expect(item).to_have_attribute("aria-pressed", "true")
    followup = rows.filter(has_text="多轮追问")
    expect(followup).to_contain_text("首响限内")
    expect(followup).to_contain_text("响应超时")
    fits_screen(page)
    # The shell permits horizontal table scrolling. On phones this table is
    # already a card list, so every value must fit inside its own container.
    for width in (345, 390):
        page.set_viewport_size({"width": width, "height": 844})
        assert page.locator("main .table-wrap").evaluate(
            "el => el.scrollWidth <= el.clientWidth"
        )
        expect(followup.get_by_text("首响限内", exact=True)).to_be_visible()
    followup.get_by_role("link", name="评测", exact=True).click()
    expect(page.locator("#turn-1")).to_contain_text("720 ms")
    expect(page.locator("#turn-1")).not_to_contain_text("响应超时")
    expect(page.locator("#turn-2")).to_contain_text("2,300 ms")
    expect(page.locator("#turn-2")).to_contain_text("响应超时")
    fits_screen(page)
    page.goto(fdg_url + "/#voice/demo/service")
    button(page, "载入智能客服演示").click()
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    expect(rows).to_have_count(6)
    expect(page.locator("main h1")).to_have_text("智能客服")
    page.get_by_role("link", name="智能质检演示", exact=True).click()
    expect(page.get_by_text("可判 7 / 8 通", exact=True)).to_be_visible()
    expect(page.get_by_label("切换语音项目").locator("option")).to_have_count(2)
    page.reload()
    expect(rows).to_have_count(8)
    page.goto(fdg_url + "/#voice")
    expect(page.locator("main h1")).to_have_text("智能客服")
    expect(rows).to_have_count(6)
