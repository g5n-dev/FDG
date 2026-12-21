"""Cross-call conflicts must leave the second card editable after refresh."""

from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    INTENT,
    MULTI,
    SINGLE,
    card,
    import_refund,
)


@pytest.mark.parametrize("width", [390, 1440])
def test_two_real_calls_cannot_close_different_orders_with_one_proof(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    first = import_refund(page, board, True)
    second = import_refund(page, board, False)
    assert first["project_id"] == second["project_id"]
    page.goto(board + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    for _ in range(2):
        button(page, "删除第 1 步").click()
    with page.expect_response("**/flows/publish") as active:
        button(page, "启用流程").click()
    assert active.value.ok
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    many, one = card(page, MULTI), card(page, SINGLE)

    def submit(target, raw, receipt, status):
        target.get_by_role("textbox").fill(receipt)
        with page.expect_response("**/flows/work/" + raw["id"]) as saved:
            button(target, "登记并继续").click()
        assert saved.value.request.headers["x-tenant"] == "jc"
        assert saved.value.status == status, saved.value.text()

    submit(many, first, "PROOF-1001", 200)
    expect(many).to_contain_text("已核验 1 / 2 笔")
    submit(one, second, "ｐｒｏｏｆ-１００１", 409)
    expect(one.get_by_role("alert")).to_contain_text("其他订单")
    expect(one.get_by_role("textbox")).to_have_value("ｐｒｏｏｆ-１００１")
    expect(one.locator("header .badge")).to_have_text("待补充")
    fits_screen(page)
    screenshot(page, f"round13-voice-conflict-{width}")
    page.reload()
    expect(one.locator("header .badge")).to_have_text("待补充")
    expect(many).to_contain_text("已核验 1 / 2 笔")
    submit(one, second, "PROOF-3003", 200)
    expect(one.locator("header .badge")).to_have_text("已满足本地条件")
    many.get_by_label("选择核验订单", exact=True).select_option("2")
    submit(many, first, "PROOF-2002", 200)
    expect(many).to_contain_text("已核验 2 / 2 笔")
    page.reload()
    for target in (many, one):
        expect(target.locator("header .badge")).to_have_text("已满足本地条件")
    fits_screen(page)
    screenshot(page, f"round13-voice-corrected-{width}")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM voice_work WHERE call_id=?", (second["id"],)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM voice_order_work WHERE call_id=?", (first["id"],)
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record' AND resource IN (?,?)",
                (first["id"], second["id"]),
            ).fetchone()[0]
            == 3
        )
        for raw in (first, second):
            assert (
                db.execute(
                    "SELECT receipt FROM voice_calls WHERE id=?", (raw["id"],)
                ).fetchone()[0]
                == raw["receipt"]
            )


@pytest.mark.parametrize("width", [390, 1440])
def test_changed_order_number_must_get_an_independent_receipt(
    logged_page, fdg_url, tmp_path, width
):
    from tests.next.test_voice_order_handoff import configure

    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    raw = import_refund(
        page, board, False, tail="订单 C3003 说错了，应该是 B2002 申请退款。"
    )
    work_url, _ = configure(page, board)
    item = card(page, SINGLE)
    expect(item.locator("header .badge")).to_have_text("待补充", timeout=1800)
    expect(item).to_contain_text("更正")
    expect(item.get_by_role("textbox")).to_have_count(0)
    expect(item.get_by_label("选择核验订单", exact=True)).to_have_count(0)
    fits_screen(page)
    screenshot(page, f"round13-voice-number-{width}")
    page.goto(board + "/flows/" + quote(INTENT))
    page.get_by_label("第 1 步字段来源").select_option("")
    page.get_by_label("第 1 步事实字段").fill("更正订单的回执")
    with page.expect_response("**/flows/publish") as active:
        button(page, "启用流程").click()
    assert active.value.ok, active.value.text()
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    expect(page).to_have_url(work_url)
    item.get_by_label("登记 更正订单的回执").fill("RF-NEW-2002")
    with page.expect_response("**/flows/work/" + raw["id"]) as response:
        button(item, "登记并继续").click()
    assert (
        response.value.ok
        and response.value.request.post_data_json["active_version"] == 2
    )
    expect(item.locator("header .badge")).to_have_text("已满足本地条件")
    page.reload()
    expect(item).to_contain_text("RF-NEW-2002")
    fits_screen(page)
    screenshot(page, f"round13-voice-number-recovered-{width}")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert tuple(
            db.execute(
                "SELECT receipt,resolved FROM voice_calls WHERE id=?", (raw["id"],)
            ).fetchone()
        ) == ("RF-C3003", 1)


@pytest.mark.parametrize("width", [390, 1440])
def test_source_collision_returns_previous_card_to_waiting_after_reload(
    logged_page, fdg_url, tmp_path, width
):
    import json

    from tests.next.test_voice_order_handoff import configure
    from tests.test_voice_quality import speech

    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    raw = import_refund(page, board, False)
    work_url, _ = configure(page, board)
    expect(card(page, SINGLE).locator("header .badge")).to_have_text("已满足本地条件")
    title = "同回执不同订单复核"
    payload = {
        "title": title,
        "external_id": "proof-source-D4004",
        "started_at": "2026-05-12T09:00:00+08:00",
        "duration_ms": 4700,
        "segments": [
            speech(200, 1200, "订单 D4004 申请退款。"),
            speech(1500, 3300, "已登记。", "agent"),
        ],
        "resolved": True,
        "transferred": False,
        "receipt": raw["receipt"],
    }
    page.goto(board + "/import")
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "later.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(title)
    with page.expect_response("**/api/voice/calls") as saved:
        button(page, "导入通话").click()
    assert saved.value.ok and saved.value.json()["project_id"] == raw["project_id"]
    page.goto(work_url)
    for target in [card(page, SINGLE), card(page, title)]:
        expect(target.locator("header .badge")).to_have_text("待补充", timeout=1800)
        expect(target).to_contain_text("不同订单")
    page.reload()
    expect(card(page, SINGLE).locator("header .badge")).to_have_text("待补充")
    fits_screen(page)
    screenshot(page, f"round13-voice-sources-{width}")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM voice_calls WHERE project_id=? AND receipt=? AND resolved=1",
                (raw["project_id"], raw["receipt"]),
            ).fetchone()[0]
            == 2
        )
