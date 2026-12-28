"""Capture README screenshots from the local Next.js export and isolated demo data."""

import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.frontend import EXPORT
from tests.browser.test_cap_browser import button, fits, go
from tests.next.test_voice_assessments_ui import create_project
from tests.test_voice_assessments import annotate, sample
from tests.test_voice_contract import PROJECTS

pytest_plugins = ["tests.browser.conftest"]
DEST = Path(__file__).resolve().parents[2] / "docs/media"


@pytest.fixture(autouse=True)
def local(monkeypatch):
    if not (EXPORT / "index.html").is_file():
        pytest.fail("请先构建 Next.js 工作台。")
    monkeypatch.setenv("FDG_TEST_FRONTEND", "next")


def capture(page, name, panel=None):
    page.mouse.move(0, 0)
    page.locator(".toast").first.wait_for(state="hidden", timeout=8500)
    page.evaluate("document.fonts.ready")
    if panel is None:
        page.evaluate("window.scrollTo(0, 0)")
    else:
        panel.evaluate("el => el.scrollIntoView({block:'center'})")
    expect(page.locator("input[type=password]:visible")).to_have_count(0)
    fits(page)
    DEST.mkdir(parents=True, exist_ok=True)
    (panel or page).screenshot(
        path=DEST / f"{name}.png", animations="disabled", caret="hide"
    )


def test_dashboard_and_connectors(logged_page, fdg_url):
    page = logged_page("fde", width=1320, height=790)
    expect(button(page, "收起侧栏")).to_be_visible()
    expect(page.locator("[data-group]")).to_have_count(2)
    capture(page, "dashboard")

    page.set_viewport_size({"width": 1320, "height": 902})
    go(page, fdg_url, "connections/connectors", "发现工具")

    def example():
        page.locator("[data-protocol=MCP]").click()
        button(page, "填入示例").click()

    example()
    button(page, "解析目录").click()
    page.locator("#cap-discovery [name=name]").fill("客服平台 · 对话读取")
    button(page, "登记插件").click()
    button(page, "启用").click()
    expect(button(page, "停用")).to_be_visible()
    example()
    capture(page, "connectors")


def seed_tts(send):
    # Eight shared inputs, two versions and one synthetic reviewer. No audio.
    titles = [
        "改期确认",
        "到站通知",
        "预约提醒",
        "费用明细",
        "营业时间",
        "订单查询",
        "进度播报",
        "退订确认",
    ]
    offsets = [-12, -6, 0, 14, 6, -14, 0, 12]
    for model, version, delay, likeness, naturalness, pronunciation in [
        (
            "语音合成 A",
            "1.0",
            480,
            [3, 3, 4, 2] * 2,
            [4, 3] * 4,
            [5, 5, 5, 5, 4, 5, 5, 4],
        ),
        (
            "语音合成 B",
            "2.0",
            320,
            [4, 4, 5, 4] * 2,
            [4, 5, 4, 4] * 2,
            [5, 4, 4, 5, 4, 4, 4, 4],
        ),
    ]:
        for i, title in enumerate(titles):
            key = f"trial-{i + 1}"
            sid = f"{key}-{model[-1]}"
            send(
                "",
                sample(
                    id=sid,
                    model=model,
                    version=version,
                    title=title,
                    evidence={"input_key": key, "first_audio_ms": delay + offsets[i]},
                ),
            )
            ratings = {
                "human_likeness": likeness[i],
                "naturalness": naturalness[i],
                "pronunciation": pronunciation[i],
                "intelligibility": 5,
                "prosody": 4,
            }
            send(f"/{sid}/annotations", annotate(ratings=ratings))


def seed_service(send):
    turns = [
        ("user", 0, 2100, "请帮我把预约改到周五下午。"),
        ("agent", 2400, 5150, "好的，周五下午三点还有空位，我帮您确认。"),
        ("user", 4850, 6800, "等一下，我说错了，是周六下午。"),
        ("agent", 7090, 9460, "明白，改为周六下午。三点可以吗？"),
    ]
    for i, title in enumerate(("客户纠正日期", "用户修正时间", "中途更正日期")):
        send(
            "",
            sample(
                id=f"booking-{i}",
                title="预约改期 · " + title,
                scenario="service",
                model="客服 Agent",
                version="2.0",
                duration_ms=9800,
                evidence={
                    "input_key": f"booking-{i}",
                    "turns": [
                        {"role": role, "start_ms": start, "end_ms": end, "text": text}
                        for role, start, end, text in turns
                    ],
                    "turn_timing_complete": True,
                    "predicted_interruption_intents": [
                        {"turn": 3, "intent": "correction"}
                    ],
                },
            ),
        )


