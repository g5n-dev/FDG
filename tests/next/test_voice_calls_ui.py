"""Exercise the whole import and authorized playback path on the exported Next app."""

import io
import json
import re
import wave
from time import monotonic

from playwright.sync_api import expect


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def open_demo(page, fdg_url):
    page.goto(fdg_url + "/#voice")
    button(page, "载入智能客服演示").click()
    expect(page.get_by_role("link", name="导入通话", exact=True)).to_be_visible()


def open_import(page, fdg_url):
    open_demo(page, fdg_url)
    page.get_by_role("link", name="导入通话", exact=True).click()
    expect(button(page, "填入示例")).to_be_enabled()


def fits_screen(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_transcript_import_preview_outcome_and_sample_links(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_import(page, fdg_url)
    button(page, "填入示例").click()
    button(page, "粘贴转写").click()
    page.get_by_label("每行填写起始秒").fill(
        "0.2 2.5 客户 预约改期成功了吗？\n3.2 4.8 坐席 等待处理。"
    )
    button(page, "解析并替换").click()
    page.get_by_label("第 2 句转写文本").fill("系统暂时没有返回处理结果。")
    button(page, "预览").click()
    expect(page.get_by_text("系统暂时没有返回处理结果。", exact=True)).to_be_visible()
    page.get_by_label("解决状态").select_option("true")
    button(page, "导入通话").click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "请提供可核验的业务回执"
    )
    page.get_by_label("解决状态").select_option("")
    fits_screen(page)
    button(page, "导入通话").click()
    expect(page.get_by_text("仅有转写，未附录音。", exact=False)).to_be_visible()
    expect(page.get_by_text("未知", exact=True)).to_be_visible()
    expect(page.locator("audio")).to_have_count(0)
    expect(page.locator("[data-segment]")).to_have_count(2)
    expect(page.get_by_text("0.7 秒", exact=True)).to_be_visible()
    sample = page.get_by_role("link", name="查看关联样本")
    expect(sample).to_have_attribute("href", re.compile("^#samples/.+"))
    sample_id = sample.get_attribute("href").split("/")[-1]
    expect(page.get_by_role("link", name="新建问题单")).to_have_attribute(
        "href", "#cases/new/" + sample_id
    )
    fits_screen(page)
    sample.click()
    expect(page).to_have_url(re.compile("#samples/" + re.escape(sample_id) + "$"))


def test_json_pcm_authorization_playback_and_view_isolation(logged_page, fdg_url):
    page = logged_page()
    open_import(page, fdg_url)
    payload = {
        "title": "核对报修进度",
        "external_id": "PCM-01",
        "started_at": "2026-12-19T10:30:00+08:00",
        "duration_ms": 5000,
        "segments": [
            {
                "speaker": "customer",
                "start_ms": 0,
                "end_ms": 1700,
                "text": "报修有进度了吗？",
            },
            {
                "speaker": "agent",
                "start_ms": 2300,
                "end_ms": 4800,
                "text": "师傅已经出发。",
            },
        ],
        "resolved": True,
        "receipt": "已随业务单核实。",
        "transferred": False,
    }
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "one.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    file = io.BytesIO()
    with wave.open(file, "wb") as audio:
        audio.setparams((1, 2, 8000, 0, "NONE", ""))
        audio.writeframes(b"\x00\x04\x00\xfc" * 20000)
    page.get_by_label("选择 WAV 录音").set_input_files(
        {"name": "sample.wav", "mimeType": "audio/wav", "buffer": file.getvalue()}
    )
    consent = page.get_by_label("我已取得录音上传")
    expect(consent).not_to_be_checked()
    button(page, "导入通话").click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text("请确认录音授权")
    consent.check()
    button(page, "导入通话").click()
    audio = page.locator("audio")
    expect(audio).to_have_attribute("src", re.compile("^blob:"))
    expect(page.get_by_text("已解决", exact=True)).to_be_visible()
    page.get_by_label("播放倍速").select_option("1.25")
    assert audio.evaluate("e => e.playbackRate") == 1.25
    second = page.locator('[data-segment="1"]')
    second.click()
    expect(second).to_have_attribute("aria-current", "true")
    # wait_for_function polls via main-world eval, blocked by the strict CSP.
    # Read currentTime with a function evaluate (callFunctionOn, CSP-safe).
    until = monotonic() + 10
    while audio.evaluate("e => e.currentTime") < 2.3 and monotonic() < until:
        page.wait_for_timeout(20)
    assert audio.evaluate("e => e.currentTime") >= 2.3
    button(page, "单句循环").click()
    expect(button(page, "单句循环")).to_have_attribute("aria-pressed", "true")
    button(page, "暂停").click()
    expect(button(page, "播放")).to_be_enabled()
    page.get_by_label("搜索转写").fill("师傅")
    expect(page.locator("[data-segment]")).to_have_count(1)

    def wrong_view(route):
        response = route.fetch()
        headers = {**response.headers, "x-fdg-view": "unrelated-tenant"}
        route.fulfill(response=response, headers=headers)

    page.route("**/audio", wrong_view)
    page.reload()
    expect(page.get_by_text("录音与当前工作区不匹配", exact=False)).to_be_visible()
    expect(audio).to_have_count(0)
    page.unroute("**/audio", wrong_view)
    button(page, "重试加载录音").click()
    expect(audio).to_have_attribute("src", re.compile("^blob:"))
