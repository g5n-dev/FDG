"""Optional real, offline model acceptance on synthetic speech in a temporary database."""

import json
from pathlib import Path
from time import perf_counter

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_import

pytest_plugins = ["tests.next.conftest"]

ROOT = Path(__file__).resolve().parents[1]
RECORDING = ROOT / "fdg/assets/voice-demo.wav"
OUT = ROOT / "artifacts/voice"


def test_real_offline_speech(logged_page, fdg_url):
    OUT.mkdir(parents=True, exist_ok=True)
    page = logged_page()
    open_import(page, fdg_url)
    page.get_by_label("原始通话编号").fill("LOCAL-ASR-SMOKE")
    page.get_by_label("通话标题").fill("合成录音 · 故障报修")
    page.get_by_label("接通时间").fill("2026-12-19T09:30")
    page.get_by_label("选择 WAV 录音").set_input_files(RECORDING)
    page.get_by_label("我已取得录音上传").check()

    def run(action, endpoint):
        start = perf_counter()
        with page.expect_response("**/" + endpoint, timeout=195000) as result:
            button(page, action).click()
        response = result.value
        assert response.ok, response.text()
        return response.json(), round(perf_counter() - start, 3)

    draft, seconds = run("生成 ASR 草稿", "transcribe-draft")
    segments = draft["segments"]
    assert len(segments) == 2 and segments[0]["end_ms"] < segments[1]["start_ms"]
    assert all(s["text"].strip() and "speaker" not in s for s in segments)
    adopt = button(page, "采用草稿并核对说话人")
    expect(adopt).to_be_visible()
    fits_screen(page)
    page.screenshot(path=OUT / "asr-draft.png", full_page=True, animations="disabled")
    adopt.click()
    submit = button(page, "导入通话")
    expect(submit).to_be_disabled()
    for i, role in enumerate(["customer", "agent"], 1):
        speaker = page.get_by_label(f"第 {i} 句说话人")
        expect(speaker).to_have_value("")
        speaker.select_option(role)
    submit.click()
    button(page, "音轨标注").click()
    editor = page.get_by_role("textbox", name="人工修订", exact=True)
    expect(editor).to_have_value(segments[0]["text"])
    suggestion, elapsed = run("识别选段", "transcribe")
    assert suggestion["text"].strip()
    expect(button(page, "采用识别结果")).to_be_visible()
    expect(editor).to_have_value(segments[0]["text"])
    page.screenshot(
        path=OUT / "asr-selection.png", full_page=True, animations="disabled"
    )
    page.set_viewport_size({"width": 390, "height": 844})
    fits_screen(page)
    results = {
        "source": str(RECORDING.relative_to(ROOT)),
        "browser": "Chromium",
        "draft_seconds": seconds,
        "draft": draft,
        "selection_seconds": elapsed,
        "selection": suggestion,
        "checked": [
            "two_intervals",
            "roles_required",
            "explicit_adoption",
            "mobile_layout",
        ],
    }
    (OUT / "asr.json").write_text(
        json.dumps(results, ensure_ascii=False, indent=2) + "\n", encoding="utf8"
    )
