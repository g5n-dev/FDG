"""A single call-level receipt must not clear two transcribed orders."""

import json
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import INTENT, card, configure
from tests.next.test_voice_quantity_handoff import reload_item
from tests.test_voice_split_identifier_closure import transcript


@pytest.mark.parametrize("width", [390, 1440])
def test_split_refunds_require_separate_evidence_from_import_to_refresh(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    pending, prior = configure(page, board)
    payload = dict(
        title="尾号不同的两笔退款",
        external_id="split-refs",
        started_at="2026-05-12T08:00:00+08:00",
        duration_ms=4000,
        segments=transcript("订单 A10", "01 申请退款", None, "订单 A10", "02 也要退款"),
        resolved=True,
        transferred=False,
        receipt="RF-ONLY-ONE",
    )
    page.goto(board + "/import")
    page.get_by_label("导入 JSON").set_input_files(
        dict(
            name="split.json",
            mimeType="application/json",
            buffer=json.dumps(payload).encode(),
        )
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    with page.expect_response("**/api/voice/calls") as submitted:
        button(page, "导入通话").click()
    assert submitted.value.ok
    raw = submitted.value.json()
    assert (
        raw["contract_version"] == 1
        and submitted.value.request.headers["x-tenant"] == "jc"
    )
    assert raw["segments"] == payload["segments"]
    expect(page.get_by_text("02 也要退款", exact=True)).to_be_visible()
    contract = f"**/api/voice/projects/{raw['project_id']}/contracts/1"
    with page.expect_response(contract) as info:
        page.reload()
    original = info.value.json()["report"]
    assert (original["total"], original["north_star"]["known"]) == (7, 6)
    with page.expect_response("**/flows/work?*") as response:
        page.goto(pending)
    work = response.value.json()
    assert work["total"] == prior + 1 and work["active_version"] == 1
    start = next(r for r in work["items"] if r["id"] == raw["id"])
    current = card(page, raw["title"])
    badge = current.locator("header .badge")
    expect(badge).to_be_visible()
    fits_screen(page)
    screenshot(page, f"round28-voice-{start['result']['status']}-{width}")
    assert (start["result"]["status"], badge.inner_text()) == ("waiting", "待补充")
    assert [o["turns"] for o in start["orders"]] == [[2], [4]]
    expect(current).to_contain_text("已核验 0 / 2 笔")
    current.get_by_role("link", name="通话回放", exact=True).click()
    expect(page.get_by_text("02 也要退款", exact=True)).to_be_visible()
    page.go_back()
    expect(page).to_have_url(pending)
    assert reload_item(page, raw) == start
    page.goto(board + "/flows/" + quote(INTENT))
    page.get_by_label("第 1 步字段来源").select_option(label="自定义字段")
    page.get_by_label("第 1 步事实字段").fill("独立退款回执")
    with page.expect_response("**/flows/publish") as activation:
        button(page, "启用流程").click()
    assert activation.value.ok
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    selector = current.get_by_label("选择核验订单")
    expect(selector.locator("option")).to_have_count(2)
    writes = []

    def submit(index, value, code):
        selector.select_option(str(index))
        current.get_by_role("textbox").fill(value)
        with page.expect_response("**/flows/work/" + raw["id"]) as write:
            button(current, "登记并继续").click()
        assert write.value.status == code
        body = write.value.request.post_data_json
        assert write.value.request.headers["x-tenant"] == "jc"
        assert (
            body["active_version"],
            body["revision"],
            body["rule_version"],
            body["order_index"],
        ) == (2, 0, 0, index)
        writes.append(code)

    submit(1, "RF-SEPARATE-1", 200)
    expect(current).to_contain_text("已核验 1 / 2 笔")
    submit(2, "ＲＦ-SEPARATE-1", 409)
    expect(current.get_by_role("alert")).to_contain_text("其他订单")
    mid = reload_item(page, raw)
    assert [o["result"]["status"] for o in mid["orders"]] == ["verified", "waiting"]
    expect(badge).to_have_text("待补充")
    submit(2, "RF-SEPARATE-2", 200)
    expect(current).to_contain_text("已核验 2 / 2 笔")
    end = reload_item(page, raw)
    assert end["result"]["status"] == "verified"
    with connect(tmp_path / "browser.sqlite3") as db:
        counts = db.execute(
            """SELECT count(*),count(DISTINCT order_key),count(DISTINCT value) FROM voice_order_work
        WHERE tenant='jc' AND project_id=? AND call_id=? AND contract_version=1 AND rule_version=0 AND revision=0 AND active_version=2""",
            (raw["project_id"], raw["id"]),
        ).fetchone()
        assert tuple(counts) == (2, 2, 2)
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record' AND actor='fde' AND tenant='jc' AND resource=?",
                (raw["id"],),
            ).fetchone()[0]
            == 2
        )
    with page.expect_response(contract) as again:
        page.reload()
    assert again.value.json()["report"] == original
    expect(badge).to_have_text("已满足本地条件")
    fits_screen(page)
    name = f"round28-voice-complete-{width}"
    screenshot(page, name)
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                call=raw["id"],
                contract=1,
                revision=0,
                flow=2,
                rule=0,
                project=raw["project_id"],
                source="synthetic",
                orders=[o["turns"] for o in start["orders"]],
                writes=writes,
                counts=list(counts),
                events=2,
                contract_unchanged=True,
                refreshed=True,
            ),
            indent=2,
        )
    )
