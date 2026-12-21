"""Exercise the Next.js evidence pages against real tenant-scoped API responses."""

from playwright.sync_api import expect


def assert_fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def link(page, name):
    return page.get_by_role("link", name=name, exact=True)


def test_catalog_long_dialogue_and_alignment_versions(logged_page, fdg_url):
    page = logged_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(fdg_url + "/#samples")
    button(page, "待补证").click()
    expect(link(page, "客服长对话 · 跨 88 轮的门店核对")).to_be_visible()
    expect(link(page, "客服预约改期 · 日期与时刻核对")).to_have_count(0)
    link(page, "客服长对话 · 跨 88 轮的门店核对").click()
    page.get_by_label("跳到轮次").fill("77")
    button(page, "定位").click()
    expect(page.get_by_text("当前材料未提供第 77 轮。")).to_be_visible()
    page.get_by_label("跳到轮次").fill("91")
    button(page, "定位").click()
    expect(page.locator('article[data-turn="91"][data-target="true"]')).to_contain_text(
        "改到下周，还是老地方"
    )
    button(page, "仅关键轮次").click()
    expect(button(page, "仅关键轮次")).to_have_attribute("aria-pressed", "true")

    link(page, "全部样本").click()
    page.get_by_label("检索样本").fill("no-matching-sample")
    button(page, "搜索").click()
    expect(page.get_by_text("没有符合条件的样本")).to_be_visible()
    button(page, "查看全部样本").click()
    page.get_by_label("检索样本").fill("指代")
    button(page, "搜索").click()
    expect(page.locator("tbody tr")).to_have_count(1)
    link(page, "MC-01 轨迹对照").click()
    page.get_by_text("手工调整消息对齐", exact=False).click()
    page.get_by_label("参照消息").select_option("0")
    page.get_by_label("当前消息").select_option("0")
    button(page, "固定此对齐").click()
    expect(page.get_by_text("A 的第 1 条消息 ↔ B 的第 1 条消息")).to_be_visible()
    page.get_by_label("仅看差异").check()
    button(page, "设为目标变化点").click()
    expect(page.get_by_text("自第 3 行起停止横评")).to_be_visible()
    button(page, "保存对齐版本").click()

    versions = page.get_by_label("历史对齐版本")
    expect(versions.locator('option[value="1"]')).to_have_count(1)
    page.reload()
    page.get_by_label("历史对齐版本").select_option("1")
    expect(page.get_by_text("自第 3 行起停止横评")).to_be_visible()
    expect(button(page, "保存对齐版本")).to_have_count(0)
    page.set_viewport_size({"width": 360, "height": 800})
    assert_fits(page)
    page.get_by_label("历史对齐版本").select_option("0")
    expect(button(page, "保存对齐版本")).to_be_enabled()
    expect(page.get_by_text("自第 3 行起停止横评")).to_have_count(0)
    assert not errors


def test_gold_evaluation_versions_and_tenant_scope(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#samples/MC-01/eval")
    button(page, "运行评测").click()
    expect(page.get_by_text("失败 2", exact=True)).to_be_visible()
    expect(page.get_by_text("首个可证偏差在第 2 轮", exact=False)).to_be_visible()
    expect(page.get_by_text("时刻 · 精确匹配 v0", exact=False)).to_be_visible()

    owner = logged_page("owner", width=375)
    owner.goto(fdg_url + "/#rubrics")
    button(owner, "发布新版本").click()
    owner.get_by_label("字段名").fill("时刻")
    owner.get_by_label("比较方法").select_option("normalize")
    owner.get_by_label("适用范围和变更理由").fill("兼容全角时间格式")
    button(owner, "确认发布").click()
    expect(owner.get_by_text("兼容全角时间格式", exact=True)).to_be_visible()
    assert_fits(owner)

    page.get_by_label("证据范围").select_option("io")
    button(page, "运行评测").click()
    expect(page.get_by_text("未知 1", exact=True)).to_be_visible()
    expect(page.get_by_text("首个可证偏差在第 3 轮", exact=False)).to_be_visible()
    expect(page.get_by_text("时刻 · 归一化匹配 v1", exact=False)).to_be_visible()
    link(page, "评测与分析").first.click()
    page.get_by_label("选择评测范围").select_option("full")
    page.locator("button[aria-expanded]").filter(has_text="通过 1 / 3").click()
    expect(page.get_by_text("时刻 · 精确匹配 v0", exact=False)).to_be_visible()
    page.set_viewport_size({"width": 360, "height": 800})
    assert_fits(page)

    page.goto(fdg_url + "/#rubrics")
    expect(page.get_by_text("兼容全角时间格式", exact=True)).to_be_visible()
    expect(button(page, "发布新版本")).to_have_count(0)
    page.get_by_label("切换租户").select_option("hl")
    expect(page.locator(".wb-top")).to_contain_text("仅输入输出")
    expect(page.get_by_label("切换租户")).to_have_value("hl")
    page.goto(fdg_url + "/#samples/MC-01/evaluate")
    scope = page.get_by_label("证据范围")
    expect(scope).to_be_disabled()
    expect(scope).to_have_value("io")
    expect(scope.locator('option[value="full"]')).to_have_count(0)
    expect(page.get_by_text("暂无评测记录")).to_be_visible()
    button(page, "运行评测").click()
    expect(page.get_by_text("未知 1", exact=True)).to_be_visible()
    expect(page.get_by_text("时刻 · 精确匹配 v0", exact=False)).to_be_visible()
    assert_fits(page)
