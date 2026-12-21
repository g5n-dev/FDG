"""A13. A directory entry and a local replay cannot verify a remote event service."""

import json

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, fits, go, save
from tests.next.test_optimization_evidence import screenshot


def current_state(operation):
    return {
        "operationId": operation,
        "responses": {
            "200": {
                "description": "Current state only",
                "content": {"application/json": {"schema": {"type": "string"}}},
            }
        },
    }


def parse(page, paths):
    page.locator("[name=spec]").fill(json.dumps({"openapi": "3.1.0", "paths": paths}))
    with page.expect_response("**/api/capabilities/discover") as response:
        button(page, "解析目录").click()
    assert response.value.ok, response.value.text()
    box = page.locator("#cap-discovery")
    expect(box.locator("tbody tr")).to_have_count(len(paths))
    return box


@pytest.mark.parametrize("width", [390, 1440])
def test_current_state_contract_cannot_be_mapped_to_history(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "connections/tools", "发现工具")
    box = parse(
        page,
        {
            "/today": {"get": current_state("getCurrentStatus")},
            "/renamed": {"get": current_state("getBookingEvents")},
        },
    )
    assert "未开放" in box.inner_text()
    expect(button(page, "登记插件")).to_have_count(0)
    for op in ("getCurrentStatus", "getBookingEvents"):
        row = box.get_by_role("row").filter(has_text=op)
        expect(row).to_contain_text("未开放")
        expect(row.locator("td").last).to_contain_text("历史回执")
    fits(page)
    for table in page.locator("#cap-main .table-wrap").all():
        assert table.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    screenshot(page, "round5-plugin-blocked-" + str(width))


def test_snapshot_binding_does_not_claim_external_verification(logged_page, fdg_url):
    page = logged_page(width=1440)
    go(page, fdg_url, "connections/tools", "发现工具")
    box = parse(
        page,
        {
            "/today": {"get": current_state("getCurrentStatus")},
            "/turns": {"get": {"operationId": "getTurns"}},
            "/orders": {"get": {"operationId": "getOrderEvents"}},
        },
    )
    assert box.locator("[name=operation] option").all_text_contents() == [
        "getTurns",
        "getOrderEvents",
    ]
    cap = box.locator("[name=capability]")
    expect(cap.locator("option")).to_have_count(1)
    expect(cap).to_have_value("conversation.read_turns@1")
    box.locator("[name=operation]").select_option("getOrderEvents")
    expect(cap).to_have_value("booking.read_events@1")
    expect(cap.locator("option")).to_have_count(1)
    expect(box).to_contain_text("快照演练")
    expect(box).to_contain_text("未验证")
    with page.expect_response("**/api/capabilities/plugins") as response:
        button(page, "登记插件").click()
    assert response.value.ok, response.value.text()
    row = page.get_by_role("row").filter(has_text="getOrderEvents")
    expect(row).to_contain_text("未启用")
    row.get_by_role("button", name="启用", exact=True).click()
    expect(row).to_contain_text("快照演练可用")
    expect(row).to_contain_text("未验证")
    page.get_by_text("提取为组合工具", exact=True).click()
    page.locator("[name=step1]").select_option(label="getOrderEvents · 1.0.0")
    button(page, "保存组合工具").click()
    group = page.get_by_role("row").filter(has_text="答复时点核验")
    expect(group).to_contain_text("快照演练可用")
    expect(group).to_contain_text("未验证")
    fits(page)
    screenshot(page, "round5-plugin-catalog")


def test_missing_recording_and_stale_receipt_are_not_results(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    save(page)
    samples = page.locator("[name=selected]")
    samples.select_option(label="预约 · A-1001")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    tool = page.locator("[name=tool]")
    tool.select_option("receipts")
    button(page, "读取证据").click()
    receipt = page.locator("#cap-receipt")
    expect(receipt).to_contain_text("PENDING")
    tool.select_option("turns")
    assert "PENDING" not in receipt.inner_text()
    samples.select_option(label="预约 · A-1003")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1003")
    tool.select_option("receipts")
    with page.expect_response("**/api/capabilities/tools/receipts/invoke") as response:
        button(page, "读取证据").click()
    assert response.value.ok, response.value.text()
    assert response.value.json()["recording"] == "missing"
    expect(receipt).to_contain_text("缺少录制")
    expect(receipt).to_contain_text("外部调用 0 次")
    expect(receipt).to_contain_text("无法判断")
    fits(page)
    screenshot(page, "round5-plugin-missing")


def test_unavailable_source_cannot_be_enabled_from_catalog(
    logged_page, fdg_url, tmp_path
):
    import sqlite3

    page = logged_page(width=390)
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
            ).rowcount
            == 1
        )
        assert (
            db.execute(
                "UPDATE cap_registry SET enabled=0 WHERE tenant='jc' AND id='receipts'"
            ).rowcount
            == 1
        )
    go(page, fdg_url, "connections/tools", "发现工具")
    row = page.get_by_role("row").filter(has_text="booking.read_events@1")
    expect(row).to_be_visible()
    assert row.get_by_role("button", name="启用", exact=True).is_disabled()
    page.get_by_text("提取为组合工具", exact=True).click()
    expect(button(page, "保存组合工具")).to_be_disabled()
    fits(page)
    screenshot(page, "round5-plugin-disabled")