def test_voice_assessments(logged_page, fdg_url):
    page = logged_page(width=1440, height=1700)
    create_project(page, fdg_url)
    project = page.url.split("#voice/")[1].split("/")[0]
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": session["user"]["tenant"], "X-CSRF-Token": session["csrf"]}
    url = f"{fdg_url}{PROJECTS}/{project}/contracts/1/assessments/samples"

    def send(path, data):
        result = page.request.post(url + path, headers=headers, data=data)
        assert result.ok, result.status

    seed_tts(send)
    seed_service(send)
    page.reload()
    page.get_by_label("对比基线").select_option(label="语音合成 A · 1.0 · zh-CN")
    page.get_by_label("对比候选").select_option(label="语音合成 B · 2.0 · zh-CN")
    report = page.get_by_role("region", name="统计分析")
    table = report.get_by_role("table", name="场景配对对比")
    report.get_by_role("button", name="有变化").click()
    expect(table.locator("tbody tr")).to_have_count(4)
    for key, change, trend in [
        ("naturalness", "+0.75分", "better"),
        ("human_likeness", "+1.25分", "better"),
        ("pronunciation", "-0.5分", "worse"),
        ("first_audio", "-160 ms", "better"),
    ]:
        row = table.get_by_role("row").filter(has_text=f"tts.{key}@1")
        expect(row).to_contain_text(change)
        expect(row.locator("[data-trend]")).to_have_attribute("data-trend", trend)
    report.get_by_role("heading").click()
    capture(page, "tts-comparison", report)

    page.set_viewport_size({"width": 1584, "height": 1700})
    button(page, "智能客服").click()
    button(page, "开始连续标注").click()
    panel = page.get_by_role("region", name="标注工作区")
    form = panel.get_by_role("form", name="样本标注")
    progress = panel.get_by_role("progressbar", name="本轮标注进度")
    for index in range(2):
        expect(progress).to_have_attribute("aria-valuenow", str(index))
        expect(form).to_contain_text("已评 0 / 5")
        for rating in (
            "答案有据性 4 分",
            "多轮上下文保持 5 分",
            "业务规范遵守 4 分",
            "服务有效性 4 分",
            "打断恢复质量 5 分",
        ):
            button(form, rating).click()
        expect(form).to_contain_text("已评 5 / 5")
        if index == 0:
            button(form, "保存并下一条").click()
    panel.get_by_role("button", name=re.compile("^用户打断 Agent")).click()
    expect(panel).to_contain_text("让话延迟 300 ms")
    panel.get_by_label("打断意图", exact=True).select_option("correction")
    form.get_by_label("本次标注说明").fill(
        "用户在第 3 轮修正日期。客服让话后采纳新日期，并在继续预约前再次确认。"
    )
    capture(page, "agent-annotation", panel)


def test_delivery_editor_and_baseline(logged_page, fdg_url, tmp_path):
    from fdg.main import create_app
    from tests.browser.test_delivery import command, view
    from tests.support import client_for
    from tests.test_delivery_contracts import URL, accept, act, blueprint, post, submit

    page = logged_page("fde", width=1570, height=1480)
    view(page, fdg_url, "/new")
    command(page, "编辑 DSL")
    command(page, "填入示例")
    expect(page.locator("#dl-source")).to_have_value(re.compile("DEMO-042"))
    command(page, "校验并预览")
    page.locator("[name=previewTask]").select_option("T3")
    expect(page.locator("[data-confirm]")).to_have_count(2)
    expect(page.locator("[data-surface]")).to_contain_text("金标 v1")
    capture(page, "delivery-editor", page.locator("[data-dsl]"))

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde, client_for(app, "approver") as ap:
        draft = post(fde, URL, definition=blueprint()["definition"])
        current = act(fde, draft, "activate")
        for i in (1, 2):
            current = accept(ap, submit(fde, current, i), i)
    page.set_viewport_size({"width": 1340, "height": 1290})
    view(page, fdg_url, "/contract/" + current["id"] + "/1")
    page.get_by_role("link", name="开始评测").click()
    command(page, "预览判定")
    result = page.get_by_role("region", name="评测结果")
    expect(result).to_contain_text("1 / 3")
    expect(result).to_contain_text("第 4 轮恢复")
    expect(result.locator("[data-verdict=failed]")).to_have_count(2)
    result.locator("[data-audit] summary").click()
    result.get_by_role("combobox", name="跟踪字段").select_option(label="日期")
    expect(result.locator(".dl-trail b")).to_have_text(["周六", "周六", "周日"])
    capture(page, "delivery-baseline", result)

    page.set_viewport_size({"width": 1536, "height": 1530})
    view(page, fdg_url, "/outcomes/" + current["id"] + "/1")
    command(page, "护栏越线")
    expect(page.locator("[name=reference]")).to_have_value("DEMO-042-护栏反例")
    command(page, "预览判定")
    expect(page.locator("[data-output]")).to_contain_text("8.33%")
    command(page, "不利结果 2")
    expect(page.locator("[data-request-rows] input").first).to_have_value("R-09")
    expect(page.locator("[data-output]")).to_contain_text("超出 1 笔")
    capture(page, "delivery-metrics", page.locator(".dl-assess"))
