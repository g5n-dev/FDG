"""Voice assessments from the contract project tab through JSON report export."""

import json
import re
from datetime import UTC, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen
from tests.test_voice_assessments import waveform
from tests.test_voice_contract import PROJECTS, body


def create_project(page, fdg_url):
    """A fresh non-demo voice project, so exact report totals stay reproducible.

    Demo projects ship synthetic assessment samples; tests that assert precise
    numerators and denominators must not share a cohort with that seed data.
    """
    session = page.request.get(fdg_url + "/api/session").json()
    created = page.request.post(
        fdg_url + PROJECTS,
        headers={
            "X-Tenant": session["user"]["tenant"],
            "X-CSRF-Token": session["csrf"],
        },
        data=body(
            name="评测流程验证", contract_no="ASSESS-UI-01", operation="assess-ui-setup"
        ),
    )
    assert created.ok, created.text()
    page.goto(fdg_url + "/#voice/" + created.json()["project_id"] + "/1/assessments")


def test_manual_plan_and_batch_align_controls_without_stretching_mobile(
    logged_page, fdg_url
):
    from tests.next.test_evaluation_runs_ui import create_plan, open_evaluations, submit

    page = logged_page(width=1440)
    base, _ = open_evaluations(page, fdg_url)
    plan, save = create_plan(page, "客服回归配置", "inhouse@1")
    plan.get_by_label("指标场景").select_option("service")
    plan.get_by_role("checkbox", name="端到端任务成功率", exact=True).check()
    submit(page, base + "/evaluations/plans", save)
    batch = page.get_by_role("form", name="创建评测批次")
    run = button(batch, "运行并保存")
    expect(run).to_be_visible()

    for width in (1440, 1920, 390, 320):
        page.set_viewport_size({"width": width, "height": 900})
        fits_screen(page)
        if width < 400:
            assert batch.bounding_box()["y"] > save.bounding_box()["y"]
            continue
        assert batch.bounding_box()["x"] > plan.bounding_box()["x"]
        for left, right in (
            (plan.get_by_role("heading"), batch.get_by_role("heading")),
            (plan.get_by_label("配置名称"), batch.get_by_label("评测配置")),
            (plan.get_by_label("指标场景"), batch.get_by_label("数据集名称")),
            (batch.get_by_label("模型名称"), batch.get_by_label("模型版本")),
            (save, run),
        ):
            assert abs(left.bounding_box()["y"] - right.bounding_box()["y"]) <= 1


