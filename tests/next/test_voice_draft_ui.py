"""Only recognition is stubbed. Import, authorization checks and playback use the real service."""

import re
from base64 import b64decode
from pathlib import Path

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_import

RECORDING = Path(__file__).parents[2] / "fdg/assets/voice-demo.wav"
DRAFT = {
    "model": "test-local",
    "segments": [
        {"start_ms": 200, "end_ms": 3111, "text": "请帮我查一下故障报修进度。"},
        {"start_ms": 5511, "end_ms": 9064, "text": "我帮您跟进处理。"},
    ],
}


def test_wav_only_to_confirmed_roles_and_real_playback(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_import(page, fdg_url)
    page.get_by_label("原始通话编号").fill("DRAFT-WAV-01")
    page.get_by_label("通话标题").fill("工单处理进度核查")
    page.get_by_label("接通时间").fill("2026-12-19T09:30")
    page.get_by_label("选择 WAV 录音").set_input_files(RECORDING)
    generate = button(page, "生成 ASR 草稿")
    expect(generate).to_be_disabled()
    page.get_by_label("我已取得录音上传").check()
    page.route("**/transcribe-draft", lambda route: route.fulfill(json=DRAFT))
    with page.expect_request("**/transcribe-draft") as pending:
        generate.click()
    request = pending.value
    assert request.method == "POST"
    assert re.search(
        "/api/voice/projects/[^/]+/contracts/1/transcribe-draft$", request.url
    )
    body = request.post_data_json
    assert body["audio_authorized"] is True
    assert body["duration_ms"] == 9364
    assert b64decode(body["audio_wav"], validate=True) == RECORDING.read_bytes()
    expect(page.get_by_text(DRAFT["segments"][0]["text"], exact=True)).to_be_visible()
    expect(page.get_by_label("第 1 句说话人")).to_have_count(0)
    submit = button(page, "导入通话")
    expect(submit).to_be_disabled()
    fits_screen(page)
    button(page, "采用草稿并核对说话人").click()
    first = page.get_by_label("第 1 句说话人")
    second = page.get_by_label("第 2 句说话人")
    expect(first).to_have_value("")
    expect(second).to_have_value("")
    expect(page.get_by_label("第 1 句转写文本")).to_have_value(
        DRAFT["segments"][0]["text"]
    )
    first.select_option("customer")
    expect(submit).to_be_disabled()
    second.select_option("agent")
    page.get_by_label("第 2 句转写文本").fill("我帮您继续跟进。")
    fits_screen(page)
    submit.click()
    expect(button(page, "音轨标注")).to_be_visible()
    expect(page.locator("audio")).to_have_attribute("src", re.compile("^blob:"))
    expect(page.locator('[data-segment="0"]')).to_have_attribute(
        "data-person", "customer"
    )
    expect(page.locator('[data-segment="1"]')).to_have_attribute("data-person", "agent")
    expect(page.locator('[data-segment="1"]')).to_contain_text("我帮您继续跟进。")
    button(page, "播放").click()
    expect(page.locator('[data-segment="0"]')).to_have_attribute("aria-current", "true")
    assert page.locator("audio").evaluate("audio => audio.currentTime") > 0
    button(page, "暂停").click()


def test_recognition_failure_discard_and_replacement_preserve_manual_text(
    logged_page, fdg_url
):
    page = logged_page()
    open_import(page, fdg_url)
    button(page, "填入示例").click()
    first = page.get_by_label("第 1 句转写文本")
    first.fill("人工核对后的原文")
    attach = page.get_by_label("选择 WAV 录音")
    attach.set_input_files(RECORDING)
    consent = page.get_by_label("我已取得录音上传")
    consent.check()
    generate = button(page, "生成 ASR 草稿")
    pattern = "**/transcribe-draft"
    page.route(pattern, lambda route: route.abort())
    generate.click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text("无法连接服务")
    expect(first).to_have_value("人工核对后的原文")
    page.unroute(pattern)
    page.route(pattern, lambda route: route.fulfill(json=DRAFT))
    generate.click()
    expect(button(page, "丢弃草稿")).to_be_visible()
    expect(first).to_have_value("人工核对后的原文")
    button(page, "丢弃草稿").click()
    expect(first).to_have_value("人工核对后的原文")
    generate.click()
    accept = button(page, "采用草稿并核对说话人")
    expect(accept).to_be_visible()
    consent.uncheck()
    expect(accept).to_have_count(0)
    expect(generate).to_be_disabled()
    consent.check()
    generate.click()
    expect(accept).to_be_visible()
    button(page, "移除录音").click()
    attach.set_input_files(RECORDING)
    expect(consent).not_to_be_checked()
    expect(accept).to_have_count(0)
    expect(first).to_have_value("人工核对后的原文")
