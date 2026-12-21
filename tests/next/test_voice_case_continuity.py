"""Case follow-up must neither bury nor silently switch the active order."""

import json
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from fdg.workbench import Issue, create_case
from tests.browser.test_case_verification_handoff import move
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    INTENT,
    MULTI,
    SINGLE,
    card,
    configure,
    contract_report,
    import_refund,
    merge_last_exchange,
)

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def add_cases(path, source, count):
    actor = {"id": "fde", "tenant": "jc", "role": "fde"}
    expected = {}
    with connect(path, write=True) as db:
        for n in range(count):
            title = f"合成逐笔核对 {n:03d}"
            cid = create_case(
                db,
                actor,
                Issue(
                    sample_id=source["sample_id"], title=title, reason="补充原始凭证"
                ),
            )["id"]
            expected[cid] = title
    return expected


def change_case(page, link, cid, title):
    with page.context.expect_page() as popup:
        link.click()
    issue = popup.value
    issue.set_default_timeout(5000)
    expect(issue.get_by_role("heading", name=title, exact=True)).to_be_visible()
    move(issue, cid, "转为诊断中", "逐笔核实原始凭证")
    issue.close()
    with page.expect_response("**/flows/work?*") as fresh:
        button(page, "刷新待办").click()
    assert fresh.value.ok and fresh.value.request.headers["x-tenant"] == "jc"
    return fresh.value.json()