def test_tts_import_playback_review_and_missing_evidence_report(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    create_project(page, fdg_url)
    expect(page).to_have_url(re.compile(r"#voice/[^/]+/1/assessments$"))
    page.get_by_role("link", name="TTS 与 Agent 评测", exact=True).click()
    expect(page).to_have_url(re.compile(r"#voice/[^/]+/1/assessments$"))

    def import_sample(title, *, attach_audio=False):
        button(page, "导入样本").click()
        form = page.get_by_role("form", name="导入评测样本")
        form.get_by_label("样本名称").fill(title)
        if not attach_audio:
            expect(form.get_by_label("模型或 Agent")).to_have_value("语音模型 A")
            expect(form.get_by_label("模型版本")).to_have_value("2026.04")
            expect(form.get_by_label("语言或地区")).to_have_value("zh-CN")
        form.get_by_label("模型或 Agent").fill("语音模型 A")
        form.get_by_label("模型版本").fill("2026.04")
        form.get_by_label("语言或地区").fill("zh-CN")
        form.get_by_label("合成参考文本").fill("预约确认")
        if attach_audio:
            form.get_by_label("附加 WAV 音频").set_input_files(
                {
                    "name": "assessment.wav",
                    "mimeType": "audio/wav",
                    "buffer": waveform(),
                }
            )
            form.get_by_label("我已获得该音频").check()
            form.get_by_role("checkbox", name="已确认没有转写内容").check()
        button(form, "保存样本").click()
        expect(page.get_by_role("button", name=f"打开标注：{title}")).to_be_visible()

    import_sample("有录音的预约样本", attach_audio=True)
    expect(page.locator("audio")).to_have_attribute("src", re.compile("^blob:"))
    workspace = page.get_by_role("region", name="标注工作区")
    timeline = page.get_by_role("region", name="音频时间轴")
    position = timeline.get_by_label("回放位置")
    expect(timeline).to_contain_text("复听选区")
    timeline.get_by_label("播放倍速").select_option("0.5")
    workspace.press("Space")
    expect(button(timeline, "暂停")).to_be_visible()
    timeline.press("Space")
    expect(button(timeline, "播放")).to_be_visible()
    timeline.get_by_label("播放倍速").select_option("1")
    # The two-second jump clamps to the one-second clip in both directions.
    timeline.press("ArrowRight")
    expect(position).to_have_value("1000")
    workspace.press("ArrowLeft")
    expect(position).to_have_value("0")
    timeline.dispatch_event("keydown", {"key": "ArrowRight", "isComposing": True})
    timeline.press("Shift+ArrowRight")
    expect(position).to_have_value("0")
    # The scrubber keeps its own native one-millisecond step.
    position.press("ArrowRight")
    expect(position).to_have_value("1")
    track = timeline.locator("[data-assessment-wave]")
    track.scroll_into_view_if_needed()
    rect = track.bounding_box()
    assert rect and rect["width"] > 100
    mid = rect["y"] + rect["height"] / 2
    page.mouse.move(rect["x"] + 0.2 * rect["width"], mid)
    page.mouse.down()
    page.mouse.move(rect["x"] + 0.4 * rect["width"], mid, steps=4)
    page.mouse.up()
    start = timeline.get_by_label("选区起点（毫秒）")
    end = timeline.get_by_label("选区终点（毫秒）")
    assert 190 <= int(start.input_value()) <= 210
    assert 390 <= int(end.input_value()) <= 410
    start.fill("100")
    end.fill("250")
    button(timeline, "播放选区").click()
    expect(timeline.get_by_text("00:00.250 / 00:01.000")).to_be_visible()
    loop = button(timeline, "片段循环")
    loop.click()
    expect(loop).to_have_attribute("aria-pressed", "true")
    timeline.press("r")
    expect(loop).to_have_attribute("aria-pressed", "false")
    expect(position).to_have_value("250")
    expect(page.locator("audio")).to_have_js_property("paused", True)
    button(timeline, "为选区添加标签").click()
    expect(timeline.get_by_label("当前标签")).to_have_value("0")
    expect(timeline.get_by_label("回放位置")).to_have_value("250")
    expect(button(timeline, "片段循环")).to_be_enabled()
    button(timeline, "终点 = 播放头").click()
    review = page.get_by_role("form", name="样本标注")
    review.get_by_role("combobox", name=re.compile("^自然度")).select_option("4")
    review.get_by_role("combobox", name=re.compile("^拟人度")).select_option("5")
    review.get_by_label("问题类型").select_option("omission")
    expect(review.get_by_label("开始（毫秒）")).to_have_value("100")
    expect(review.get_by_label("结束（毫秒）")).to_have_value("250")
    review.get_by_label("结束（毫秒）").fill("")
    button(review, "保存标注").click()
    expect(review.get_by_role("alert")).to_contain_text("结束")
    review.get_by_label("结束（毫秒）").fill("250")
    button(review, "保存标注").click()
    expect(page.get_by_text("已保存标注并更新统计。")).to_be_visible()
    expect(review.get_by_text("修订 v1")).to_be_visible()
    expect(
        timeline.get_by_role("button", name=re.compile("漏读.*00:00.100.*00:00.250"))
    ).to_be_visible()
    fits_screen(page)

    import_sample("转写未采集样本")
    expect(page.locator("audio")).to_have_count(0)
    with page.expect_download() as download:
        button(page, "导出报告").click()
    with download.value.path().open(encoding="utf-8") as exported:
        report = json.load(exported)
    assert report["total"] == 2 and report["annotated"] == 1
    assert len(report["samples"]) == 2 and report["generated_at"]
    cer = report["metrics"]["tts.cer@1"]
    assert (cer["value"], cer["known"], cer["missing"]) == (100, 1, 1)
    assert report["metrics"]["tts.human_likeness@1"]["value"] == 5
    assert report["tags"]["omission"] == 1
    with page.expect_download() as summary_download:
        button(page, "导出外发摘要").click()
    summary = json.loads(summary_download.value.path().read_text(encoding="utf-8"))
    assert summary["metrics"] == report["metrics"]
    assert (
        not {
            "project_id",
            "contract_version",
            "groups",
            "reviewers",
            "samples",
            "generated_at",
        }
        & summary.keys()
    )
    assert "语音模型 A" not in json.dumps(summary, ensure_ascii=False)

    button(page, "智能陪练").click()
    expect(page.get_by_role("heading", name="智能陪练评测")).to_be_visible()
    expect(page.get_by_text("当前场景还没有样本。")).to_be_visible()
    fits_screen(page)


def test_agent_interruption_evidence_selects_both_turns_and_saves_intent(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    open_assessments(page, fdg_url, scenario="service")
    button(page, "导入样本").click()
    form = page.get_by_role("form", name="导入评测样本")
    form.get_by_label("样本名称").fill("打断证据回放")
    form.get_by_label("模型或 Agent").fill("客服模型 A")
    form.get_by_label("模型版本").fill("2026.04")
    form.get_by_label("语言或地区").fill("zh-CN")
    form.get_by_label("音频时长（毫秒）").fill("2000")
    form.get_by_label(re.compile("^对话轮次")).fill(
        json.dumps(
            [
                {
                    "role": "agent",
                    "text": "我先确认您的原预约……",
                    "start_ms": 0,
                    "end_ms": 900,
                },
                {
                    "role": "user",
                    "text": "还没预约，我要新办。",
                    "start_ms": 600,
                    "end_ms": 1200,
                },
                {
                    "role": "agent",
                    "text": "我帮您新办。",
                    "start_ms": 1300,
                    "end_ms": 1800,
                },
                {
                    "role": "user",
                    "text": "请转人工。",
                    "start_ms": 1600,
                    "end_ms": 2000,
                },
            ],
            ensure_ascii=False,
        )
    )
    form.get_by_label(re.compile("^完整轮次时间轴")).select_option("true")
    button(form, "保存样本").click()

    conversation = page.get_by_role("region", name="对话证据")
    conversation.get_by_role("button", name=re.compile("选择第 1 轮")).click()
    button(conversation, "为第 1 轮添加标签").click()
    review = page.get_by_role("form", name="样本标注")
    expect(review.get_by_label("对话轮次", exact=True)).to_have_value("1")
    button(review, "移除标签").click()

    timeline = page.get_by_role("region", name="音频时间轴")
    first = timeline.get_by_role(
        "button", name=re.compile(r"^用户打断 Agent.*00:00\.600")
    )
    second = timeline.get_by_role(
        "button", name=re.compile(r"^用户打断 Agent.*00:01\.600")
    )
    first.click()
    expect(
        conversation.get_by_role("button", name=re.compile("选择第 2 轮"))
    ).to_have_attribute("aria-pressed", "true")
    expect(conversation.locator('[data-turn="1"]')).to_have_attribute(
        "data-related", "true"
    )
    expect(page.get_by_text("让话延迟 300 ms", exact=False)).to_be_visible()
    page.get_by_label("打断意图", exact=True).select_option("clarification")
    button(page, "为打断添加意图标注").click()
    page.get_by_label("打断意图", exact=True).select_option("correction")
    button(page, "更新打断意图").click()
    intent = page.get_by_label("打断意图", exact=True)
    second.click()
    expect(intent).to_have_value("")
    expect(button(page, "为打断添加意图标注")).to_be_disabled()
    intent.select_option("human_handoff")
    first.click()
    expect(intent).to_have_value("correction")
    expect(button(page, "更新打断意图")).to_be_disabled()
    expect(review.get_by_label("问题类型")).to_have_value(
        "interruption_intent_correction"
    )
    expect(review.get_by_label("对话轮次", exact=True)).to_have_value("2")
    expect(review.get_by_label("关联轮次")).to_have_value("1")
    expect(review.get_by_label("开始（毫秒）")).to_have_value("600")
    expect(review.get_by_label("结束（毫秒）")).to_have_value("900")
    button(review, "保存标注").click()
    expect(review.get_by_text("修订 v1")).to_be_visible()
    button(review, "查看证据").click()
    expect(conversation.locator('[data-turn="1"]')).to_have_attribute(
        "data-related", "true"
    )
    fits_screen(page)


def open_assessments(page, fdg_url, scenario="tts"):
    # With an existing demo, #voice opens the latest project directly; otherwise
    # the landing page offers a one-click "load" button. Sessions share one backend.
    tab = page.get_by_role("link", name="TTS 与 Agent 评测", exact=True)
    page.goto(fdg_url + "/#voice")
    load = page.get_by_role("button", name="载入智能客服演示", exact=True)
    expect(tab.or_(load).first).to_be_visible()
    if load.count():
        load.click()
    expect(tab).to_be_visible()
    tab.click()
    # The tab link carries no scenario segment; the page falls back to the first.
    expect(page).to_have_url(re.compile(r"#voice/[^/]+/1/assessments$"))
    if scenario != "tts":
        button(page, "智能客服" if scenario == "service" else "智能陪练").click()
        expect(page).to_have_url(
            re.compile(r"#voice/[^/]+/1/assessments/" + scenario + "$")
        )
    return re.search(r"#voice/([^/]+)/1/assessments", page.url).group(1)


def test_narrow_assessment_keeps_project_actions_and_import_in_view(
    logged_page, fdg_url
):
    page = logged_page(width=320, height=844)
    open_assessments(page, fdg_url)
    primary = button(page, "导入样本")
    expect(primary).to_be_visible()
    page.evaluate("window.scrollTo(0, 0)")
    expect(primary).to_be_in_viewport(ratio=1)
    actions = [
        page.get_by_role("link", name="新建语音项目", exact=True),
        button(page, "导出指标"),
        page.get_by_role("link", name="导入通话", exact=True),
    ]
    boxes = [action.bounding_box() for action in actions]
    assert all(box and box["height"] >= 44 for box in boxes)
    assert len({round(box["y"]) for box in boxes}) == 1
    fits_screen(page)


def test_demo_samples_are_seeded_and_scenario_is_deep_linkable(logged_page, fdg_url):
    page = logged_page(width=1440, height=900)
    open_assessments(page, fdg_url)
    # The customer-service demo ships synthetic assessment samples.
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 到站通知播报")
    ).to_be_visible()
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 改期确认播报")
    ).to_be_visible()
    button(page, "智能客服").click()
    expect(page.get_by_role("heading", name="智能客服评测")).to_be_visible()
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 回访改期自助办理")
    ).to_be_visible()
    # A shared link restores the scenario and the exact sample after reload.
    page.reload()
    expect(page.get_by_role("heading", name="智能客服评测")).to_be_visible()
    page.get_by_role("button", name="打开标注：模拟 · 回访改期自助办理").click()
    expect(page).to_have_url(re.compile(r"/assessments/service/demo-cs-service-01$"))
    page.reload()
    expect(page.get_by_role("form", name="样本标注")).to_be_visible()
    expect(page.get_by_role("heading", name="模拟 · 回访改期自助办理")).to_be_visible()
    fits_screen(page)


