"""Voice assessments from the contract project tab through JSON report export."""

import json
import re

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
    timeline = page.get_by_role("region", name="音频时间轴")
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
    button(first, "保存标注").click()
    expect(first.get_by_text("修订 v1")).to_be_visible()
    # The stale page now submits against revision 0 and must get a conflict.
    review.get_by_role("combobox", name=re.compile("^自然度")).select_option("5")
    button(review, "保存标注").click()
    conflict = review.get_by_role("group", name="修订冲突")
    expect(conflict).to_contain_text("服务器上已有 v1")
    expect(conflict).to_contain_text("自然度")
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
    expect(row.get_by_role("cell").last).to_have_text("—")
    fits_screen(page)
