"""A procedure can be rehearsed without inadvertently enabling or executing it."""

from urllib.parse import quote

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def test_custom_flow_draft_simulation_publish_and_pause(logged_page, fdg_url):
    page = logged_page()
    open_demo(page, fdg_url)
    contract = page.url
    page.goto(contract + "/flows")
    choose = page.get_by_label("选择意图", exact=True)
    choose.select_option("__new__")
    intent = "售后凭证补发"
    page.get_by_label("新意图名称").fill(intent)
    expect(page.get_by_text("该意图尚未配置流程")).to_be_visible()
    button(page, "使用示例流程").click()
    page.get_by_label("流程名称", exact=True).fill("补发申请核验")
    button(page, "保存草稿").click()
    state = page.locator("[data-flow-status]")
    expect(state).to_have_text("已存草稿")
    expect(choose).to_have_value(intent)
    page.goto(contract + "/flows/" + quote(intent))
    expect(page.get_by_label("流程名称", exact=True)).to_have_value("补发申请核验")
    expect(choose).to_have_value(intent)
    work = page.get_by_role("link", name="跟踪处理", exact=True)
    expect(work).to_have_count(0)
    button(page, "演练流程").click()
    result = page.locator("[data-flow-result]")
    expect(result).to_have_attribute("data-flow-result", "waiting")
    expect(result).to_contain_text("申请信息")
    for label, value in [
        ("申请信息", "申请已收到"),
        ("审核结论", "通过"),
        ("办理回执号", "凭证A"),
    ]:
        page.get_by_label("模拟事实 · " + label, exact=True).fill(value)
    expect(result).to_have_count(0)
    button(page, "演练流程").click()
    expect(result).to_have_attribute("data-flow-result", "verified")
    expect(result.locator("li")).to_have_count(3)
    expect(state).to_have_text("已存草稿")
    expect(work).to_have_count(0)
    fits_screen(page)
    page.set_viewport_size({"width": 390, "height": 844})
    fits_screen(page)
    button(page, "启用流程").click()
    expect(state).to_have_text("已启用 v1")
    expect(work).to_have_attribute(
        "href", "#" + contract.split("#", 1)[1] + "/work/" + quote(intent)
    )
    page.reload()
    expect(state).to_have_text("已启用 v1")
    expect(page.get_by_label("模拟事实 · 申请信息")).to_have_value("")
    button(page, "暂停流程").click()
    expect(state).to_have_text("已暂停")
    expect(work).to_have_count(0)
    page.reload()
    expect(state).to_have_text("已暂停")
    expect(work).to_have_count(0)
    fits_screen(page)