def test_list_filters_and_my_annotation_badge(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_assessments(page, fdg_url)
    search = page.get_by_role("searchbox", name="搜索样本")
    search.fill("改期确认")
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 改期确认播报")
    ).to_be_visible()
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 到站通知播报")
    ).to_have_count(0)
    search.fill("does-not-exist")
    expect(page.get_by_text("没有匹配的样本，请调整过滤条件。")).to_be_visible()
    search.fill("")
    page.get_by_role("combobox", name="按模型过滤").select_option("demo-tts")
    page.get_by_role("checkbox", name="只看我已标注").check()
    expect(page.get_by_text("没有匹配的样本，请调整过滤条件。")).to_be_visible()
    page.get_by_role("checkbox", name="只看我已标注").uncheck()
    # Annotate one sample, then the badge and the "mine" filter reflect it.
    page.get_by_role("button", name="打开标注：模拟 · 到站通知播报").click()
    review = page.get_by_role("form", name="样本标注")
    review.get_by_role("combobox", name=re.compile("^自然度")).select_option("4")
    button(review, "保存标注").click()
    expect(page.get_by_text("已保存标注并更新统计。")).to_be_visible()
    expect(review.get_by_text("修订 v1")).to_be_visible()
    # Saving keeps the work area mounted: the rating is still selected, no reload.
    expect(review.get_by_role("combobox", name=re.compile("^自然度"))).to_have_value(
        "4"
    )
    page.get_by_role("checkbox", name="只看我已标注").check()
    expect(page.get_by_text("我已标注 v1")).to_be_visible()
    expect(
        page.get_by_role("button", name="打开标注：模拟 · 改期确认播报")
    ).to_have_count(0)
    fits_screen(page)


