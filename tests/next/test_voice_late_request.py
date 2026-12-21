"""A final request must remain actionable when an annotator regroups the turn."""

import json
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.test_voice_quality import speech

TITLE = "投诉已登记，客户追加退款"
REFUND = "另外我还要申请退款。"


@pytest.mark.parametrize("mark_first", [False, True])
def test_regroup_keeps_late_refund_and_no_reply_visible(
    logged_page, fdg_url, mark_first
):
    page = logged_page(width=1512, height=1000)
    open_demo(page, fdg_url)
    board = page.url
    page.goto(board + "/flows/" + quote("退费退款"))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    button(page, "启用流程").click()
    track = page.get_by_role("link", name="跟踪处理", exact=True)
    expect(track).to_be_visible()
    work = fdg_url + "/" + track.get_attribute("href")
    page.goto(board + "/import")
    payload = {
        "title": TITLE,
        "external_id": "compound-refund",
        "started_at": "2026-05-12T08:00:00+08:00",
        "duration_ms": 4700,
        "segments": [
            speech(200, 1200, "我要投诉。"),
            speech(1400, 2300, "投诉已登记。", "agent"),
            speech(2600, 4200, REFUND),
        ],
        "resolved": None,
        "transferred": False,
        "receipt": "",
    }
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "late-refund.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(TITLE)
    button(page, "导入通话").click()
    button(page, "通话质检").click()
    flag = page.get_by_text("未见坐席回复", exact=True)
    expect(flag).to_be_visible()
    expect(page.locator("#turn-2")).to_contain_text(REFUND)
    page.goto(work)
    card = page.get_by_role("article").filter(has_text=TITLE)
    expect(card).to_have_count(1)
    card.get_by_role("link", name="第 2 轮", exact=True).click()
    expect(page.get_by_role("textbox", name="人工修订", exact=True)).to_have_value(
        REFUND
    )
    if mark_first:
        button(page, "上一客户轮").click()
        page.get_by_label("人工确认意图").fill("投诉")
        button(page, "下一客户轮").click()
        expect(page.get_by_label("人工确认意图")).to_have_value("")
    page.get_by_label("轮次划分").select_option("same")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    button(page, "通话质检").click()
    expect(page.get_by_label("质检标注版本")).to_have_value("1")
    expect(page.locator("#turn-1")).to_contain_text(REFUND)
    expect(page.locator("#turn-2")).to_have_count(0)
    last_request = page.locator("#turn-1 p").filter(has_text=REFUND)
    expect(last_request).to_contain_text("退费退款")
    expect(last_request).to_contain_text("这次发言后未获回复")
    unanswered = flag.filter(visible=True).count()
    evidence = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
    evidence.mkdir(parents=True, exist_ok=True)
    expect(last_request.get_by_text("本次发言待标注", exact=True)).to_have_count(
        int(mark_first)
    )
    prefix = "late-request-partial" if mark_first else "late-request"
    page.locator("#turn-1").screenshot(path=evidence / f"{prefix}-quality.png")
    page.set_viewport_size({"width": 390, "height": 844})
    fits_screen(page)
    page.set_viewport_size({"width": 1512, "height": 1000})
    page.goto(work)
    expect(page.get_by_text("退款未到账", exact=True)).to_be_visible()
    assert (unanswered, card.count()) == (1, 1)
    expect(card.get_by_label("登记 申请信息")).to_be_visible()
    expect(card.get_by_text("标注 v1", exact=True)).to_be_visible()
    expect(card.get_by_role("link", name="第 1 轮", exact=True)).to_be_visible()
    fits_screen(page)
    page.mouse.move(10, 10)
    page.evaluate("document.fonts.ready")
    page.screenshot(
        path=evidence / f"{prefix}.png",
        full_page=True,
        animations="disabled",
    )
