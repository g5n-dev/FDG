"""Verify the agreement and observed follow-up cohort through the real Next UI."""

import json
import re

from playwright.sync_api import expect


def link(page, name):
    return page.get_by_role("link", name=name, exact=True)


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def test_new_contract_missing_denominator_and_immutable_versions(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    page.goto(fdg_url + "/#voice")
    link(page, "新建语音项目").click()
    for label, value in (
        ("项目名称", "智能客服热线"),
        ("合同编号", "JC-VOICE-2026"),
        ("考核开始日", "2026-01-01"),
        ("考核结束日", "2026-12-31"),
        ("条款编号与原文", "第 3 条，自主解决率至少 85%。"),
        ("自主解决率目标值", "85"),
        ("最少可判通话数", "3"),
        ("最低证据覆盖率（%）", "80"),
    ):
        page.get_by_label(label, exact=True).fill(value)
    button(page, "创建项目并关联目标").click()
    versions = page.get_by_label("切换合同版本")
    expect(versions).to_have_value("1")
    expect(page.get_by_text("合同指标证据不足", exact=True)).to_be_visible()
    north = page.locator("section").filter(
        has=page.get_by_role("heading", name="自主解决率", exact=True)
    )
    expect(north).to_contain_text("可判 0 / 0 通")
    expect(north).to_contain_text("尚未满足证据门槛")
    expect(north).to_contain_text("—目标 ≥ 85%")
    link(page, "整改复测").click()
    expect(button(page, "冻结基线并启动复测")).to_be_disabled()
    link(page, "合同与口径").click()
    expect(
        page.get_by_text("第 3 条，自主解决率至少 85%。", exact=True)
    ).to_be_visible()
    link(page, "新增合同版本").click()
    expect(page.get_by_label("自主解决率目标值")).to_have_value("85")
    page.get_by_label("条款编号与原文").fill("补充协议，自主解决率至少 92%。")
    page.get_by_label("自主解决率目标值").fill("92")
    button(page, "保存为新版本").click()
    expect(versions).to_have_value("2")
    expect(north).to_contain_text("目标 ≥ 92%")
    versions.select_option("1")
    expect(north).to_contain_text("目标 ≥ 85%")
    link(page, "合同与口径").click()
    expect(page.get_by_text("历史版本", exact=True)).to_be_visible()
    expect(
        page.get_by_text("第 3 条，自主解决率至少 85%。", exact=True)
    ).to_be_visible()
    expect(link(page, "新增合同版本")).to_have_count(0)
    versions.select_option("2")
    expect(north).to_contain_text("目标 ≥ 92%")
    link(page, "合同与口径").click()
    expect(
        page.get_by_text("补充协议，自主解决率至少 92%。", exact=True)
    ).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def import_followup(page, number):
    link(page, "导入整改后的通话").click()
    payload = {
        "title": f"服务进度回访 {number}",
        "external_id": f"FOLLOW-UP-{number}",
        "started_at": f"2026-12-{17 + number}T10:30:00+08:00",
        "duration_ms": 5500,
        "segments": [
            {
                "speaker": "customer",
                "start_ms": 200,
                "end_ms": 1800,
                "text": "什么时候能收到回访？",
            },
            {
                "speaker": "agent",
                "start_ms": 2300,
                "end_ms": 4800,
                "text": "已核实师傅下午两点到达。",
            },
        ],
        "resolved": True,
        "transferred": False,
        "receipt": f"师傅确认回执 JC-{number}",
    }
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": f"followup-{number}.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    button(page, "导入通话").click()
    expect(page.get_by_text("已解决", exact=True)).to_be_visible()
    page.get_by_role("link", name=re.compile("智能客服 · 综合服务热线")).click()
    link(page, "整改复测").click()


def test_freeze_demo_observe_three_real_imports_and_close(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#voice")
    button(page, "载入智能客服演示").click()
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    link(page, "整改复测").click()
    page.get_by_label("已实施的调优措施").fill("识别进度查询后直接查单并核对服务回执。")
    page.get_by_label("最少新增可判通话数").fill("3")
    button(page, "冻结基线并启动复测").click()
    cycle = page.locator("section").filter(
        has=page.get_by_text("识别进度查询后直接查单并核对服务回执。", exact=True)
    )

    def metric(label):
        return cycle.get_by_text(label, exact=True).locator("..").locator("b")

    def delta(label):
        return cycle.get_by_role("group", name=label + "复测变化").locator(
            "[data-trend]"
        )

    expect(metric("基线 · 自主解决率")).to_have_text("60%")
    expect(metric("观察组")).to_have_text("—")
    expect(metric("可判 / 最少")).to_have_text("0 / 3")
    expect(delta("自主解决率")).to_have_attribute("data-trend", "missing")
    expect(page.get_by_text("不代表因果关系或正式验收", exact=False)).to_be_visible()
    for number in (1, 2, 3):
        import_followup(page, number)
        expect(metric("已新增通话")).to_have_text(str(number))
        expect(metric("基线 · 自主解决率")).to_have_text("60%")
        expect(metric("观察组")).to_have_text("100%")
        expect(metric("可判 / 最少")).to_have_text(f"{number} / 3")
        status = (
            cycle.get_by_role("heading", name=re.compile("复测进行中"))
            .locator("..")
            .locator("span")
        )
        expect(status).to_have_text("采集中" if number < 3 else "达标")
        # Until the observation qualifies, only the numerical direction is known.
        expect(delta("自主解决率")).to_have_attribute(
            "data-trend", "up" if number < 3 else "better"
        )
        expect(delta("首响时延 P95")).to_have_attribute(
            "data-trend", "down" if number < 3 else "better"
        )

    # The whole contract includes the original six calls. The three-call
    # observation passing cannot turn the full-period result into a pass.
    expect(page.get_by_text("可判 8 / 9 通", exact=True)).to_be_visible()
    expect(page.get_by_text("合同指标未达标", exact=True)).to_be_visible()
    cycle.get_by_text("结束本次复测", exact=True).click()
    button(page, "确认结束复测").click()
    expect(cycle.get_by_role("heading", name=re.compile("复测已结束"))).to_be_visible()
    page.reload()
    expect(cycle.get_by_role("heading", name=re.compile("复测已结束"))).to_be_visible()
    expect(metric("基线 · 自主解决率")).to_have_text("60%")
    expect(metric("观察组")).to_have_text("100%")
    expect(button(page, "冻结基线并启动复测")).to_be_enabled()
    page.set_viewport_size({"width": 320, "height": 844})
    expect(delta("自主解决率")).to_contain_text("改善")
    expect(delta("自主解决率")).to_contain_text("+40个百分点")
    expect(delta("首响时延 P95")).to_contain_text("改善")
    expect(delta("首响时延 P95")).to_contain_text("-2,900 ms")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_contract_date_shortcuts_use_shanghai_and_keep_one_day_valid(
    logged_page, fdg_url
):
    page = logged_page(width=320, height=844)
    page.goto(fdg_url + "/#voice")
    # Still January in UTC, already leap-year February in Shanghai.
    page.clock.set_fixed_time("2024-01-31T16:10:00Z")
    link(page, "新建语音项目").click()
    start = page.get_by_label("考核开始日", exact=True)
    end = page.get_by_label("考核结束日", exact=True)
    submit = button(page, "创建项目并关联目标")
    for name, first, last in (
        ("本月", "2024-02-01", "2024-02-29"),
        ("本季度", "2024-01-01", "2024-03-31"),
        ("今年", "2024-01-01", "2024-12-31"),
    ):
        button(page, name).click()
        expect(start).to_have_value(first)
        expect(end).to_have_value(last)
    start.fill("2024-02-29")
    end.fill("2024-02-28")
    expect(page.locator("form").get_by_role("alert")).to_contain_text("早于")
    expect(submit).to_be_disabled()
    end.fill("2024-02-29")
    expect(submit).to_be_enabled()
    expect(start).not_to_have_attribute("aria-invalid", "true")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