def test_continuous_review_scores_skips_preserves_drafts_and_advances_once(
    logged_page, fdg_url
):
    page = logged_page(width=390, height=844)
    open_assessments(page, fdg_url)
    samples = page.get_by_role("button", name=re.compile("^打开标注："))
    expect(samples).to_have_count(2)
    first, second = [
        item.get_attribute("aria-label").removeprefix("打开标注：")
        for item in samples.all()
    ]
    writes = []

    def record(request):
        if request.method == "POST" and request.url.endswith("/annotations"):
            writes.append((request.url, request.post_data_json))

    page.on("request", record)
    button(page, "开始连续标注").click()
    expect(page.get_by_role("checkbox", name="只看我待标")).to_be_checked()
    workspace = page.get_by_role("region", name="标注工作区")
    review = workspace.get_by_role("form", name="样本标注")
    expect(workspace.get_by_role("heading", name=first, exact=True)).to_be_visible()
    expect(workspace).to_be_focused()
    progress = workspace.get_by_role("progressbar", name="本轮标注进度")
    expect(progress).to_have_attribute("aria-valuemax", "2")
    expect(progress).to_have_attribute("aria-valuenow", "0")
    workspace.press("Control+Enter")
    expect(review.get_by_role("alert")).to_contain_text("请填写至少一个")
    expect(workspace.get_by_role("heading", name=first, exact=True)).to_be_visible()
    assert not writes
    expect(progress).to_have_attribute("aria-valuenow", "0")

    def rating(label):
        return review.get_by_role("combobox", name=re.compile("^" + label))

    workspace.dispatch_event("keydown", {"key": "2", "isComposing": True})
    expect(rating("自然度")).to_have_value("0")
    workspace.press("4")
    workspace.press("5")
    expect(rating("自然度")).to_have_value("4")
    expect(rating("拟人度")).to_have_value("5")
    workspace.press("0")
    workspace.press("1")
    expect(rating("可懂度")).to_have_value("0")
    expect(rating("发音准确性")).to_have_value("1")
    workspace.press("ArrowUp")
    workspace.press("2")
    expect(rating("发音准确性")).to_have_value("2")
    review.get_by_role("button", name=re.compile("^自然度.*3 分$")).click()
    expect(rating("自然度")).to_have_value("3")
    note = review.get_by_label("本次标注说明")
    note.press_sequentially("12345")
    expect(note).to_have_value("12345")
    expect(rating("拟人度")).to_have_value("5")
    fits_screen(page)

    # Declining a manual sample switch must leave the local edits in place.
    prompts = []

    def cancel(dialog):
        prompts.append(dialog.type)
        dialog.dismiss()

    page.once("dialog", cancel)
    button(page, "打开标注：" + second).click()
    assert prompts == ["confirm"]
    expect(workspace.get_by_role("heading", name=first, exact=True)).to_be_visible()
    expect(note).to_have_value("12345")
    expect(rating("自然度")).to_have_value("3")
    assert not writes

    workspace.press("Control+Enter")
    expect(workspace.get_by_role("heading", name=second, exact=True)).to_be_visible()
    expect(workspace).to_be_focused()
    expect(note).to_have_value("")
    expect(rating("自然度")).to_have_value("0")
    expect(progress).to_have_attribute("aria-valuenow", "1")
    assert len(writes) == 1
    assert writes[0][1]["note"] == "12345"
    assert writes[0][1]["ratings"] == {
        "naturalness": 3,
        "human_likeness": 5,
        "pronunciation": 2,
    }
    rating("自然度").select_option("4")
    button(page, "保存并下一条").click()
    expect(
        page.get_by_text("当前筛选下已无待标样本", exact=False).first
    ).to_be_visible()
    expect(progress).to_have_attribute("aria-valuenow", "2")
    expect(workspace.get_by_text("本轮达成")).to_be_visible()
    assert len(writes) == 2 and writes[0][0] != writes[1][0]
    assert writes[1][1]["ratings"] == {"naturalness": 4}
    assert [data["previous"] for _, data in writes] == [0, 0]
    fits_screen(page)


