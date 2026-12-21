"""Verify independent edits, immutable history, and optional ASR suggestions."""

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo, open_import


def test_annotation_without_recording_turns_boundaries_history(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_import(page, fdg_url)
    button(page, "填入示例").click()
    button(page, "导入通话").click()
    button(page, "音轨标注").click()
    parts = page.locator("button[data-part]")
    expect(parts).to_have_count(4)
    expect(page.get_by_text("仅有转写，可通过时间尺定位和切分")).to_be_visible()
    first = page.get_by_role("textbox", name="人工修订", exact=True)
    original = first.input_value()
    page.get_by_label("播放头（毫秒）").fill("1600")
    button(page, "在播放头切分").click()
    expect(parts).to_have_count(5)
    expect(page.get_by_label("结束毫秒")).to_have_value("1600")
    button(page, "合并下一段").click()
    expect(parts).to_have_count(4)
    expect(first).to_have_value(original)
    page.get_by_label("选中第 1 段").check()
    page.get_by_label("选中第 3 段").check()
    button(page, "批量设为坐席").click()
    button(page, "保存标注").click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "保留一段客户发言"
    )
    page.get_by_label("选中第 1 段").check()
    page.get_by_label("选中第 3 段").check()
    button(page, "批量设为客户").click()
    intent = page.get_by_label("人工确认意图")
    expect(intent).to_have_value("")
    button(page, "采用建议").click()
    expect(intent).to_have_value("预约改期")
    first.fill("我的预约已经改到周日了吗？")
    page.get_by_label("片段标签").fill("确认，预约")
    page.get_by_label("开始毫秒").fill("410")
    parts.nth(1).click()
    page.get_by_label("轮次划分").select_option("new")
    parts.nth(2).click()
    page.get_by_role("checkbox", name="第 1 轮", exact=True).check()
    page.get_by_role("checkbox", name="第 2 轮", exact=True).check()
    page.get_by_label("会话标签").fill("售后,改期")
    page.get_by_label("修订说明").fill("依据原始转写复核改期请求。")
    fits_screen(page)
    button(page, "保存标注").click()
    history = page.get_by_label("修订历史")
    expect(history.locator("option[value='1']")).to_have_count(1)
    page.reload()
    expect(first).to_have_value("我的预约已经改到周日了吗？")
    expect(page.get_by_label("片段标签")).to_have_value("确认，预约")
    expect(page.get_by_label("开始毫秒")).to_have_value("410")
    expect(intent).to_have_value("预约改期")
    parts.nth(2).click()
    expect(intent).to_have_value("")
    for name in ("第 1 轮", "第 2 轮"):
        expect(page.get_by_role("checkbox", name=name, exact=True)).to_be_checked()
    page.get_by_label("修订说明").fill("尚未保存的批注")
    history.select_option("0")
    expect(first).to_be_disabled()
    expect(first).to_have_value(original)
    expect(page.get_by_label("会话标签")).to_have_value("")
    button(page, "返回当前标注").click()
    expect(page.get_by_label("修订说明")).to_have_value("尚未保存的批注")
    fits_screen(page)


def test_authorized_range_asr_requires_explicit_confirmation(logged_page, fdg_url):
    page = logged_page()
    open_demo(page, fdg_url)
    page.get_by_role("link", name="故障工单进度查询", exact=True).click()
    button(page, "音轨标注").click()
    button(page, "播放选段").click()
    expect(button(page, "暂停")).to_be_visible()
    button(page, "暂停").click()
    page.get_by_label("播放倍速").select_option("1.5")
    editor = page.get_by_role("textbox", name="人工修订", exact=True)
    current = editor.input_value()
    endpoint = "**/transcribe"
    page.route(
        endpoint, lambda route: route.fulfill(status=503, json={"detail": "未配置"})
    )
    button(page, "识别选段").click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "未配置语音识别模型"
    )
    expect(editor).to_have_value(current)
    page.unroute(endpoint)
    suggestion = "请帮我核实故障报修进度。"
    page.route(
        endpoint,
        lambda route: route.fulfill(json={"text": suggestion, "model": "test-asr"}),
    )
    with page.expect_request(endpoint) as request:
        button(page, "识别选段").click()
    assert request.value.post_data_json == {
        "start_ms": int(page.get_by_label("开始毫秒").input_value()),
        "end_ms": int(page.get_by_label("结束毫秒").input_value()),
    }
    expect(button(page, "采用识别结果")).to_be_enabled()
    expect(editor).to_have_value(current)
    button(page, "采用识别结果").click()
    expect(editor).to_have_value(suggestion)
    expect(page.get_by_label("人工确认意图")).to_have_value("")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.reload()
    expect(editor).to_have_value(suggestion)
    expect(page.get_by_label("人工确认意图")).to_have_value("")


def test_annotation_retry_and_concurrent_editor_keep_draft(logged_page, fdg_url):
    page = logged_page()
    open_import(page, fdg_url)
    button(page, "填入示例").click()
    button(page, "导入通话").click()
    button(page, "音轨标注").click()
    expect(button(page, "采用建议")).to_be_visible()
    peer = page.context.new_page()
    peer.goto(page.url)
    expect(button(peer, "采用建议")).to_be_visible()
    peer.get_by_label("修订说明").fill("冲突时不要丢弃的草稿")
    page.get_by_role("textbox", name="人工修订", exact=True).fill("请确认工单进度。")
    expect(page.get_by_text("保存后会重新计算建议", exact=False)).to_be_visible()
    expect(button(page, "采用建议")).to_have_count(0)
    operations = []

    def lose_first_receipt(route):
        if route.request.method != "POST":
            route.continue_()
            return
        operations.append(route.request.post_data_json["operation"])
        if len(operations) == 1:
            assert route.fetch().ok
            route.abort()
        else:
            route.continue_()

    page.route("**/labels", lose_first_receipt)
    button(page, "保存标注").click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text("无法连接服务")
    button(page, "保存标注").click()
    history = page.get_by_label("修订历史")
    expect(history.locator("option[value='1']")).to_have_count(1)
    assert len(operations) == 2 and operations[0] == operations[1]
    button(peer, "保存标注").click()
    expect(peer.locator("main").get_by_role("alert")).to_contain_text("已有新版本")
    expect(peer.get_by_label("修订说明")).to_have_value("冲突时不要丢弃的草稿")
    peer.once("dialog", lambda dialog: dialog.accept())
    button(peer, "重新载入最新版本").click()
    expect(peer.get_by_role("textbox", name="人工修订", exact=True)).to_have_value(
        "请确认工单进度。"
    )
    expect(peer.get_by_label("修订历史").locator("option[value='2']")).to_have_count(0)
    peer.close()
