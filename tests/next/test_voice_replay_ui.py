"""Run browser regressions against real contract snapshots and preview-only deliveries."""

import re
from threading import Event

from playwright.sync_api import expect

from fdg import replay_sandbox
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def open_tasks(page, url, *, label=False):
    open_demo(page, url)
    board = page.url
    if label:
        page.get_by_role("link", name="故障工单进度查询", exact=True).click()
        button(page, "音轨标注").click()
        button(page, "采用建议").click()
        button(page, "保存标注").click()
        expect(
            page.get_by_label("修订历史").locator("option[value='1']")
        ).to_have_count(1)
    page.goto(board + "/replay")
    expect(button(page, "新建回放任务")).to_be_enabled()


def run_task(page, name):
    page.get_by_label("任务名称", exact=True).fill(name)
    button(page, "创建并运行").click()
    expect(page.get_by_role("heading", name=name, exact=True)).to_be_visible()
    expect(page.locator('[data-task-status="completed"]')).to_be_visible(timeout=30000)


def test_replay_candidate_report_share_and_reuse(logged_page, fdg_url):
    page = logged_page()
    open_tasks(page, fdg_url, label=True)
    button(page, "新建回放任务").click()
    button(page, "交换顺序").click()
    page.get_by_label("每批通话数").fill("3")
    page.get_by_label("自动生成报告", exact=True).uncheck()
    page.get_by_label("比较候选规则", exact=True).check()
    keywords = page.get_by_label("候选关键词 1", exact=True)
    keywords.fill(keywords.input_value() + "，回放专用校验词")
    name = "先复核意图，再复核时间"
    run_task(page, name)
    steps = page.get_by_role("list", name="执行阶段").get_by_role("listitem")
    expect(steps.nth(1)).to_contain_text("意图识别")
    expect(steps.nth(2)).to_contain_text("时间质检")
    expect(page.get_by_text("候选准确率", exact=True)).to_be_visible()
    expect(page.get_by_text("评测报告", exact=True)).to_have_count(0)
    page.get_by_role("button", name=re.compile("^查看逐轮结果")).first.click()
    expect(page.get_by_role("link", name="定位标注").first).to_have_attribute(
        "href", re.compile(r"^#voice/.+/annotate/[^/]+/\d+$")
    )
    expect(page.get_by_role("link", name="原通话").first).to_have_attribute(
        "href", re.compile(r"^#voice/.+/call/[^/]+$")
    )
    button(page, "生成报告").click()
    expect(page.get_by_text("评测报告", exact=True)).to_be_visible()
    with page.expect_download() as download:
        button(page, "导出聚合报告").click()
    report = download.value.path().read_text(encoding="utf-8-sig")
    assert name in report and "候选准确率" in report
    assert "DEMO-" not in report
    button(page, "分享看板").click()
    share = page.get_by_role("dialog", name="分享看板")
    share.get_by_label("有效天数").fill("2")
    share.get_by_label("包含异常分类统计").uncheck()
    button(share, "生成分享链接").click()
    expect(share.get_by_label("分享链接", exact=True)).to_have_value(
        re.compile(re.escape(fdg_url) + r"/#voice/.+/shared/[^/]+$")
    )
    page.once("dialog", lambda dialog: dialog.accept())
    button(share, "撤回分享").click()
    expect(share).to_have_count(0)
    button(page, "复用配置").click()
    expect(page.get_by_label("每批通话数")).to_have_value("3")
    expect(page.get_by_label("自动生成报告", exact=True)).not_to_be_checked()
    expect(keywords).to_have_value(re.compile("回放专用校验词"))
    button(page, "取消编排").click()
    page.get_by_role("link", name="全部回放任务", exact=True).click()
    page.get_by_label("任务状态", exact=True).select_option("completed")
    table = page.locator('table[aria-label="回放任务列表"]')
    expect(table.get_by_role("link", name=name)).to_be_visible()
    page.set_viewport_size({"width": 390, "height": 844})
    fits_screen(page)


def test_replay_subscription_auto_optimization_and_preview(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_tasks(page, fdg_url)
    button(page, "管理订阅").click()
    dialog = page.get_by_role("dialog", name="管理订阅")
    channel = dialog.get_by_label("通知渠道", exact=True)
    expect(channel).to_have_value("")
    channel.select_option("preview-email")
    dialog.get_by_label("通知条件").select_option("all")
    button(dialog, "添加订阅").click()
    expect(button(dialog, "取消订阅")).to_be_visible()
    button(dialog, "关闭").click()
    button(page, "新建回放任务").click()
    page.get_by_label("比较候选规则", exact=True).check()
    page.get_by_label("自动优化候选规则", exact=True).check()
    expect(page.get_by_label("比较候选规则", exact=True)).not_to_be_checked()
    page.get_by_role("checkbox", name=re.compile("飞书.*仅预览")).check()
    fits_screen(page)
    run_task(page, "订阅与候选搜索")
    expect(page.get_by_text("评测报告", exact=True)).to_be_visible()
    expect(page.get_by_text("候选优化", exact=True)).to_be_visible()
    previews = page.locator("details summary").filter(has_text="仅预览")
    expect(previews).to_have_count(2, timeout=15000)
    previews.first.click()
    expect(page.locator("details[open] p").first).not_to_be_empty()
    page.get_by_label("通知渠道", exact=True).select_option("preview-wecom")
    button(page, "手动通知").click()
    expect(previews).to_have_count(3, timeout=15000)
    button(page, "管理订阅").click()
    button(dialog, "取消订阅").click()
    expect(dialog.get_by_text("当前合同版本还没有订阅。")).to_be_visible()
    button(dialog, "关闭").click()
    page.get_by_label("筛选逐通结果").select_option("risk")
    expect(page.get_by_label("筛选逐通结果")).to_have_value("risk")
    fits_screen(page)


def test_cancel_in_flight_batch_and_retry_fresh_snapshot(
    logged_page, fdg_url, monkeypatch
):
    # Hold just the first batch so cancellation wins deterministically even on
    # very fast machines. Both the late result and the retry use the real worker.
    claimed, release = Event(), Event()
    evaluate = replay_sandbox.run_batch

    def held(payload):
        if not claimed.is_set():
            claimed.set()
            assert release.wait(20)
        return evaluate(payload)

    monkeypatch.setattr(replay_sandbox, "run_batch", held)
    page = logged_page()
    open_tasks(page, fdg_url)
    button(page, "新建回放任务").click()
    page.get_by_label("任务名称", exact=True).fill("只核对通话时间")
    page.get_by_label("意图识别", exact=True).uncheck()
    expect(page.get_by_label("自动优化候选规则")).to_have_count(0)
    try:
        button(page, "创建并运行").click()
        expect(button(page, "取消任务")).to_be_enabled()
        assert claimed.wait(5)
        before = page.url
        page.once("dialog", lambda dialog: dialog.accept())
        button(page, "取消任务").click()
        expect(page.locator('[data-task-status="cancelled"]')).to_be_visible()
    finally:
        release.set()
    button(page, "重试任务").click()
    expect(page.locator('[data-task-status="completed"]')).to_be_visible(timeout=30000)
    assert page.url != before
    expect(page.get_by_text("意图准确率", exact=True)).to_have_count(0)
    page.get_by_role("link", name="上次任务", exact=True).click()
    expect(page).to_have_url(before)
    expect(page.locator('[data-task-status="cancelled"]')).to_be_visible()
    expect(page.get_by_text("评测报告", exact=True)).to_have_count(0)