def test_batch_import_reports_each_invalid_item_and_keeps_nothing(logged_page, fdg_url):
    page = logged_page(width=1440, height=900)
    open_assessments(page, fdg_url, scenario="coaching")
    button(page, "导入样本").click()
    form = page.get_by_role("form", name="导入评测样本")
    button(form, "批量导入").click()
    textarea = form.get_by_label("批量样本（JSON 数组）")
    textarea.fill(
        json.dumps(
            [
                {
                    "id": "ui-batch-01",
                    "title": "批量陪练一",
                    "model": "coach-a",
                    "version": "v1",
                    "locale": "zh-CN",
                    "evidence": {
                        "expected_objectives": ["a"],
                        "covered_objectives": ["a"],
                    },
                },
                {
                    "id": "ui-batch-02",
                    "title": "批量陪练二",
                    "model": "coach-a",
                    "version": "v1",
                    "locale": "zh-CN",
                    "evidence": {"rubric_score": 90},
                },
            ],
            ensure_ascii=False,
        )
    )
    button(form, "导入批次").click()
    alert = form.get_by_role("alert")
    expect(alert).to_contain_text("第 2 条（ui-batch-02）")
    expect(alert).to_contain_text("量表得分须与学员、场景和轮次序号成对导入")
    # Nothing landed: the demo's single coaching sample is still the only one.
    expect(page.get_by_role("button", name="打开标注：批量陪练一")).to_have_count(0)
    textarea.fill(
        json.dumps(
            [
                {
                    "id": "ui-batch-01",
                    "title": "批量陪练一",
                    "model": "coach-a",
                    "version": "v1",
                    "locale": "zh-CN",
                    "evidence": {
                        "expected_objectives": ["a"],
                        "covered_objectives": ["a"],
                    },
                },
                {
                    "id": "ui-batch-02",
                    "title": "批量陪练二",
                    "model": "coach-a",
                    "version": "v1",
                    "locale": "zh-CN",
                    "evidence": {},
                },
            ],
            ensure_ascii=False,
        )
    )
    button(form, "导入批次").click()
    expect(page.get_by_text(re.compile("共 2 条，新增 2 条"))).to_be_visible()
    button(form, "完成").click()
    expect(page.get_by_role("button", name="打开标注：批量陪练一")).to_be_visible()
    expect(page.get_by_role("button", name="打开标注：批量陪练二")).to_be_visible()


