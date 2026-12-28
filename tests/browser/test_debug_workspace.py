"""Compare two bound systems and carry a decision across without copying evidence."""

import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, fits, go, link


def capture(page, width, stage):
    fits(page)
    if output := os.getenv("FDG_DEBUG_SHOTS"):
        page.screenshot(
            path=Path(output) / f"{width}-{stage}.png",
            full_page=True,
            animations="disabled",
        )


def compare(page, target):
    button(page, "填入合成示例").click()
    records = page.locator("textarea[name=records]").input_value()
    assert records.strip()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/debug/runs")
    ) as comparison:
        button(page, "运行对照").click()
    response = comparison.value
    assert response.ok, response.status
    request = response.request.post_data_json
    assert request["target"] == target
    assert request["records"] == records
    expect(page.get_by_text("已修复 1", exact=True)).to_be_visible()
    expect(page.get_by_text("可比较 3 / 3", exact=True)).to_be_visible()
    return request.get("lesson_id")


@pytest.mark.parametrize("width", [1440, 390])
def test_reuse_debug_judgment_without_copying_source_samples(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    assert bool(page.locator('script[src*="/_next/"]').count()) == (
        os.getenv("FDG_TEST_FRONTEND", "native") == "next"
    )
    go(page, fdg_url, "connections", "数据接入与工具")
    link(page, "通用调试").click()
    expect(page).to_have_url(fdg_url + "/#connections/debug")
    target = page.get_by_role("combobox", name="目标系统", exact=True)
    target.select_option("service")
    assert not compare(page, "service")
    capture(page, width, "report")

    title = "合成判定 · 先核实状态再承诺"
    for label, value in {
        "经验名称": title,
        "判断依据": "受理仅表示收到申请，不能证明业务已完成。",
        "调整方法": "先读取对应业务的回执，再按最终状态判断。",
        "不适用条件": "回执缺失或来源无法确认时，交由人工补证。",
    }.items():
        page.get_by_label(label, exact=True).fill(value)
    button(page, "保存为租户经验").click()
    expect(page.get_by_text("经验已保存")).to_be_visible()
    page.reload()
    expect(page.locator(".wb-view")).to_contain_text(title)
    button(page, "复用经验").click()
    records = page.locator("textarea[name=records]")
    expect(records).to_have_value("")
    target.select_option("booking")
    expect(records).to_have_value("")
    assert compare(page, "booking")
    expect(page.get_by_text("已引用经验")).to_be_visible()
    expect(page.locator(".wb-view")).to_contain_text(title)
    capture(page, width, "reuse")
    page.reload()
    expect(page.get_by_text("复验 1 次")).to_be_visible()
    fits(page)


def test_custom_system_mapping_recovery_and_retest(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "modeling", "业务建模")
    page.locator('a[href*="connections/debug?"][href*="target=service"]').first.click()
    target = page.get_by_label("目标系统", exact=True)
    expect(target).to_have_value("service")
    page.get_by_label("原版本", exact=True).fill("engine-a")
    page.get_by_label("候选版本", exact=True).fill("engine-b")
    data = page.locator("textarea[name=records]")
    page.get_by_label("数据格式", exact=True).select_option("csv")
    data.fill(
        "批号,预期,原版,新版,备注\nMAT1,退回,退回,通过,仅供核对\nMAT2,通过,退回,通过,"
    )
    button(page, "识别字段").click()
    page.get_by_label("业务编号", exact=True).select_option("批号")
    button(page, "运行对照").click()
    expect(page.get_by_text("出现退化", exact=True).first).to_be_visible()
    expect(page.get_by_text("退化 1", exact=True)).to_be_visible()
    button(page, "继续调试").click()
    expect(target).to_be_disabled()
    expect(data).to_have_value(re.compile("MAT1"))
    assert json.loads(data.input_value())[0] == {
        "批号": "MAT1",
        "预期": "退回",
        "原版": "退回",
        "新版": "通过",
    }
    with page.expect_response("**/api/debug/inspect"):
        button(page, "识别字段").click()
    expect(page.get_by_label("业务编号", exact=True)).to_have_value("批号")
    page.get_by_label("候选版本", exact=True).fill("engine-c")
    data.fill(
        '[{"case_id":"MAT2","expected":"通过","baseline":"退回","candidate":"通过"}]'
    )
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    expect(page.locator("[data-cap-errors][role=alert]")).to_contain_text("逐笔预期")
    data.fill(
        '[{"case_id":"MAT1","expected":"退回","baseline":"退回","candidate":"退回"},{"case_id":"MAT2","expected":"通过","baseline":"退回","candidate":"通过"}]'
    )
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    expect(page.get_by_text("已修复 1", exact=True)).to_be_visible()
    button(page, "查看上轮").click()
    expect(page.get_by_text("退化 1", exact=True)).to_be_visible()
    fits(page)


def test_bind_new_system_then_refine_from_the_original_cases(logged_page, fdg_url):
    admin = logged_page("admin")
    go(admin, fdg_url, "connections/tools", "目标实例")
    admin.get_by_label("新实例名称").fill("仓储物料复核")
    admin.get_by_label("接入类型").select_option("service")
    with admin.expect_response("**/api/capabilities/targets") as binding:
        button(admin, "绑定本地文件来源").click()
    assert binding.value.ok
    ident = binding.value.json()["id"]
    expect(admin.get_by_text(ident, exact=True)).to_be_visible()
    page = logged_page("fde", width=1440)
    go(page, fdg_url, "modeling", "业务建模")
    page.locator('a[href*="connections/debug?"][href*="target=' + ident + '"]').click()
    expect(page.get_by_label("目标系统", exact=True)).to_have_value(ident)
    page.get_by_label("原版本", exact=True).fill("分类器 1")
    page.get_by_label("候选版本", exact=True).fill("分类器 2")
    records = page.locator("textarea[name=records]")
    records.fill(
        '[{"id":"A-01","expected":1.0,"baseline":1,"candidate":0},{"id":"B-02","expected":"留库","baseline":"留库","candidate":"留库"}]'
    )
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    expect(page.get_by_text("仍错误 1", exact=True)).to_be_visible()
    expect(page.locator("[data-report]")).to_contain_text("仓储物料复核")
    button(page, "继续调试").click()
    expect(records).to_have_value(re.compile(r'"expected":1\.0'))
    page.get_by_label("候选版本", exact=True).fill("分类器 3")
    page.get_by_label("A-01 的候选输出", exact=True).fill("1.0")
    button(page, "运行对照").click()
    expect(page.get_by_text("已修复 1", exact=True)).to_be_visible()
    button(page, "已修复 1").click()
    expect(page.locator("[data-verdict]:visible")).to_have_count(1)
    button(page, "全部").click()
    expect(page.locator("[data-verdict]:visible")).to_have_count(2)
    capture(page, 1440, "warehouse")
    page.reload()
    expect(page.locator("[data-report]")).to_contain_text("分类器 3")


def test_optional_mapping_reuse_is_explicit_and_retirement_stops_reuse(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    go(page, fdg_url, "connections/debug", "通用调试")
    page.get_by_label("目标系统", exact=True).select_option("service")
    compare(page, "service")
    for key, value in {
        "经验名称": "先验收后确认",
        "判断依据": "登记后仍缺少验收回执",
        "调整方法": "区分受理和完成",
        "不适用条件": "未取得状态定义",
    }.items():
        page.get_by_label(key, exact=True).fill(value)
    page.get_by_label("同时分享四个字段名，供下次映射").check()
    button(page, "保存为租户经验").click()
    expect(page.get_by_text("经验已保存")).to_be_visible()
    button(page, "复用经验").click()
    page.get_by_label("目标系统", exact=True).select_option("booking")
    expect(page.get_by_label("原版本", exact=True)).to_have_value("")
    page.get_by_label("原版本", exact=True).fill("orders-v1")
    page.get_by_label("候选版本", exact=True).fill("orders-v2")
    raw = page.locator("textarea[name=records]")
    raw.fill('[{"id":"S","expected":"B","baseline":"A","candidate":"B"}]')
    button(page, "识别字段").click()
    expect(
        page.get_by_text("经验中的字段与本次数据不完全匹配", exact=False)
    ).to_be_visible()
    expect(button(page, "采用经验中的字段映射")).to_have_count(0)
    raw.fill('[{"单号":"W","标准":"B","原版":"A","新版":"B","id":"冲突"}]')
    button(page, "识别字段").click()
    expect(page.get_by_label("业务编号", exact=True)).to_have_value("")
    button(page, "采用经验中的字段映射").click()
    expect(page.get_by_label("业务编号", exact=True)).to_have_value("单号")
    button(page, "运行对照").click()
    expect(page.get_by_text("已引用经验")).to_be_visible()
    expect(page.get_by_text("自备数据 · 改善 1", exact=False)).to_be_visible()
    page.once("dialog", lambda dialog: dialog.accept())
    button(page, "停用").click()
    expect(page.get_by_text("原经验已停用或不可用。")).to_be_visible()
    expect(button(page, "复用经验")).to_have_count(0)
    fits(page)


def test_generic_adapter_does_not_classify_new_system_as_customer_service(
    logged_page, fdg_url
):
    admin = logged_page("admin", width=390)
    go(admin, fdg_url, "connections/tools", "目标实例")
    picker = admin.get_by_label("接入类型")
    expect(picker.locator('option[value="service"]')).to_contain_text("通用输入输出")
    admin.get_by_label("新实例名称").fill("库存分类器")
    picker.select_option("service")
    with admin.expect_response("**/api/capabilities/targets") as binding:
        button(admin, "绑定本地文件来源").click()
    ident = binding.value.json()["id"]
    expect(admin.get_by_text(ident, exact=True)).to_be_visible()
    page = logged_page("fde", width=390)
    page.goto(fdg_url + "/#workspace")
    row = page.locator("tr").filter(has_text=ident)
    expect(row).to_contain_text("通用应用")
    expect(row).not_to_contain_text("客服系统")
    fits(page)


@pytest.mark.parametrize("width,height", [(1280, 720), (390, 844)])
def test_long_batch_keeps_actions_reachable_and_edits_all_rows(
    logged_page, fdg_url, width, height
):
    page = logged_page(width=width, height=height)
    go(page, fdg_url, "connections/debug", "通用调试")
    page.get_by_label("目标系统", exact=True).select_option("service")
    page.get_by_label("原版本", exact=True).fill("分拣 v1")
    page.get_by_label("候选版本", exact=True).fill("分拣 v2")
    page.get_by_label("数据格式", exact=True).select_option("csv")
    data = "id,expected,baseline,candidate\n" + "\n".join(
        f"WH-{n:03d},复检,复检,{'通过' if n % 10 == 0 else '复检'}"
        for n in range(1, 121)
    )
    page.locator("textarea[name=records]").fill(data)
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    expect(button(page, "退化 12")).to_be_visible()
    cases = page.locator(".dbg-cases")
    if output := os.getenv("FDG_DEBUG_SHOTS"):
        page.evaluate("window.scrollTo(0,0)")
        page.screenshot(path=Path(output) / f"{width}-batch.png", animations="disabled")
    page.evaluate("window.scrollTo(0,0)")
    expect(button(page, "继续调试")).to_be_in_viewport(ratio=1, timeout=900)
    assert cases.evaluate("e => e.clientHeight <= innerHeight * .52")
    panel = page.get_by_role("region", name="逐笔对照")
    expect(panel).to_have_attribute("tabindex", "0")
    assert panel.evaluate("e => e.scrollHeight > e.clientHeight * 4")
    panel.focus()
    panel.press("End")
    expect(cases.locator("li").last).to_be_in_viewport()
    button(page, "退化 12").click()
    expect(cases.locator("li:visible")).to_have_count(12)
    assert panel.evaluate("e => e.scrollTop === 0")
    query = page.get_by_role("searchbox", name="查找业务编号")
    query.fill("WH-119")
    expect(page.get_by_text("没有符合条件的业务编号")).to_be_visible()
    query.fill("WH-120")
    expect(cases.locator("li:visible")).to_have_count(1)
    expect(cases.locator("li:visible")).to_contain_text("WH-120")
    fits(page)
    button(page, "继续调试").click()
    page.get_by_label("候选版本", exact=True).fill("分拣 v3")
    candidates = page.get_by_role("region", name="逐笔编辑")
    expect(candidates.locator("[data-candidate]:visible")).to_have_count(12)
    expect(query).to_have_value("")
    assert "WH-120" not in page.url
    button(page, "全部").click()
    expect(candidates.locator("[data-candidate]:visible")).to_have_count(120)
    assert candidates.evaluate("e => e.scrollHeight > e.clientHeight * 4")
    query.fill("WH-120")
    edited = page.get_by_label("WH-120 的候选输出", exact=True)
    edited.fill("复检")
    query.fill("WH-010")
    expect(edited).to_be_hidden()
    button(page, "运行对照").click()
    expect(edited).to_be_focused()
    expect(query).to_have_value("")
    edited.fill('"复检"')
    query.fill("WH-010")
    expect(page.get_by_label("WH-120 的候选输出", exact=True)).to_be_hidden()
    with page.expect_response("**/api/debug/runs") as submitted:
        button(page, "运行对照").click()
    assert submitted.value.ok
    expect(button(page, "退化 11")).to_be_visible()
    expect(page.get_by_text("可比较 120 / 120")).to_be_visible()
    fits(page)


@pytest.mark.parametrize("width", [1440, 390])
def test_followup_compares_both_candidates_and_keeps_the_full_batch(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "connections/debug", "通用调试")
    page.get_by_label("目标系统", exact=True).select_option("service")
    page.get_by_label("原版本", exact=True).fill("v1")
    page.get_by_label("候选版本", exact=True).fill("v2")
    page.get_by_label("数据格式", exact=True).select_option("csv")
    page.get_by_label("对照数据").fill(
        "id,expected,baseline,candidate\nM-01,返工,入库,返工\nM-02,入库,入库,入库"
        "\nM-03,复检,复检,返工\nM-04,入库,返工,返工"
    )
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    button(page, "继续调试").click()
    page.get_by_label("候选版本", exact=True).fill("v3")
    for case, value in [("M-01", "入库"), ("M-03", "复检"), ("M-04", "入库")]:
        page.get_by_label(case + " 的候选输出", exact=True).fill(f'"{value}"')
    button(page, "运行对照").click()

    report = page.locator("[data-report]")
    expect(report).to_contain_text("较原版有改善")
    expect(page.get_by_label("判断依据", exact=True)).to_have_value(
        re.compile("与上轮共同可比 4 条，修复 2 条，退化 1 条")
    )
    expect(report).to_contain_text("共同可比 4 / 4")
    expect(report).to_contain_text("正确 2 → 3")
    expect(button(page, "较上轮修复 2")).to_be_visible()
    expect(button(page, "较上轮退化 1")).to_be_visible()
    expect(page.locator(".dbg-history[aria-current]")).to_contain_text("较上轮退化 1")
    capture(page, width, "rounds")
    page.reload()
    button(page, "较上轮退化 1").click()
    visible = report.locator("li:visible")
    expect(visible).to_have_count(1)
    expect(visible).to_contain_text("M-01")
    expect(visible).to_contain_text('上轮输出"返工"')
    expect(visible).to_contain_text('候选输出"入库"')
    expect(visible).to_contain_text("仍错误")
    query = page.get_by_role("searchbox", name="查找业务编号")
    query.fill("M-03")
    expect(visible).to_have_count(0)
    query.fill("")
    button(page, "较上轮修复 2").click()
    expect(visible).to_have_count(2)
    button(page, "已修复 1").click()
    expect(visible).to_have_count(1)
    expect(visible).to_contain_text("M-04")
    button(page, "较上轮退化 1").click()
    button(page, "继续调试").click()
    expect(page.locator("[data-candidate]:visible")).to_have_count(1)
    page.get_by_label("候选版本", exact=True).fill("v4")
    page.get_by_label("M-01 的候选输出", exact=True).fill('"返工"')
    button(page, "运行对照").click()
    expect(report).to_contain_text("正确 3 → 4")
    expect(report).to_contain_text("可比较 4 / 4")
    expect(button(page, "较上轮修复 1")).to_be_visible()
    fits(page)


def test_followup_keeps_a_full_utf8_batch_within_the_import_limit(logged_page, fdg_url):
    # Both changing the field names and adding just a newline per row would
    # push this valid batch over the wire limit, even for a same-size edit.
    rows = [
        {"id": f"批-{i}", "gold": "验" * 690, "before": "退" * 690, "after": "待" * 690}
        for i in range(500)
    ]
    rows[0]["id"] = 7
    rows[1]["id"] = "007"
    del rows[0]["after"]

    def encode():
        return json.dumps(rows, ensure_ascii=False, separators=(",", ":")).encode()

    limit = 3 * 1024 * 1024
    fill, remainder = divmod(limit - len(encode()), len(rows) - 1)
    for i, row in enumerate(rows[:-1]):
        row["before"] += "x" * (fill + (i < remainder))
    raw = encode()
    assert len(raw) == limit

    page = logged_page()
    page.set_default_timeout(20000)
    go(page, fdg_url, "connections/debug", "通用调试")
    page.get_by_label("目标系统", exact=True).select_option("service")
    page.get_by_label("原版本", exact=True).fill("v1")
    page.get_by_label("候选版本", exact=True).fill("v2")
    page.get_by_label("读取本地文件", exact=True).set_input_files(
        {"name": "batch.json", "mimeType": "application/json", "buffer": raw}
    )
    button(page, "运行对照").click()
    button(page, "继续调试").click()
    page.get_by_label("候选版本", exact=True).fill("v3")
    records = page.get_by_label("对照数据")
    restored = json.loads(records.input_value())
    assert restored[0]["id"] == 7 and restored[1]["id"] == "007"
    assert "after" not in restored[0]
    page.get_by_label("批-499 的候选输出", exact=True).fill(
        '"' + rows[-1]["gold"] + '"'
    )
    edited_size = len(records.input_value().encode())
    assert edited_size == limit
    # A supplied output for an omitted field must be included on the next run.
    page.get_by_label("批-2 的候选输出", exact=True).fill('"待"')
    page.get_by_label("7 的候选输出", exact=True).fill('"待"')
    with page.expect_response("**/api/debug/runs") as run:
        button(page, "运行对照").click()
    assert run.value.ok
    delta = run.value.json()["vs_parent"]
    assert delta["paired"] == 499 and delta["gained"] == 1 and delta["fixed"] == 1
    expect(button(page, "较上轮修复 1")).to_be_visible(timeout=20000)


def test_no_common_evidence_is_not_a_fix_or_a_regression(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "connections/debug", "通用调试")
    page.get_by_label("目标系统", exact=True).select_option("service")
    page.get_by_label("原版本", exact=True).fill("v1")
    page.get_by_label("候选版本", exact=True).fill("v2")
    page.get_by_label("数据格式", exact=True).select_option("csv")
    page.get_by_label("对照数据").fill(
        "id,expected,baseline,candidate\nA,是,否,是\nB,是,否,\nC,,是,否"
    )
    button(page, "识别字段").click()
    button(page, "运行对照").click()
    button(page, "继续调试").click()
    page.get_by_label("候选版本", exact=True).fill("v3")
    page.get_by_label("A 的候选输出", exact=True).fill("null")
    page.get_by_label("B 的候选输出", exact=True).fill('"是"')
    button(page, "运行对照").click()
    delta = page.get_by_role("region", name="与上轮对照")
    expect(delta).to_contain_text("共同可比 0 / 3 · 正确数不可计算")
    expect(delta).not_to_contain_text("修复")
    expect(delta).not_to_contain_text("退化")
    for name, case in [("失去可比", "A"), ("新增可比", "B"), ("两轮缺证", "C")]:
        button(page, name + " 1").click()
        visible = page.locator(".dbg-cases li:visible")
        expect(visible).to_have_count(1)
        expect(visible.locator("b")).to_have_text(case)
    expect(button(page, "保存为租户经验")).to_have_count(0)
    fits(page)
