"""Voice assessments from the contract project tab through JSON report export."""

import json
import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.test_voice_assessments import waveform


def test_tts_import_playback_review_and_missing_evidence_report(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_demo(page, fdg_url)
    page.get_by_role("link", name="TTS 与 Agent 评测", exact=True).click()
    expect(page).to_have_url(re.compile(r"#voice/[^/]+/1/assessments$"))

    def import_sample(title, *, attach_audio=False):
        button(page, "导入样本").click()
        form = page.get_by_role("form", name="导入评测样本")
        form.get_by_label("样本名称").fill(title)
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
    cer = report["metrics"]["tts.cer@1"]
    assert (cer["value"], cer["known"], cer["missing"]) == (100, 1, 1)
    assert report["metrics"]["tts.human_likeness@1"]["value"] == 5
    assert report["tags"]["omission"] == 1
    with page.expect_download() as summary_download:
        button(page, "导出外发摘要").click()
    summary = json.loads(summary_download.value.path().read_text(encoding="utf-8"))
    assert summary["metrics"] == report["metrics"]
    assert (
        not {"project_id", "contract_version", "groups", "reviewers"} & summary.keys()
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
    open_demo(page, fdg_url)
    page.get_by_role("link", name="TTS 与 Agent 评测", exact=True).click()
    button(page, "智能客服").click()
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