def test_revision_conflict_shows_latest_and_rebases_without_losing_draft(
    logged_page, fdg_url
):
    page = logged_page(width=1440, height=900)
    open_assessments(page, fdg_url)
    title = "模拟 · 到站通知播报"
    # This page loads the sample while its annotation is still revision 0.
    page.get_by_role("button", name="打开标注：" + title).click()
    review = page.get_by_role("form", name="样本标注")
    expect(review.get_by_text("待标注")).to_be_visible()
    # Meanwhile a second session of the same reviewer saves v1.
    other = logged_page(width=1440, height=900)
    open_assessments(other, fdg_url)
    other.get_by_role("button", name="打开标注：" + title).click()
    first = other.get_by_role("form", name="样本标注")
    first.get_by_role("combobox", name=re.compile("^自然度")).select_option("2")
    first.get_by_role("combobox", name=re.compile("^可懂度")).select_option("3")
    button(first, "添加标签").click()
    first.get_by_label("问题类型").select_option("omission")
    first.get_by_label("证据说明").fill("私密证据说明")
    first.get_by_label("本次标注说明").fill("私密标注说明")
    button(first, "保存标注").click()
    expect(first.get_by_text("修订 v1")).to_be_visible()
    # A stale save-and-next must show the conflict without advancing.
    review.get_by_role("combobox", name=re.compile("^自然度")).select_option("5")
    review.get_by_role("combobox", name=re.compile("^拟人度")).select_option("4")
    button(review, "添加标签").click()
    review.get_by_label("问题类型").select_option("mispronunciation")
    review.get_by_label("证据说明").fill("私密草稿证据")
    review.get_by_label("本次标注说明").fill("私密草稿说明")
    button(page, "保存并下一条").click()
    conflict = review.get_by_role("group", name="修订冲突")
    expect(conflict).to_contain_text("服务器上已有 v1")
    expect(conflict).to_contain_text("自然度")
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    lines = conflict.get_by_role("list", name="修订差异").get_by_role("listitem")
    changed = lines.filter(has_text="自然度")
    expect(changed).to_contain_text("修改")
    expect(changed.locator("dt")).to_have_text(["最新版 v1", "我的草稿"])
    expect(changed.locator("dd")).to_have_text(["2 分", "5 分"])
    expect(lines.filter(has_text="拟人度")).to_contain_text("新增")
    expect(lines.filter(has_text="可懂度")).to_contain_text("移除")
    expect(lines.filter(has_text="标签 1").locator("dd")).to_have_text(["漏读", "错读"])
    expect(conflict).to_contain_text("标注说明有差异")
    expect(conflict).to_contain_text("证据说明有差异")
    expect(conflict).not_to_contain_text("私密")
    expect(button(review, "保存标注")).to_be_disabled()
    page.set_viewport_size({"width": 390, "height": 844})
    before, after = changed.locator("dd").all()
    assert before.bounding_box()["y"] < after.bounding_box()["y"]
    fits_screen(page)
    # The draft survives the conflict and is kept when re-basing.
    expect(review.get_by_role("combobox", name=re.compile("^自然度"))).to_have_value(
        "5"
    )
    button(review, "以最新版为基线保留我的草稿").click()
    expect(review.get_by_role("group", name="修订冲突")).to_have_count(0)
    expect(review.get_by_role("combobox", name=re.compile("^自然度"))).to_have_value(
        "5"
    )
    button(review, "保存标注").click()
    expect(review.get_by_text("修订 v2")).to_be_visible()
    # v1 was not overwritten: the other session sees the newer revision.
    other.reload()
    other.get_by_role("button", name="打开标注：" + title).click()
    expect(
        other.get_by_role("form", name="样本标注").get_by_text("修订 v2")
    ).to_be_visible()


def test_report_compare_shows_overlap_and_delta(logged_page, fdg_url):
    page = logged_page(width=1440, height=900)
    open_assessments(page, fdg_url)
    # The two demo TTS samples belong to different model versions.
    page.get_by_role("combobox", name="对比基线").select_option(
        label="demo-tts · 2026.01 · zh-CN"
    )
    page.get_by_role("combobox", name="对比候选").select_option(
        label="demo-tts · 2026.02 · zh-CN"
    )
    expect(page.get_by_role("columnheader", name="Δ（候选 − 基线）")).to_be_visible()
    expect(
        page.get_by_role("columnheader", name="基线 demo-tts · 2026.01")
    ).to_be_visible()
    expect(
        page.get_by_role("columnheader", name="候选 demo-tts · 2026.02")
    ).to_be_visible()
    expect(page.get_by_text(re.compile("共同输入 0 个"))).to_be_visible()
    # The two different inputs must never yield a latency delta.
    row = page.get_by_role("row").filter(has_text="首段音频延迟")
    expect(row.get_by_role("cell").last).to_have_text("— 无可判配对")
    expect(row.locator("[data-trend]")).to_have_count(0)
    fits_screen(page)