def capture(page, label, width, focus, **record):
    OUT.mkdir(exist_ok=True, parents=True)
    focus.evaluate("el => el.scrollIntoView({block:'center'})")
    fits_screen(page)
    target = OUT / f"round24-voice-{label}-{width}"
    page.screenshot(path=target.with_suffix(".png"), animations="disabled")
    target.with_suffix(".json").write_text(
        json.dumps(record, ensure_ascii=False, indent=2) + "\n"
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_long_call_case_list_keeps_orders_reachable(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    url, baseline = configure(page, board)
    import_refund(page, board, False)
    source = import_refund(page, board, True)
    report = contract_report(page, source)
    path = tmp_path / "browser.sqlite3"
    expected = add_cases(path, source, 257)
    with page.expect_response("**/flows/work?*") as response:
        page.goto(url)
    data = response.value.json()
    assert data["total"] == baseline + 2
    current = card(page, MULTI)
    group = current.get_by_role("group", name="同通话问题单")
    links = group.locator('a[href^="#cases/"]:not([href^="#cases/new/"])')
    expect(links).to_have_count(257)
    order = [
        c["id"]
        for c in next(x for x in data["items"] if x["id"] == source["id"])["cases"]
    ]
    assert len(order) == 257 and set(order) == set(expected)
    assert (
        links.evaluate_all("rows => rows.map(x=>x.getAttribute('href').slice(7))")
        == order
    )
    last = order[-1]
    expect(card(page, SINGLE)).not_to_contain_text(last)
    select = current.get_by_label("选择核验订单")
    current.evaluate("el => el.scrollIntoView({block:'start'})")
    gap = select.bounding_box()["y"] - group.bounding_box()["y"]
    assert gap < page.viewport_size["height"] * 0.6, f"问题单区至核验入口 {gap}px"
    expect(select).to_be_in_viewport()
    links.last.scroll_into_view_if_needed()
    expect(links.last).to_be_in_viewport()
    search = group.get_by_role("searchbox", name="查找问题单编号")
    search.fill(last + "-不存在")
    expect(links).to_have_count(0)
    expect(group).to_contain_text("没有匹配的问题单")
    expect(group.get_by_role("link", name="从本通话登记问题")).to_be_visible()
    button(group, "清除筛选").click()
    expect(links).to_have_count(257)
    selector_value = select.input_value()
    button(group, "收起问题单").click()
    expect(links).to_have_count(0)
    expect(select).to_have_value(selector_value)
    expect(group.get_by_role("link", name="从本通话登记问题")).to_be_visible()
    button(group, "展开问题单").click()
    expect(links).to_have_count(257)
    search.fill(last)
    expect(links).to_have_count(1)
    expect(links.first).to_have_attribute("href", "#cases/" + last)
    capture(
        page,
        "search",
        width,
        group,
        selected=last,
        position=257,
        total=257,
        gap=gap,
        call=source["id"],
    )
    data = change_case(page, links.first, last, expected[last])
    sample = next(x for x in data["items"] if x["id"] == source["id"])
    assert sample["cases"][0] == {"id": last, "version": 2, "state": "diagnosis"}
    assert [r["id"] for r in sample["cases"][1:]] == order[:-1]
    expect(links.first).to_contain_text(last)
    expect(links.first).to_contain_text("诊断中 v2")
    expect(links).to_have_count(257)
    expect(current).to_contain_text("已核验 0 / 2")
    capture(
        page,
        "list",
        width,
        group,
        selected=last,
        position=1,
        version=2,
        other_unchanged=256,
        call=source["id"],
    )
    assert contract_report(page, source) == report
    with connect(path) as db:
        states = dict(
            db.execute(
                "SELECT state,count(*) FROM cases WHERE tenant='jc' AND sample_id=? GROUP BY state",
                (source["sample_id"],),
            )
        )
        assert states == {"new": 256, "diagnosis": 1}
        assert db.execute("SELECT COUNT(*) FROM voice_order_work").fetchone()[0] == 0
        assert db.execute("SELECT COUNT(*) FROM voice_work").fetchone()[0] == 0


@pytest.mark.parametrize("width", [390, 1440])
def test_refresh_after_issue_change_keeps_exact_order_and_draft(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    import_refund(page, board, False)
    source = import_refund(page, board, True)
    report = contract_report(page, source)
    path = tmp_path / "browser.sqlite3"
    ((cid, title),) = add_cases(path, source, 1).items()
    page.goto(board + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    for _ in range(2):
        button(page, "删除第 1 步").click()
    with page.expect_response("**/flows/publish") as flow:
        button(page, "启用流程").click()
    assert flow.value.ok
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    current = card(page, MULTI)
    selector = current.get_by_label("选择核验订单")
    field = current.get_by_role("textbox")
    expect(current.get_by_role("searchbox")).to_have_count(0)
    field.fill("R-1001")
    selector.select_option("2")
    field.fill("R-2002")
    data = change_case(
        page, current.get_by_role("link").filter(has_text=cid), cid, title
    )
    item = next(x for x in data["items"] if x["id"] == source["id"])
    assert item["cases"] == [{"id": cid, "version": 2, "state": "diagnosis"}]
    expect(current).to_contain_text("诊断中 v2")
    expect(selector).to_have_value("2", timeout=1500)
    expect(field).to_have_value("R-2002")
    expect(current).to_contain_text("已核验 0 / 2")
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 0
    capture(
        page,
        "draft",
        width,
        selector,
        issue=cid,
        order=2,
        call=source["id"],
        version=2,
        verified=0,
    )
    with page.expect_response("**/flows/work/" + source["id"]) as saved:
        button(current, "登记并继续").click()
    req = saved.value.request.post_data_json
    assert saved.value.ok and req["order_index"] == 2 and req["value"] == "R-2002"
    assert req["active_version"] == 1 and req["rule_version"] == req["revision"] == 0
    expect(current).to_contain_text("已核验 1 / 2")
    selector.select_option("1")
    expect(field).to_have_value("R-1001")
    with page.expect_response("**/flows/work?*") as refreshed:
        page.reload()
    row = next(x for x in refreshed.value.json()["items"] if x["id"] == source["id"])
    assert [x["result"]["status"] for x in row["orders"]] == ["waiting", "verified"]
    expect(selector).to_have_value("1")
    expect(field).to_have_value("")
    assert contract_report(page, source) == report
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 0


@pytest.mark.parametrize("width", [390, 1440])
def test_annotation_revision_never_inherits_old_order_context(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    source = import_refund(page, board, True)
    page.goto(board + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    for _ in range(2):
        button(page, "删除第 1 步").click()
    with page.expect_response("**/flows/publish") as flow:
        button(page, "启用流程").click()
    assert flow.value.ok
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    current = card(page, MULTI)
    selector = current.get_by_label("选择核验订单")
    field = current.get_by_role("textbox")
    field.fill("合成草稿一")
    selector.select_option("2")
    field.fill("合成草稿二")
    peer = page.context.new_page()
    peer.set_default_timeout(5000)
    peer.goto(page.url)
    merge_last_exchange(peer, source)
    peer.close()
    expect(selector).to_have_value("2")
    expect(field).to_have_value("合成草稿二")
    with page.expect_response("**/flows/work?*") as refreshed:
        button(page, "刷新待办").click()
    assert refreshed.value.ok
    row = next(x for x in refreshed.value.json()["items"] if x["id"] == source["id"])
    assert row["revision"] == 1
    assert [x["result"]["status"] for x in row["orders"]] == ["waiting", "waiting"]
    expect(current).to_contain_text("标注 v1")
    expect(selector).to_have_value("1")
    expect(field).to_have_value("")
    selector.select_option("2")
    expect(field).to_have_value("")
    fits_screen(page)
    capture(
        page,
        "revision",
        width,
        selector,
        revision=1,
        call=source["id"],
        previous_revision=0,
        active_version=1,
        old_drafts=2,
        restored_drafts=0,
        first_selected_after_revision=1,
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM voice_order_work").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM voice_work").fetchone()[0] == 0
