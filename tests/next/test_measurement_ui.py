"""Check field projections, comparisons and lost receipts using the real API."""

from playwright.sync_api import expect


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def evaluation(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    page.goto(fdg_url + "/#samples/MC-01/eval")
    expect(button(page, "运行评测")).to_be_enabled()
    return page


def assert_fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_preview_only_selected_fields_and_compare_different_rules(logged_page, fdg_url):
    page = evaluation(logged_page, fdg_url)
    result = page.locator("#result")
    button(page, "运行评测").click()
    expect(result).to_contain_text("失败 2")
    page.get_by_role("checkbox", name="日期").uncheck()
    button(page, "预览判定").click()
    expect(result).to_contain_text("预览 · 未保存")
    expect(result).to_contain_text("通过 3")
    expect(result).to_contain_text("仅部分字段")
    expect(result).not_to_contain_text("日期")
    expect(page.locator("#history button[aria-expanded]")).to_have_count(1)
    page.get_by_role("checkbox", name="时刻").uncheck()
    expect(button(page, "运行评测")).to_be_disabled()
    expect(button(page, "预览判定")).to_be_disabled()
    expect(result).not_to_contain_text("预览 · 未保存")
    page.get_by_role("checkbox", name="时刻").check()
    button(page, "运行评测").click()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(2)
    expect(result).to_contain_text("仅部分字段")
    button(page, "对比共同可判项").click()
    expect(page.locator("[data-comparison]")).to_contain_text("断言字段")
    page.reload()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(2)
    expect(page.locator("#history button[aria-expanded]").last).to_contain_text(
        "通过 1 / 3"
    )
    assert_fits(page)


def test_comparison_uses_paired_denominator_and_ignores_missing_evidence(
    logged_page, fdg_url
):
    page = evaluation(logged_page, fdg_url)
    button(page, "运行评测").click()
    expect(page.locator("#result")).to_contain_text("失败 2")
    page.get_by_label("证据范围").select_option("io")
    button(page, "运行评测").click()
    expect(page.locator("#result")).to_contain_text("未知 1")
    button(page, "对比共同可判项").click()
    pair = page.locator("[data-comparison]")
    for expected in (
        "共同可判 2 项",
        "仅 A 可判 1",
        "仅 B 可判 0",
        "A 通过 1 / 2",
        "B 通过 1 / 2",
    ):
        expect(pair).to_contain_text(expected)
    expect(pair.locator("tbody tr")).to_have_count(3)
    expect(pair.locator("tbody tr").first).to_contain_text("未知")
    assert_fits(page)
    a = page.get_by_label("报告 A", exact=True)
    a.select_option(page.get_by_label("报告 B", exact=True).input_value())
    expect(pair).not_to_contain_text("共同可判 2 项")
    expect(button(page, "对比共同可判项")).to_be_disabled()

    # A third run replaces an existing pair, including the disabled selector.
    previous = a.input_value()
    button(page, "运行评测").click()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(3)
    expect(button(page, "对比共同可判项")).to_be_enabled()
    expect(a).to_have_value(previous)
    expect(page.get_by_label("报告 B", exact=True)).not_to_have_value(previous)


def test_comparator_failure_is_not_missing_evidence(logged_page, fdg_url, monkeypatch):
    page = evaluation(logged_page, fdg_url)

    def fault(*args):
        raise RuntimeError("fault injection")

    with monkeypatch.context() as scope:
        scope.setattr("fdg.trajectory.matches", fault)
        button(page, "运行评测").click()
        expect(page.locator("#result")).to_contain_text("执行异常 3")
    expect(page.locator("#result")).to_contain_text("未知 0")
    expect(page.locator("#result")).to_contain_text("不可计算")
    button(page, "运行评测").click()
    button(page, "对比共同可判项").click()
    pair = page.locator("[data-comparison]")
    expect(pair).to_contain_text("共同可判 0 项")
    expect(pair).to_contain_text("通过率不可计算")
    expect(pair).to_contain_text("仅 B 可判 3")
    expect(pair.locator("tbody tr").first).to_contain_text("执行异常")
    page.goto(fdg_url + "/#insights")
    expect(page.get_by_text("执行异常 3", exact=True)).to_be_visible()
    expect(page.get_by_text("未知 0", exact=True)).to_be_visible()
    assert_fits(page)


def test_retry_after_lost_saved_receipt_does_not_duplicate_history(
    logged_page, fdg_url
):
    page = evaluation(logged_page, fdg_url)
    operations = []

    def lose_first_receipt(route):
        operations.append(route.request.post_data_json["operation_id"])
        if len(operations) == 1:
            assert route.fetch().ok
            route.abort()
        else:
            route.continue_()

    page.route("**/api/samples/MC-01/evaluate", lose_first_receipt)
    button(page, "运行评测").click()
    expect(page.get_by_role("alert").filter(has_text="无法连接服务")).to_be_visible()
    button(page, "运行评测").click()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(1)
    assert len(operations) == 2 and operations[0] == operations[1]
    button(page, "运行评测").click()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(2)
    assert operations[2] != operations[1]
    page.reload()
    expect(page.locator("#history button[aria-expanded]")).to_have_count(2)
