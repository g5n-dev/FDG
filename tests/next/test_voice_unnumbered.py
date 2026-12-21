"""An imported receipt must not turn an unnumbered second request green."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    MULTI,
    card,
    configure,
    import_refund,
    merge_last_exchange,
)
from tests.next.test_voice_order_review import read_item


@pytest.mark.parametrize("width", [390, 1440])
def test_unnumbered_refund_stays_pending_on_return_and_reload(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    url, baseline = configure(page, board)
    raw = import_refund(page, board, True, tail="另一笔订单也要退款。")
    args = page, url, raw, baseline
    first = read_item(*args, lambda: page.goto(url))
    current = card(page, MULTI)
    screenshot(page, f"round11-voice-unnumbered-{width}-" + first["result"]["status"])
    assert first["result"]["status"] == "waiting", first
    assert [o["turns"] for o in first["orders"]] == [[1], [2]]
    expect(current).to_contain_text("已核验 0 / 2 笔")
    merge_last_exchange(page, raw)
    saved = read_item(*args, page.go_back)
    assert saved["revision"] == 1 and saved["result"]["status"] == "waiting"
    assert [o["turns"] for o in saved["orders"]] == [[1], [1]]
    assert read_item(*args, page.reload) == saved
    expect(current.locator("header .badge")).to_have_text("待补充")
    selector = current.get_by_label("选择核验订单")
    selector.select_option("2")
    expect(selector.locator("option:checked")).to_contain_text("第 2 笔 · 第 1 轮")
    expect(current).to_contain_text("多笔订单")
    fits_screen(page)
    screenshot(page, f"round11-voice-unnumbered-{width}-merged")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert tuple(
            db.execute(
                """SELECT c.resolved,c.receipt,i.revision FROM voice_calls c
        JOIN voice_index i ON c.id=i.call_id AND c.tenant=i.tenant WHERE c.tenant='jc'
        AND c.id=? AND c.project_id=? AND c.contract_version=1""",
                (raw["id"], raw["project_id"]),
            ).fetchone()
        ) == (1, "RF-A1001", 1)
