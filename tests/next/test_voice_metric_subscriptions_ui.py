"""Subscribe without losing a draft. Real events are only sent to preview channels."""

import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def open_editor(page, fdg_url):
    open_demo(page, fdg_url)
    _, project, version = page.url.split("#", 1)[1].split("/")
    page.get_by_role("link", name="故障工单进度查询", exact=True).click()
    button(page, "音轨标注").click()
    expect(button(page, "指标订阅")).to_be_visible()
    return project, int(version)


def dialog(page):
    button(page, "指标订阅").click()
    box = page.get_by_role("dialog", name="指标订阅")
    expect(box.get_by_label("订阅指标", exact=True)).to_be_visible()
    return box


def test_subscription_edit_label_event_contract_crossing_and_cancel(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    project, version = open_editor(page, fdg_url)
    note = page.get_by_role("textbox", name="修订说明", exact=True)
    text = "编辑中的复核备注不会随通知发出"
    note.fill(text)
    box = dialog(page)
    metric = box.get_by_label("订阅指标", exact=True)
    op = box.get_by_label("比较方式", exact=True)
    threshold = box.get_by_label("触发阈值", exact=True)
    channel = box.get_by_label("通知渠道", exact=True)
    items = box.get_by_label("我的指标订阅")
    events = box.get_by_label("最近指标事件")
    expect(channel).to_have_value("")
    expect(button(box, "添加订阅")).to_be_disabled()
    metric.select_option("turns")
    op.select_option("gte")
    threshold.fill("3")
    channel.select_option("preview-email")
    expect(threshold).to_have_value("3")
    with page.expect_request(
        lambda r: r.method == "POST" and r.url.endswith("/replays/metrics")
    ) as req:
        button(box, "添加订阅").click()
    assert req.value.post_data_json == {
        "metric": "turns",
        "op": "gte",
        "threshold": 3,
        "channel_id": "preview-email",
    }
    expect(items).to_contain_text("≥ 3")
    button(items, "修改条件").click()
    expect(threshold).to_have_value("3")
    threshold.fill("1")
    button(box, "更新订阅").click()
    expect(items).to_contain_text("≥ 1")
    expect(button(items, "取消订阅")).to_have_count(1)
    button(box, "合同指标").click()
    metric.select_option("autonomous_rate")
    expect(box).to_contain_text("合同当前值 60%")
    expect(threshold).to_have_value("80")
    threshold.fill("101")
    channel.select_option("preview-email")
    expect(button(box, "添加订阅")).to_be_disabled()
    button(box, "恢复默认").click()
    expect(threshold).to_have_value("80")
    op.select_option("lt")
    threshold.fill("55")
    button(box, "添加订阅").click()
    expect(button(items, "取消订阅")).to_have_count(2)
    expect(events).to_contain_text("尚无触发记录")
    fits_screen(page)
    assert box.evaluate("el => el.scrollWidth <= el.clientWidth")
    button(box, "关闭").click()
    expect(note).to_have_value(text)
    strip = page.get_by_role("region", name="已订阅指标")
    call_chip = strip.locator('[data-metric="turns"]')
    business_chip = strip.locator('[data-metric="autonomous_rate"]')
    expect(call_chip).to_contain_text("原始转写")
    expect(call_chip).to_contain_text("≥ 1 轮")
    expect(call_chip).to_contain_text("已命中")
    expect(business_chip).to_contain_text("全合同")
    expect(business_chip).to_contain_text("未命中")
    expect(strip).to_contain_text("未计入草稿")
    call_chip.click()
    expect(threshold).to_have_value("1")
    expect(channel).to_have_value("preview-email")
    button(box, "关闭").click()
    fits_screen(page)
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    expect(call_chip).to_contain_text("本通 · 修订 1")
    dialog(page)
    expect(events).to_contain_text("标注修订 1")
    expect(events).to_contain_text("本通电话")
    expect(events).not_to_contain_text(text)
    expect(events.get_by_text("仅预览", exact=True)).to_have_count(1, timeout=15000)
    expect(events).not_to_contain_text("自主解决率")
    events.get_by_role("link", name="返回本通电话标注").click()
    expect(box).to_have_count(0)

    # A newly adjudicated non-resolution changes the demo denominator from 3/5 to 3/6.
    session = page.request.get(fdg_url + "/api/session").json()
    response = page.request.post(
        fdg_url + "/api/voice/calls",
        headers={
            "X-CSRF-Token": session["csrf"],
            "X-Tenant": session["user"]["tenant"],
        },
        data={
            "project_id": project,
            "contract_version": version,
            "external_id": "mock-threshold-crossing",
            "title": "合成指标订阅样例",
            "duration_ms": 2000,
            "started_at": "2026-11-01T11:30:00+08:00",
            "segments": [
                {
                    "speaker": "customer",
                    "start_ms": 0,
                    "end_ms": 900,
                    "text": "测试进度如何",
                },
                {
                    "speaker": "agent",
                    "start_ms": 1200,
                    "end_ms": 1800,
                    "text": "正在处理",
                },
            ],
            "resolved": False,
            "transferred": False,
            "receipt": "模拟回执-订阅-001",
        },
    )
    assert response.status == 200, response.text()[:250]
    page.set_viewport_size({"width": 1160, "height": 850})
    before = page.url
    note.fill("这条修改尚未保存")
    dialog(page)
    expect(events).to_contain_text(re.compile(r"自主解决率.*50%"))
    expect(events.get_by_text("仅预览", exact=True)).to_have_count(2, timeout=15000)
    jump = events.get_by_role("link", name="打开通话标注")
    destination = (
        before.rsplit("/annotate/", 1)[0] + "/annotate/" + response.json()["id"]
    )
    expect(jump).to_have_attribute("href", "#" + destination.split("#", 1)[1])
    page.once("dialog", lambda prompt: prompt.dismiss())
    jump.click()
    expect(box).to_be_visible()
    assert page.url == before
    page.keyboard.press("Escape")
    expect(note).to_have_value("这条修改尚未保存")
    expect(business_chip).to_contain_text("50%")
    expect(business_chip).to_contain_text("已命中")
    dialog(page)
    page.once("dialog", lambda prompt: prompt.accept())
    jump.click()
    expect(page).to_have_url(destination)
    expect(page.get_by_role("heading", name="合成指标订阅样例")).to_be_visible()
    dialog(page)
    for count in (1, 0):
        button(items, "取消订阅").first.click()
        expect(button(items, "取消订阅")).to_have_count(count)
    expect(items).to_contain_text("暂无指标订阅")
    button(box, "关闭").click()
    expect(strip).to_have_count(0)
    dialog(page)
    expect(button(items, "取消订阅")).to_have_count(0)
    fits_screen(page)


def test_live_selection_must_be_confirmed_and_never_reaches_a_real_recipient(
    logged_page, fdg_url
):
    page = logged_page()
    open_editor(page, fdg_url)
    writes = []

    def fake_channel(route):
        if route.request.method == "GET":
            reply = route.fetch()
            payload = reply.json()
            payload["channels"].append(
                {
                    "id": "test-live",
                    "name": "测试收件组",
                    "kind": "email",
                    "mode": "live",
                    "confirmation_id": "a" * 64,
                }
            )
            route.fulfill(response=reply, json=payload)
        else:
            # Intercept the entire write. No live subscription is ever installed.
            writes.append(route.request.post_data_json)
            route.fulfill(json={"ok": True})

    page.route("**/replays/metrics*", fake_channel)
    box = dialog(page)
    box.get_by_label("通知渠道", exact=True).select_option("test-live")
    page.once("dialog", lambda prompt: prompt.dismiss())
    button(box, "添加订阅").click()
    assert writes == []
    page.once("dialog", lambda prompt: prompt.accept())
    # The acknowledgement starts a separate read. Finish it before the
    # fixture closes the context and interrupts the intercepted route.fetch().
    with page.expect_response(
        lambda response: response.request.method == "GET"
        and "/replays/metrics" in response.url
        and bool(writes)
    ) as refreshed:
        button(box, "添加订阅").click()
    assert refreshed.value.ok and refreshed.value.finished() is None
    expect(box.get_by_role("status")).to_contain_text("订阅已添加")
    assert len(writes) == 1 and writes[0]["confirm_live"] is True
    assert writes[0]["channel_id"] == "test-live"
    assert writes[0]["confirmation_id"] == "a" * 64


def test_local_only_subscription_is_visible_after_save_and_reload(logged_page, fdg_url):
    page = logged_page()
    open_editor(page, fdg_url)
    box = dialog(page)
    box.get_by_label("订阅指标", exact=True).select_option("response_ms")
    box.get_by_label("通知渠道", exact=True).select_option(":workbench")
    button(box, "添加订阅").click()
    expect(box.get_by_label("我的指标订阅")).to_contain_text("仅在标注工作台提醒")
    button(box, "关闭").click()
    strip = page.get_by_role("region", name="已订阅指标")
    expect(strip).to_contain_text("2400 ms")
    page.get_by_role("textbox", name="修订说明", exact=True).fill("仅保存在工作台")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.reload()
    expect(strip).to_contain_text("已命中")
    box = dialog(page)
    events = box.get_by_label("最近指标事件")
    expect(events).to_contain_text("已记录", timeout=10000)
    expect(events).to_contain_text("仅在标注工作台提醒")
    expect(events).not_to_contain_text("仅保存在工作台")
    fits_screen(page)
