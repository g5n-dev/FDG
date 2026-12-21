"""Customer-turn deep links and non-destructive annotation keyboard navigation."""

import pytest
from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def open_turn(page, fdg_url, title, turn):
    open_demo(page, fdg_url)
    link = page.get_by_role("link", name=title, exact=True)
    expect(link).to_be_visible()
    route = link.get_attribute("href").replace("/call/", "/annotate/")
    page.goto(fdg_url + "/" + route + "/" + str(turn))
    expect(page.get_by_label("定位轮次")).to_be_visible()


@pytest.mark.parametrize("width", [390, 1440])
def test_topbar_refresh_respects_unsaved_annotation(logged_page, fdg_url, width):
    page = logged_page(width=width, height=900)
    open_turn(page, fdg_url, "回访预约改期", 2)
    intent = page.get_by_label("人工确认意图")
    save = button(page, "保存标注")
    refresh = button(page, "刷新页面")
    prompts = []

    def confirm_refresh(dialog):
        prompts.append(dialog.message)
        if len(prompts) == 1:
            dialog.dismiss()
        else:
            dialog.accept()

    page.on("dialog", confirm_refresh)
    intent.fill("延期到周日")
    expect(save).to_be_enabled()
    refresh.click()
    assert len(prompts) == 1 and "未保存" in prompts[0]
    expect(intent).to_have_value("延期到周日")
    expect(page.get_by_label("定位轮次")).to_have_value("2")
    save.click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    with page.expect_response("**/labels"):
        refresh.click()
    expect(intent).to_have_value("延期到周日")
    assert len(prompts) == 1
    intent.fill("放弃这次修改")
    with page.expect_response("**/labels"):
        refresh.click()
    assert len(prompts) == 2
    expect(intent).to_have_value("延期到周日")
    expect(save).to_be_disabled()


def test_dirty_annotation_is_hidden_while_switching_workspace(logged_page, fdg_url):
    page = logged_page(width=390, height=900)
    open_turn(page, fdg_url, "回访预约改期", 2)
    intent = page.get_by_label("人工确认意图")
    intent.fill("上一工作区的草稿")
    expect(button(page, "保存标注")).to_be_enabled()
    prompts = []

    def stay(dialog):
        prompts.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", stay)
    pending = []
    page.route("**/api/switch", lambda route: pending.append(route), times=1)
    workspace = page.get_by_label("切换租户", exact=True)
    with page.expect_request("**/api/switch"):
        workspace.select_option("hl")
    expect(page.get_by_text("正在切换工作区…", exact=True)).to_be_visible()
    expect(intent).to_have_count(0)
    (route,) = pending
    route.continue_()
    expect(workspace).to_have_value("hl")
    expect(intent).to_have_count(0)
    button(page, "刷新页面").click()
    page.reload()
    expect(workspace).to_have_value("hl")
    expect(intent).to_have_count(0)
    assert prompts == []


def test_customer_turn_focus_and_draft_survive_navigation(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_turn(page, fdg_url, "回访预约改期", 2)
    turn = page.get_by_label("定位轮次")
    cursor = page.get_by_label("播放头（毫秒）")
    expect(turn).to_have_value("2")
    expect(cursor).to_have_value("8300")
    expect(page.locator("[data-part='2']")).to_have_attribute("aria-current", "true")
    expect(button(page, "下一客户轮")).to_be_disabled()
    editor = page.get_by_role("textbox", name="人工修订", exact=True)
    editor.fill("改到周日。")
    editor.press("ArrowUp")
    expect(turn).to_have_value("2")
    button(page, "上一客户轮").click()
    expect(cursor).to_have_value("200")
    cursor.fill("1600")
    button(page, "在播放头切分").click()
    expect(page.locator("[data-part]")).to_have_count(5)
    page.get_by_text("发言轨道", exact=True).click()
    page.keyboard.press("ArrowDown")
    expect(page.locator("[data-part='3']")).to_have_attribute("aria-current", "true")
    expect(editor).to_have_value("改到周日。")
    page.keyboard.press("ArrowUp")
    expect(cursor).to_have_value("200")
    turn.select_option("2")
    expect(editor).to_have_value("改到周日。")
    expect(button(page, "保存标注")).to_be_enabled()
    fits_screen(page)


def test_turn_focus_seeks_audio_and_ignores_typing_or_modal(logged_page, fdg_url):
    page = logged_page()
    open_turn(page, fdg_url, "故障工单进度查询", 1)
    expect(button(page, "播放选段")).to_be_enabled()
    expect(page.get_by_label("播放头（毫秒）")).to_have_value("200")
    expect(page.locator("audio")).to_have_js_property("currentTime", 0.2)
    page.keyboard.press("Space")
    expect(button(page, "暂停")).to_be_visible()
    page.keyboard.press("Space")
    expect(button(page, "播放")).to_be_visible()
    page.evaluate(
        "() => {const d=document.createElement('dialog');document.body.append(d);d.showModal()}"
    )
    page.keyboard.press("Space")
    expect(button(page, "播放")).to_be_visible()
    page.keyboard.press("Escape")
    field = page.get_by_label("人工确认意图")
    field.fill("咨询")
    field.press("End")
    field.press("Space")
    expect(field).to_have_value("咨询 ")
    expect(button(page, "播放")).to_be_visible()
    fits_screen(page)


def test_unknown_turn_gives_actionable_warning(logged_page, fdg_url):
    page = logged_page()
    open_turn(page, fdg_url, "回访预约改期", 999)
    warning = page.locator("main").get_by_role("alert")
    expect(warning).to_contain_text("链接中的轮次无效")
    button(page, "下一客户轮").click()
    expect(warning).to_have_count(0)
    expect(page.get_by_label("播放头（毫秒）")).to_have_value("8300")
