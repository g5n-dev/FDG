"""Native background execution and the Next.js operator's report use the same criteria."""

from playwright.sync_api import expect


def test_background_intent_report_and_recent_run_summary(logged_page, fdg_url):
    page = logged_page("fde")
    page.goto(fdg_url + "/#automation")
    page.get_by_role("button", name="冻结样本并启动迭代").click()
    expect(page.get_by_text("验收通过", exact=True)).to_be_visible(timeout=10000)
    report = page.locator("[data-intent-report]")
    expect(report).to_be_visible()
    expect(report.locator("[data-intent-row]")).to_have_count(3)
    expect(report.get_by_text("有改善，未达标", exact=True)).to_have_count(2)
    expect(report).to_contain_text("待处理 0 个")
    expect(report).to_contain_text("开发集已修复 2 个")
    report.get_by_label("只看未达标候选").check()
    expect(report.get_by_text("R2 · 1", exact=True)).to_be_hidden()
    expect(report.get_by_text("R1 · 1", exact=True)).to_be_visible()
    expect(report.get_by_text("R1 · 2", exact=True)).to_be_visible()
    expect(report).to_contain_text("误报 MC-02")
    expect(report).to_contain_text("误报 MC-01")
    for number, status in [(1, "已拒绝"), (2, "待确认")]:
        row = report.locator("[data-intent-row]").filter(has_text=f"R1 · {number}")
        repair = row.locator("[data-intent-repair]")
        expect(repair).to_contain_text("R2·1")
        expect(repair).to_contain_text(f"「{status}」不再回复成功")
        expect(repair).to_contain_text("误报 1 → 0")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    example = report.get_by_text("误报 MC-02", exact=False)
    expect(example).to_be_visible()
    assert example.evaluate("el => el.getBoundingClientRect().right <= innerWidth")
    page.get_by_role("link", name="新建迭代").click()
    expect(page.get_by_text("R1 有未达标候选", exact=False)).to_be_visible()
    expect(page.get_by_text("待处理 0 个", exact=False)).to_be_visible()
