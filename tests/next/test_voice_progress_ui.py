"""A correction, a local work procedure, and KPI evidence stay independent."""

from urllib.parse import quote

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def link(page, label):
    return page.get_by_role("link", name=label, exact=True)


def test_from_competing_hit_to_targeted_fix_and_independent_retest(
    logged_page, fdg_url
):
    page = logged_page()
    open_demo(page, fdg_url)
    board = page.url
    link(page, "意图迭代").click()
    expect(page.get_by_text("8 个意图待处理")).to_be_visible()
    button(page, "被覆盖线索").click()
    expect(page.get_by_role("button", name="查看意图 ")).to_have_count(2)
    button(page, "查看意图 故障报修").click()
    link(page, "核对线索").click()
    page.get_by_label("人工确认意图").fill("故障报修")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.goto(board + "/progress/" + quote("故障报修"))
    expect(button(page, "查看意图 故障报修")).to_contain_text("待调优")
    link(page, "定向调优").click()
    expect(page.get_by_label("优化目标意图")).to_have_value("故障报修")
    button(page, "自动寻找改进规则").click()
    expect(page.get_by_text("「故障报修」修复 1 / 1", exact=False)).to_be_visible()
    button(page, "启用本项目规则").click()
    expect(page.get_by_text("意图评测 · 规则 v1")).to_be_visible()
    link(page, "查看迭代进度").click()
    expect(button(page, "查看意图 故障报修")).to_contain_text("待复测")
    expect(page.get_by_text("复测通过 0/8", exact=False)).to_be_visible()
    fits_screen(page)


def test_configured_work_for_one_intent_does_not_change_contract(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_demo(page, fdg_url)
    board = page.url
    link(page, "意图迭代").click()
    button(page, "查看意图 退费退款").click()
    link(page, "配置流程").click()
    expect(page.get_by_label("选择意图", exact=True)).to_have_value("退费退款")
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    button(page, "启用流程").click()
    link(page, "跟踪处理").click()
    expect(page.get_by_text("退款未到账", exact=True)).to_be_visible()
    for key, value in [
        ("申请信息", "TICKET-876"),
        ("审核结论", "通过"),
        ("办理回执号", "DEMO-REF-001"),
    ]:
        field = page.get_by_label("登记 " + key, exact=True)
        field.fill(value)
        fits_screen(page)
        button(page, "登记并继续").click()
    expect(page.get_by_text("已满足本地条件", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("人工登记 · 办理回执号", exact=False)).to_be_visible()
    fits_screen(page)
    link(page, "迭代进度").click()
    expect(button(page, "查看意图 退费退款")).to_contain_text("待标注")
    expect(page.get_by_text("流程启用 1/8", exact=False)).to_be_visible()
    expect(page.get_by_role("link", name="跟踪处理", exact=True)).to_be_visible()
    button(page, "查看意图 投诉").click()
    expect(page.get_by_role("link", name="跟踪处理", exact=True)).to_have_count(0)
    page.goto(board)
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    expect(page.get_by_text("还差 20 个百分点", exact=True)).to_be_visible()


def test_recording_one_call_preserves_other_unsaved_input(logged_page, fdg_url):
    page = logged_page()
    open_demo(page, fdg_url)
    page.goto(page.url + "/flows/" + quote("进度查询"))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    button(page, "启用流程").click()
    link(page, "跟踪处理").click()
    calls = page.get_by_role("article")
    expect(calls).to_have_count(2)
    first = calls.filter(has_text="故障工单进度查询")
    second = calls.filter(has_text="服务申请进度查询")
    first.get_by_label("登记 申请信息").fill("A-001")
    second.get_by_label("登记 申请信息").fill("B-002")
    first.get_by_role("button", name="登记并继续").click()
    expect(first.get_by_label("登记 审核结论")).to_be_visible()
    expect(second.get_by_label("登记 申请信息")).to_have_value("B-002")
    page.reload()
    expect(first.get_by_label("登记 审核结论")).to_be_visible()
    expect(second.get_by_label("登记 申请信息")).to_have_value("")
