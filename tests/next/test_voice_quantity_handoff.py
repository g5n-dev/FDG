"""Trace spoken counts and disputed corrections through the real call desk."""

import json
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import INTENT, card, configure, import_refund
from tests.test_voice_quantity_closure import LOOP


def capture(page, stage, width, data):
    fits_screen(page)
    name = f"round21-order-{stage}-{width}"
    screenshot(page, name)
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(data, ensure_ascii=False, indent=2)
    )


def reload_item(page, raw):
    with page.expect_response("**/flows/work?*") as response:
        page.reload()
    assert response.value.ok and response.value.request.headers["x-tenant"] == "jc"
    data = response.value.json()
    assert data["intent"] == INTENT and data["rule_version"] == 0
    (item,) = [i for i in data["items"] if i["id"] == raw["id"]]
    return item


@pytest.mark.parametrize("width", [390, 1440])
def test_eleven_requested_orders_never_complete_from_a_single_receipt(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    pending, baseline = configure(page, board)
    raw = import_refund(
        page, board, True, tail="一共十一笔订单都要退款。", title="十一笔退款核对"
    )
    contract = f"**/api/voice/projects/{raw['project_id']}/contracts/1"
    with page.expect_response(contract) as loaded:
        page.reload()
    original = loaded.value.json()["report"]
    with page.expect_response("**/flows/work?*") as listed:
        page.goto(pending)
    data = listed.value.json()
    assert data["total"] == len(data["items"]) == baseline + 1
    (initial,) = [i for i in data["items"] if i["id"] == raw["id"]]
    current = card(page, raw["title"])
    badge = current.locator("header .badge")
    assert (initial["result"]["status"], badge.inner_text()) == ("waiting", "待补充")
    assert len(initial["orders"]) == 11 and reload_item(page, raw) == initial
    expect(current).to_contain_text("已核验 0 / 11 笔")
    page.goto(board + "/flows/" + quote(INTENT))
    page.get_by_label("第 1 步字段来源").select_option(label="自定义字段")
    page.get_by_label("第 1 步事实字段").fill("逐笔退款回执")
    with page.expect_response("**/flows/publish") as activated:
        button(page, "启用流程").click()
    assert activated.value.ok, activated.value.text()
    assert not activated.value.request.post_data_json["definition"]["steps"][0][
        "field"
    ].startswith("call.")
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    selector = current.get_by_label("选择核验订单")
    expect(selector.locator("option")).to_have_count(11)
    writes = []

    def submit(index, number, code):
        selector.select_option(str(index))
        current.get_by_role("textbox").fill(f"PROOF-{number:03}")
        with page.expect_response("**/flows/work/" + raw["id"]) as response:
            button(current, "登记并继续").click()
        req = response.value.request
        assert response.value.status == code, response.value.text()
        assert (
            req.headers["x-tenant"] == "jc"
            and req.post_data_json["active_version"] == 2
        )
        assert (
            req.post_data_json["order_index"] == index
            and req.post_data_json["revision"] == 0
        )
        writes.append(code)

    for index in range(1, 11):
        submit(index, index, 200)
        expect(current).to_contain_text(f"已核验 {index} / 11 笔")
    submit(11, 1, 409)
    expect(current.get_by_role("alert")).to_contain_text("其他订单")
    mid = reload_item(page, raw)
    assert mid["result"]["status"] == "waiting"
    expect(badge).to_have_text("待补充")
    expect(current).to_contain_text("已核验 10 / 11 笔")
    capture(
        page,
        "pending",
        width,
        dict(
            status=mid["result"]["status"],
            states=[o["result"]["status"] for o in mid["orders"]],
            writes=writes,
        ),
    )
    submit(11, 11, 200)
    expect(current).to_contain_text("已核验 11 / 11 笔")
    final = reload_item(page, raw)
    expect(badge).to_have_text("已满足本地条件")
    assert [o["result"]["status"] for o in final["orders"]] == ["verified"] * 11
    with connect(tmp_path / "browser.sqlite3") as db:
        key = ("jc", raw["project_id"], raw["id"])
        values = db.execute(
            """SELECT count(*),count(DISTINCT order_key),count(DISTINCT value) FROM voice_order_work
            WHERE tenant=? AND project_id=? AND call_id=? AND active_version=2 AND revision=0 AND contract_version=1 AND rule_version=0""",
            key,
        ).fetchone()
        assert tuple(values) == (11, 11, 11)
        events = db.execute(
            "SELECT count(*) FROM events WHERE tenant='jc' AND actor='fde' AND resource=? AND action='voice.work.record'",
            (raw["id"],),
        ).fetchone()[0]
        assert events == 11
    with page.expect_response(contract) as checked:
        page.reload()
    assert checked.value.json()["report"] == original
    expect(current).to_contain_text("已核验 11 / 11 笔")
    capture(
        page,
        "complete",
        width,
        dict(
            tenant="jc",
            call=raw["id"],
            project=raw["project_id"],
            contract=1,
            flow=2,
            revision=0,
            source="synthetic",
            events=events,
            counts=list(values),
            writes=writes,
            contract_unchanged=True,
            total_calls=original["total"],
            status=final["result"]["status"],
        ),
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_contradictory_order_ids_link_to_the_turn_before_proof_recovery(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    pending, _ = configure(page, board)
    raw = import_refund(page, board, True, tail=LOOP, title="反复更正订单号")
    page.goto(pending)
    current = card(page, raw["title"])
    before = reload_item(page, raw)
    assert before.get("review_turns") == [2] and not before.get("orders"), before
    expect(current).to_contain_text("更正")
    expect(current.get_by_label("选择核验订单")).to_have_count(0)
    capture(
        page,
        "conflict",
        width,
        dict(
            call=raw["id"],
            revision=before["revision"],
            review=before["review_turns"],
            status=before["result"]["status"],
        ),
    )
    current.get_by_role("link", name="核对第 2 轮", exact=True).click()
    editor = page.get_by_role("textbox", name="人工修订", exact=True)
    expect(editor).to_have_value(LOOP)
    editor.fill("不是订单 A1001，是订单 B2002 申请退款。")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.go_back()
    expect(page).to_have_url(pending)
    after = reload_item(page, raw)
    assert not after.get("review_turns") and not after.get("orders")
    assert after["revision"] == 1 and after["result"]["status"] == "waiting"
    expect(current).to_contain_text("整通回执不能核验更正后的订单")
    capture(
        page,
        "corrected",
        width,
        dict(
            call=raw["id"],
            revision=after["revision"],
            status=after["result"]["status"],
            reason=after["result"]["reason"],
        ),
    )
