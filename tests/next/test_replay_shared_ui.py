"""Open an actual restricted result link and recheck revocation on reload."""

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_replay_ui import open_tasks, run_task


def test_shared_result_is_read_only_and_revocable(logged_page, fdg_url):
    page = logged_page()
    open_tasks(page, fdg_url)
    button(page, "新建回放任务").click()
    title = "仅发起人页面展示的任务标题"
    run_task(page, title)
    button(page, "分享看板").click()
    share = page.get_by_role("dialog", name="分享看板")
    share.get_by_label("包含异常分类统计").uncheck()
    button(share, "生成分享链接").click()
    field = share.get_by_label("分享链接", exact=True)
    expect(field).to_be_visible()
    viewer = page.context.new_page()
    try:
        viewer.set_viewport_size({"width": 390, "height": 844})
        viewer.goto(field.input_value())
        main = viewer.locator("main")
        expect(main.get_by_role("heading", name="评测结果看板")).to_be_visible()
        expect(main).to_contain_text("最低要求 1 轮")
        expect(main).to_contain_text("自主解决率")
        for private in (
            title,
            "DEMO-06",
            "坐席抢话",
            "查看逐轮结果",
            "分享看板",
            "新建回放任务",
        ):
            expect(main).not_to_contain_text(private)
        fits_screen(viewer)
        page.once("dialog", lambda d: d.accept())
        button(share, "撤回分享").click()
        expect(share).to_have_count(0)
        viewer.reload()
        expect(main).to_contain_text("看板链接已失效或不可用")
        expect(main).not_to_contain_text("自主解决率")
    finally:
        viewer.close()