def test_filtered_round_counts_only_first_confirmed_save(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_assessments(page, fdg_url)
    page.get_by_role("searchbox", name="搜索样本").fill("改期确认")
    expect(page.get_by_role("button", name=re.compile("^打开标注："))).to_have_count(1)
    page.get_by_label("每轮标注目标").select_option("10")
    button(page, "开始连续标注").click()
    workspace = page.get_by_role("region", name="标注工作区")
    title = workspace.get_by_role("heading", name="模拟 · 改期确认播报")
    progress = workspace.get_by_role("progressbar", name="本轮标注进度")
    review = workspace.get_by_role("form", name="样本标注")
    score = review.get_by_role("combobox", name=re.compile("^自然度"))
    expect(title).to_be_visible()
    expect(progress).to_have_attribute("aria-valuemax", "1")
    expect(progress).to_have_attribute("aria-valuenow", "0")

    page.route(
        "**/samples/demo-tts-02/annotations",
        lambda route: route.fulfill(status=500, json={"detail": "本次标注未保存"}),
        times=1,
    )
    score.select_option("4")
    button(review, "保存并下一条").click()
    expect(review.get_by_role("alert")).to_contain_text("本次标注未保存")
    expect(title).to_be_visible()
    expect(score).to_have_value("4")
    expect(progress).to_have_attribute("aria-valuenow", "0")

    button(review, "保存标注").click()
    expect(review.get_by_text("修订 v1")).to_be_visible()
    expect(progress).to_have_attribute("aria-valuenow", "1")
    score.select_option("5")
    button(review, "保存标注").click()
    expect(review.get_by_text("修订 v2")).to_be_visible()
    expect(progress).to_have_attribute("aria-valuenow", "1")
    button(review, "下一条待标").click()
    expect(review).to_contain_text("当前筛选下已无待标样本")
    button(page, "结束本轮").click()
    expect(progress).to_have_count(0)
    expect(title).to_be_visible()
    expect(score).to_have_value("5")
    expect(review.get_by_text("修订 v2")).to_be_visible()


def test_continuous_review_spans_pages_and_shortens_last_round(logged_page, fdg_url):
    from tests.test_voice_assessments import sample

    page = logged_page(width=1440, height=960)
    project = open_assessments(page, fdg_url)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": session["user"]["tenant"], "X-CSRF-Token": session["csrf"]}
    url = f"{fdg_url}{PROJECTS}/{project}/contracts/1/assessments/samples"
    # One more than the list's page size, alongside two out-of-scope demo items.
    for i in range(13):
        payload = sample(id=f"round-{i}", title=f"跨页测试第{i}条")
        assert page.request.post(url, headers=headers, data=payload).ok
    page.get_by_role("searchbox", name="搜索样本").fill("跨页测试")
    expect(page.get_by_text("第 1 页，共 2 页")).to_be_visible()
    button(page, "开始连续标注").click()
    workspace = page.get_by_role("region", name="标注工作区")
    form = workspace.get_by_role("form", name="样本标注")
    progress = workspace.get_by_role("progressbar", name="本轮标注进度")
    seen = set()
    for i in range(13):
        expect(form).to_be_visible()
        expect(workspace).to_be_focused()
        title = workspace.get_by_role(
            "heading", name=re.compile("^跨页测试")
        ).inner_text()
        assert title not in seen
        seen.add(title)
        workspace.press("0")
        workspace.press("0")
        workspace.press("3")
        workspace.press("Control+Enter")
        if i < 12:
            expect(
                workspace.get_by_role("heading", name=title, exact=True)
            ).to_have_count(0)
        expect(progress).to_have_attribute("aria-valuenow", str(i % 5 + 1))
        expect(progress).to_have_attribute("aria-valuemax", "5" if i < 10 else "3")
    expect(form).to_contain_text("当前筛选下已无待标样本")
    for scope, total in (("pending", 2), ("mine", 13)):
        res = page.request.get(f"{url}?scenario=tts&{scope}=true", headers=headers)
        assert res.ok and res.json()["total"] == total


def test_sample_date_filter_applies_utc_range_to_pending_queue(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_assessments(page, fdg_url)
    samples = page.get_by_role("button", name=re.compile("^打开标注："))
    expect(samples).to_have_count(2)
    # Freeze only after seeding, so even a UTC midnight rollover includes both rows.
    now = datetime.now(UTC).replace(microsecond=0)
    page.clock.set_fixed_time(now)
    reads = []

    def record(request):
        url = urlsplit(request.url)
        if url.path.endswith("/assessments/samples"):
            reads.append(parse_qs(url.query))

    page.on("request", record)
    dates = button(page, "入库日期")
    apply = button(page, "应用日期")
    start = page.get_by_label("入库开始日")
    end = page.get_by_label("入库结束日")
    dates.click()
    button(page, "今天").click()
    start.press("Escape")
    expect(dates).to_be_focused()
    dates.click()
    expect(start).to_have_value("")
    start.fill("2000-01-02")
    end.fill("2000-01-01")
    expect(apply).to_be_disabled()
    expect(
        page.get_by_role("form", name="按入库日期筛选").get_by_role("alert")
    ).to_contain_text("早于")
    assert not reads
    start.fill("")
    apply.click()
    expect(page.get_by_text("没有匹配的样本", exact=False)).to_be_visible()
    expect(samples).to_have_count(0)
    assert "created_from" not in reads[-1] and reads[-1]["created_to"] == ["2000-01-01"]
    button(page, "清除日期筛选").click()
    expect(samples).to_have_count(2)
    assert not {"created_from", "created_to"}.intersection(reads[-1])

    dates.click()
    reads.clear()
    button(page, "近 7 天").click()
    first = (now.date() - timedelta(days=6)).isoformat()
    last = now.date().isoformat()
    expect(start).to_have_value(first)
    expect(end).to_have_value(last)
    fits_screen(page)
    assert not reads
    with page.expect_response("**/assessments/samples?*") as result:
        apply.click()
    assert result.value.ok and result.value.json()["total"] == 2
    assert reads[-1]["created_from"] == [first] and reads[-1]["created_to"] == [last]
    page.set_viewport_size({"width": 320, "height": 844})
    applied = button(page, f"入库日期 · {first} 至 {last}")
    assert applied.locator("span").evaluate("el => el.scrollWidth <= el.clientWidth")
    button(page, "开始连续标注").click()
    expect(page.get_by_role("form", name="样本标注")).to_be_visible()
    assert reads[-1]["pending"] == ["true"]
    assert reads[-1]["created_from"] == [first] and reads[-1]["created_to"] == [last]
    fits_screen(page)


def test_paired_delta_marks_opposite_directions_without_changing_scores(
    logged_page, fdg_url
):
    from tests.test_voice_assessments import annotate, sample

    page = logged_page(width=1440, height=900)
    project = open_assessments(page, fdg_url)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": session["user"]["tenant"], "X-CSRF-Token": session["csrf"]}
    url = f"{fdg_url}{PROJECTS}/{project}/contracts/1/assessments/samples"
    # The two SNR averages are mathematically equal despite floating-point noise.
    for model, delay, rating, snr in (
        ("first", 480, 3, (0.1, 0.2)),
        ("second", 320, 5, (0.3, 0)),
    ):
        item = sample(
            id=model,
            model=model,
            evidence={"input_key": "shared", "first_audio_ms": delay, "snr_db": snr[0]},
        )
        assert page.request.post(url, headers=headers, data=item).ok
        second = sample(
            id=model + "-snr",
            model=model,
            evidence={"input_key": "more", "snr_db": snr[1]},
        )
        assert page.request.post(url, headers=headers, data=second).ok
        assert page.request.post(
            f"{url}/{model}/annotations",
            headers=headers,
            data=annotate(ratings={"human_likeness": rating, "naturalness": 4}),
        ).ok
    page.reload()
    page.get_by_role("combobox", name="对比基线").select_option(
        label="first · 2026.04 · zh-CN"
    )
    page.get_by_role("combobox", name="对比候选").select_option(
        label="second · 2026.04 · zh-CN"
    )
    table = page.get_by_role("table", name="场景配对对比")

    def delta(metric):
        return table.get_by_role("row").filter(has_text=metric).locator("[data-trend]")

    delay = delta("tts.first_audio@1")
    rating = delta("tts.human_likeness@1")
    expect(delay).to_have_attribute("data-trend", "better")
    expect(delay).to_contain_text("-160 ms")
    expect(rating).to_have_attribute("data-trend", "better")
    expect(rating).to_contain_text("+2分")
    expect(delta("tts.naturalness@1")).to_have_attribute("data-trend", "flat")
    expect(delta("tts.snr@1")).to_have_attribute("data-trend", "flat")
    filters = page.get_by_role("group", name="筛选指标差异")
    # Both latency readings still exceed the 300 ms SLA, so that rate is flat too.
    expect(delta("tts.first_audio_slo@1")).to_have_attribute("data-trend", "flat")
    filters.get_by_role("button", name="持平 3").click()
    expect(rating).to_have_count(0)
    expect(table.locator("[data-trend]")).to_have_count(3)
    filters.get_by_role("button", name="有变化 2").click()
    expect(table.locator("[data-trend]")).to_have_count(2)
    page.set_viewport_size({"width": 320, "height": 844})
    fits_screen(page)
    expect(rating).to_be_visible()
    page.get_by_role("combobox", name="对比候选").select_option(
        label="first · 2026.04 · zh-CN"
    )
    expect(table).to_have_count(0)
