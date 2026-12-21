"""From a contract miss to corrected intent, replay, and scoped publication."""

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def test_contract_filters_annotation_intent_replay_and_publication(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    open_demo(page, fdg_url)
    board = page.url
    title = page.get_by_role("link", name="故障工单进度查询", exact=True)
    rows = page.locator("tbody tr")
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    expect(page.get_by_text("还差 20 个百分点", exact=True)).to_be_visible()
    expect(rows).to_have_count(6)
    page.get_by_text("按意图追查自主解决率", exact=False).click()
    button(page, "进度查询 · 未自主解决 1 通").click()
    expect(rows).to_have_count(1)
    expect(title).to_be_visible()
    page.get_by_label("质检范围").select_option("all")
    page.get_by_label("机器意图").select_option(label="投诉")
    expect(rows).to_have_count(1)
    expect(rows).to_contain_text(["服务投诉转接"])
    page.get_by_label("机器意图").select_option("")
    page.get_by_label("质检范围").select_option("unknown")
    expect(rows).to_contain_text(["退款未到账"])
    page.get_by_label("质检范围").select_option("risk")
    expect(rows).to_have_count(3)
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    title.click()
    button(page, "音轨标注").click()
    page.get_by_label("人工确认意图").fill("故障报修")
    page.get_by_label("会话标签").fill("售后")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.goto(page.url.replace("/annotate/", "/quality/"))
    for label in ["字错率 CER", "角色时间一致率", "响应超时", "不匹配"]:
        expect(page.get_by_text(label, exact=True)).to_be_visible()
    fits_screen(page)
    page.goto(board + "/intents")
    button(page, "自动寻找改进规则").click()
    expect(page.get_by_text("修复 1 轮，退化 0 轮", exact=False)).to_be_visible()
    expect(page.get_by_label("意图名称 5", exact=True)).to_have_value("故障报修")
    button(page, "还原当前规则").click()
    expect(button(page, "启用本项目规则")).to_have_count(0)
    button(page, "自动寻找改进规则").click()
    fits_screen(page)
    button(page, "启用本项目规则").click()
    expect(page.get_by_text("意图评测 · 规则 v1", exact=True)).to_be_visible()
    page.goto(board)
    page.get_by_label("机器意图").select_option(label="故障报修")
    page.get_by_label("对话或片段标签").fill("售后")
    button(page, "筛选").click()
    expect(rows).to_have_count(1)
    expect(title).to_be_visible()
    expect(page.get_by_text("还差 20 个百分点", exact=True)).to_be_visible()
    fits_screen(page)
