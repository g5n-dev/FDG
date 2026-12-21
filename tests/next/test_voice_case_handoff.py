"""A pending multi-order call can be triaged without manufacturing a receipt."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_case_verification_handoff import move
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    MULTI,
    SINGLE,
    card,
    configure,
    contract_report,
    import_refund,
)


@pytest.mark.parametrize("width", [390, 1440])
def test_manual_case_returns_to_same_call_without_settling_orders(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    url, baseline = configure(page, board)
    import_refund(page, board, False)
    source = import_refund(page, board, True)
    report = contract_report(page, source)
    with page.expect_response("**/flows/work?*") as initial:
        page.goto(url)
    current = card(page, MULTI)
    start = initial.value.json()
    assert start["total"] == baseline + 2
    item = next(x for x in start["items"] if x["id"] == source["id"])
    assert item["result"]["status"] == "waiting"
    open_case = current.get_by_role("link", name="从本通话登记问题", exact=True)
    expect(open_case).to_have_attribute("href", "#cases/new/" + source["sample_id"])
    assert item["cases"] == [] and item["sample_id"] == source["sample_id"]
    with page.context.expect_page() as popup:
        open_case.click()
    issue = popup.value
    issue.set_default_timeout(5000)
    title = "核实两笔退款的独立凭证"
    issue.locator("input[name=title]").fill(title)
    issue.locator("textarea[name=reason]").fill("整通回执不能覆盖两笔订单")
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile) as db:
        assert not db.execute(
            "SELECT 1 FROM cases WHERE tenant='jc' AND sample_id=?",
            (source["sample_id"],),
        ).fetchone()
    with issue.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/cases")
    ) as created:
        button(issue, "创建问题单").click()
    assert created.value.ok and created.value.request.headers["x-tenant"] == "jc"
    assert created.value.request.post_data_json["sample_id"] == source["sample_id"]
    cid = created.value.json()["id"]
    expect(issue.get_by_role("heading", name=title, exact=True)).to_be_visible()
    fits_screen(issue)
    issue.close()
    with page.expect_response("**/flows/work?*") as refreshed:
        button(page, "刷新待办").click()
    assert refreshed.value.ok
    link = current.get_by_role("link").filter(has_text=cid)
    expect(link).to_have_attribute("href", "#cases/" + cid)
    expect(link).to_contain_text("待处理 v1")
    with page.context.expect_page() as popup:
        link.click()
    issue = popup.value
    issue.set_default_timeout(5000)
    expect(issue.get_by_role("heading", name=title, exact=True)).to_be_visible()
    move(issue, cid, "转为诊断中", "分笔核对原话")
    issue.close()
    with page.expect_response("**/flows/work?*") as reloaded:
        assert contract_report(page, source) == report
    end = reloaded.value.json()
    assert reloaded.value.request.headers["x-tenant"] == "jc"
    item["cases"] = [{"id": cid, "state": "diagnosis", "version": 2}]
    assert end == start
    expect(link).to_contain_text("诊断中 v2")
    expect(card(page, SINGLE)).not_to_contain_text(cid)
    expect(current).to_contain_text("已核验 0 / 2")
    fits_screen(page)
    screenshot(page, f"round23-voice-case-{width}")
    with connect(dbfile) as db:
        assert [
            tuple(row)
            for row in db.execute(
                """SELECT c.id,c.version,c.state,v.id,v.project_id,v.contract_version
            FROM cases c JOIN voice_calls v ON v.tenant=c.tenant AND v.sample_id=c.sample_id
            WHERE c.tenant='jc' AND c.sample_id=?""",
                (source["sample_id"],),
            )
        ] == [(cid, 2, "diagnosis", source["id"], source["project_id"], 1)]
        assert [
            tuple(row)
            for row in db.execute(
                """SELECT version,state FROM case_updates
               WHERE tenant='jc' AND case_id=? ORDER BY version""",
                (cid,),
            )
        ] == [(1, "new"), (2, "diagnosis")]
        assert [
            row[0]
            for row in db.execute(
                """SELECT action FROM events WHERE tenant='jc' AND resource=?
               AND action LIKE 'case.%' ORDER BY id""",
                (cid,),
            )
        ] == ["case.create", "case.diagnosis"]
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 0
