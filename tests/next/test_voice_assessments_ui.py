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
    review = page.get_by_role("form", name="样本标注")
    review.get_by_role("combobox", name=re.compile("^自然度")).select_option("4")
    review.get_by_role("combobox", name=re.compile("^拟人度")).select_option("5")
    button(review, "添加标签").click()
    review.get_by_label("问题类型").select_option("omission")
    review.get_by_label("开始（毫秒）").fill("100")
    button(review, "保存标注").click()
    expect(review.get_by_role("alert")).to_contain_text("结束")
    review.get_by_label("结束（毫秒）").fill("250")
    button(review, "保存标注").click()
    expect(page.get_by_text("已保存标注并更新统计。")).to_be_visible()
    expect(review.get_by_text("修订 v1")).to_be_visible()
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

    button(page, "智能陪练").click()
    expect(page.get_by_role("heading", name="智能陪练评测")).to_be_visible()
    expect(page.get_by_text("当前场景还没有样本。")).to_be_visible()
    fits_screen(page)
