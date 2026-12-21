"""Keep case count, independent per-order proof and the raw contract result separate."""

from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import INTENT, MULTI, card, import_refund


@pytest.mark.parametrize("width", [390, 1440])
def test_per_order_proof_progress_is_recovered_without_changing_the_call(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    raw = import_refund(page, board, True)
    page.goto(board + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    for _ in range(2):
        button(page, "删除第 1 步").click()
    with page.expect_response("**/flows/publish") as active:
        button(page, "启用流程").click()
    assert active.value.ok, active.value.text()
    step = active.value.request.post_data_json["definition"]["steps"][0]
    assert step["kind"] == "receipt" and not step["field"].startswith("call.")
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    current = card(page, MULTI)
    selector = current.get_by_label("选择核验订单", exact=True)
    field = current.get_by_role("textbox")
    expect(selector).to_be_visible()
    expect(selector.locator("option")).to_have_count(2)
    expect(current).to_contain_text("已核验 0 / 2 笔")
    field.fill("R-1001")
    selector.select_option("2")
    expect(field).to_have_value("")
    field.fill("R-2002")
    selector.select_option("1")
    expect(field).to_have_value("R-1001")

    def submit(index, status):
        with page.expect_response("**/flows/work/" + raw["id"]) as saved:
            button(current, "登记并继续").click()
        assert saved.value.request.post_data_json["order_index"] == index
        assert saved.value.status == status, saved.value.text()

    submit(1, 200)
    expect(current).to_contain_text("已核验 1 / 2 笔")
    expect(current.locator("header .badge")).to_have_text("待补充")
    selector.select_option("2")
    expect(field).to_have_value("R-2002")
    field.fill("R-1001")
    submit(2, 409)
    expect(current.get_by_role("alert")).to_contain_text("其他订单")
    page.reload()
    expect(current).to_contain_text("已核验 1 / 2 笔")
    selector.select_option("2")
    expect(field).to_have_value("")
    field.fill("R-2002")
    submit(2, 200)
    expect(current).to_contain_text("已核验 2 / 2 笔")
    page.reload()
    expect(current.locator("header .badge")).to_have_text("已满足本地条件")
    for i in (1, 2):
        selector.select_option(str(i))
        expect(current).to_contain_text("R-1001" if i == 1 else "R-2002")
        expect(current).not_to_contain_text("R-2002" if i == 1 else "R-1001")
    fits_screen(page)
    screenshot(page, f"round9-ui-proof-{width}")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE resource=? AND action='voice.work.record'",
                (raw["id"],),
            ).fetchone()[0]
            == 2
        )
        assert tuple(
            db.execute(
                "SELECT receipt,resolved FROM voice_calls WHERE id=?", (raw["id"],)
            ).fetchone()
        ) == ("RF-A1001", 1)
