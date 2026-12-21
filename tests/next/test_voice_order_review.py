"""Review a second named order without guessing the intent of “也是”."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect, load
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    INTENT,
    MULTI,
    card,
    configure,
    import_refund,
)

TAIL = "订单 B2002 也是。"


def read_item(page, pending, raw, baseline, navigate):
    with page.expect_response("**/flows/work?*") as response:
        navigate()
    expect(page).to_have_url(pending)
    assert response.value.ok and response.value.request.headers["x-tenant"] == "jc"
    listing = response.value.json()
    assert listing["total"] == len(listing["items"]) == baseline + 1
    assert listing["intent"] == INTENT and listing["active_version"] == 1
    (item,) = [entry for entry in listing["items"] if entry["id"] == raw["id"]]
    assert all(fragment not in str(item) for fragment in ("A1001", "B2002"))
    expect(card(page, MULTI)).to_contain_text(f"标注 v{item['revision']}")
    fits_screen(page)
    return item


@pytest.mark.parametrize("width", [390, 1440])
def test_implicit_second_order_links_to_the_unassigned_turn_then_reopens_per_order(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    pending, baseline = configure(page, board)
    raw = import_refund(page, board, True, tail=TAIL)
    args = page, pending, raw, baseline
    original = read_item(*args, lambda: page.goto(pending))
    current = card(page, MULTI)
    badge = current.locator("header .badge")
    screenshot(page, f"round9-ui-review-{width}-" + original["result"]["status"])
    assert (original["result"]["status"], badge.inner_text()) == ("waiting", "待补充")
    assert original["turns"] == [1] and original["review_turns"] == [2]
    assert not original.get("orders") and not original["facts"]
    assert read_item(*args, page.reload) == original
    expect(current).to_contain_text("多笔订单")
    expect(current.get_by_label("选择核验订单")).to_have_count(0)
    review = current.get_by_role("link", name="核对第 2 轮", exact=True)
    expect(review).to_have_attribute(
        "href", board[board.index("#") :] + "/annotate/" + raw["id"] + "/2"
    )
    review.click()
    expect(page.get_by_role("textbox", name="人工修订", exact=True)).to_have_value(TAIL)
    intent = page.get_by_label("人工确认意图")
    expect(intent).to_have_value("")
    intent.fill(INTENT)
    with page.expect_response(
        lambda r: (
            r.request.method == "POST" and r.url.endswith(f"/calls/{raw['id']}/labels")
        )
    ) as save:
        button(page, "保存标注").click()
    assert save.value.ok, save.value.text()
    assert save.value.request.post_data_json["segments"][-1]["intent"] == INTENT
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    confirmed = read_item(*args, page.go_back)
    assert confirmed["revision"] == 1 and confirmed["turns"] == [1, 2]
    assert not confirmed.get("review_turns")
    assert [
        (order["order_index"], order["turns"], order["result"]["status"])
        for order in confirmed["orders"]
    ] == [(1, [1], "waiting"), (2, [2], "waiting")]
    assert read_item(*args, page.reload) == confirmed
    expect(review).to_have_count(0)
    expect(badge).to_have_text("待补充")
    expect(current).to_contain_text("已核验 0 / 2 笔")
    selector = current.get_by_label("选择核验订单")
    selector.select_option("2")
    expect(selector.locator("option:checked")).to_contain_text("第 2 笔 · 第 2 轮")
    expect(current).to_contain_text("多笔订单")
    fits_screen(page)
    screenshot(page, f"round9-ui-review-{width}-annotated")
    with connect(tmp_path / "browser.sqlite3") as db:
        (row,) = db.execute(
            """SELECT c.receipt,c.resolved,l.segments FROM voice_calls c
            JOIN voice_labels l ON l.call_id=c.id AND l.tenant=c.tenant
            WHERE c.tenant='jc' AND c.id=? AND c.project_id=? AND c.contract_version=1 AND l.revision=1""",
            (raw["id"], raw["project_id"]),
        )
        assert (row["receipt"], row["resolved"]) == ("RF-A1001", 1)
        last = load(row["segments"])[-1]
        assert (last["turn"], last["text"], last["intent"]) == (2, TAIL, INTENT)
