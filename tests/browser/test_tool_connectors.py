"""Exercise the shared connector workspace through both native and Next shells."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, fits, go, link, save

ROUTE = "connections/connectors"


def discover(page, protocol):
    with page.expect_response("**/api/capabilities/discover") as response:
        page.locator("[data-cap=discover]").click()
    assert response.value.ok, response.value.text()
    result = response.value.json()
    assert result["source"] == protocol
    assert all(op["external_verified"] is False for op in result["operations"])
    box = page.locator("#cap-discovery")
    expect(box).to_contain_text(protocol)
    expect(box.get_by_role("row").filter(has=page.locator("td"))).to_have_count(
        len(result["operations"])
    )
    return box


def test_protocol_selector_keeps_draft_until_example_requested(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, ROUTE, "工具连接器")
    spec = page.locator("textarea[name=spec]")
    expect(page.locator("[data-protocol=OpenAPI]")).to_have_attribute(
        "aria-pressed", "true"
    )
    draft = '{"openapi":"3.1.0","paths":{}}'
    spec.fill(draft)
    fill_example = page.locator("[data-cap=sampleSpec]")
    for protocol in ("MCP", "FDG", "OpenAPI"):
        selector = page.locator(f"[data-protocol={protocol}]")
        selector.click()
        expect(selector).to_have_attribute("aria-pressed", "true")
        expect(page.locator('[data-protocol][aria-pressed="true"]')).to_have_count(1)
        expect(spec).to_have_value(draft)
        if protocol == "MCP":
            page.once("dialog", lambda dialog: dialog.dismiss())
            fill_example.click()
            expect(spec).to_have_value(draft)
            page.once("dialog", lambda dialog: dialog.accept())
        fill_example.click()
        expect(spec).not_to_have_value(draft)
        expect(page.locator("#cap-discovery [data-cap=register]")).to_have_count(0)
        draft = spec.input_value()
        box = discover(page, protocol)
        expect(box.locator("[data-cap=register]")).to_be_enabled()
        expect(box).to_contain_text("快照")
        fits(page)


@pytest.mark.parametrize("account", ["fde", "admin"])
def test_connector_entry_registration_activation_and_replay(
    logged_page, fdg_url, account
):
    page = logged_page(account)
    go(page, fdg_url, "connections", "数据接入与工具")
    if account == "fde":
        # Supply a real local snapshot for the graph handoff.
        button(page, "填入示例").click()
        button(page, "探测字段").click()
        save(page)
        go(page, fdg_url, "connections", "数据接入与工具")
    link(page.locator(".wb-view"), "工具连接器").click()
    expect(page).to_have_url(fdg_url + "/#" + ROUTE)
    for heading in ("工具连接器", "发现工具", "已登记连接器"):
        expect(
            page.get_by_role("heading", level=2, name=heading, exact=True)
        ).to_be_visible()
    for width in (1081, 1440, 1920):
        page.set_viewport_size({"width": width, "height": 960})
        for selector in ("h2", ".cap-catalog-actions button"):
            tops = page.locator(".cap-catalog-card " + selector).evaluate_all(
                "nodes => nodes.map(node => node.getBoundingClientRect().top)"
            )
            assert len(tops) == 2 and abs(tops[0] - tops[1]) <= 1
    library = page.locator("#cap-connectors")
    expect(library.locator("[data-cap=toggle]")).to_have_count(0)
    expect(library.get_by_role("row")).to_have_count(0)
    page.locator("textarea[name=spec]").fill(
        json.dumps(
            {
                "openapi": "3.1.0",
                "paths": {"/chat": {"get": {"operationId": "getTurns"}}},
            }
        )
    )
    box = discover(page, "OpenAPI")
    box.locator("[name=name]").fill("会话快照读取")
    box.locator("[name=target]").select_option("service")
    with page.expect_response("**/api/capabilities/plugins") as registration:
        box.locator("[data-cap=register]").click()
    assert registration.value.ok, registration.value.text()
    plugin = registration.value.json()
    assert plugin["enabled"] is False and plugin["external_verified"] is False
    row = library.get_by_role("row").filter(has_text="会话快照读取")
    expect(row).to_contain_text("未启用")
    expect(row).to_contain_text("OpenAPI")
    expect(row).to_contain_text("getTurns")
    expect(row).to_contain_text("service")
    expect(page.locator("[data-protocol=OpenAPI]")).to_contain_text("1 项已登记")
    expect(library.locator("[data-cap=toggle]")).to_have_count(1)
    replay = link(row, "选择样本演练")
    expect(replay).to_have_count(0)
    # Declining the refresh preserves the registration draft and the disabled row.
    spec = page.locator("textarea[name=spec]")
    spec.fill('{"tools":[]}')
    page.once("dialog", lambda dialog: dialog.dismiss())
    button(row, "启用").click()
    expect(spec).to_have_value('{"tools":[]}')
    expect(button(row, "启用")).to_be_enabled()
    spec.fill("")
    button(row, "启用").click()
    expect(row).to_contain_text("快照演练可用")
    expect(row).to_contain_text("未验证")
    for width in (390, 320):
        page.set_viewport_size({"width": width, "height": 844})
        fits(page)
        assert library.locator(".table-wrap").evaluate(
            "el => el.scrollWidth <= el.clientWidth + 1"
        )
    if account == "admin":
        expect(replay).to_have_count(0)
    else:
        replay.click()
        expect(page.get_by_role("heading", name="证据关系", exact=True)).to_be_visible()
        route, query = urlsplit(page.url).fragment.split("?", 1)
        assert route == "ontology/"
        params = parse_qs(query)
        assert params["tool"] == [plugin["id"]]
        assert params["revision"] == ["1.0.0"]
        expect(page.locator("[name=tool]")).to_have_value(plugin["id"])
        with page.expect_response("**/tools/*/invoke") as invocation:
            button(page, "读取证据").click()
        assert invocation.value.ok, invocation.value.text()
        receipt = invocation.value.json()
        assert receipt["tool_id"] == plugin["id"]
        assert params["binding"] == [receipt["binding_digest"]]
        assert receipt["external_calls"] == 0 and receipt["external_verified"] is False
        go(page, fdg_url, ROUTE, "已登记连接器")
    button(row, "停用").click()
    expect(row).to_contain_text("未启用")
    expect(replay).to_have_count(0)


def test_uploaded_catalog_respects_io_only_scope(logged_page, fdg_url):
    page = logged_page()
    page.get_by_label("切换租户").select_option("hl")
    expect(page).to_have_url(fdg_url + "/#dashboard")
    expect(page.get_by_label("切换租户")).to_have_value("hl")
    go(page, fdg_url, ROUTE, "发现工具")
    # The selected example type never overrides the uploaded document's protocol.
    page.locator("[data-protocol=FDG]").click()
    catalog = {
        "openapi": "3.1.0",
        "paths": {
            "/chat": {"get": {"operationId": "getTurns"}},
            "/events": {"get": {"operationId": "getOrderEvents"}},
            "/order": {"post": {"operationId": "submitOrder"}},
        },
    }
    spec = page.locator("textarea[name=spec]")
    draft = '{"tools":[{"name":"readTurns","annotations":{"readOnlyHint":true}}]}'
    spec.fill(draft)
    previous = discover(page, "MCP").locator("[data-cap=register]")
    expect(previous).to_be_enabled()
    upload = page.locator("input[type=file]")
    file = {
        "name": "tools.json",
        "mimeType": "application/json",
        "buffer": json.dumps(catalog).encode(),
    }
    page.once("dialog", lambda dialog: dialog.dismiss())
    upload.set_input_files(file)
    expect(spec).to_have_value(draft)
    expect(previous).to_be_enabled()
    page.once("dialog", lambda dialog: dialog.accept())
    upload.set_input_files(file)
    expect(spec).not_to_have_value(draft)
    assert json.loads(spec.input_value()) == catalog
    expect(previous).to_have_count(0)
    box = discover(page, "OpenAPI")
    expect(box.locator("[name=operation] option")).to_have_text(["getTurns"])
    expect(box.locator("[name=capability]")).to_have_value("conversation.read_turns@1")
    for operation in ("getOrderEvents", "submitOrder"):
        expect(box.get_by_role("row").filter(has_text=operation)).to_contain_text(
            "未开放"
        )


def test_connector_failed_file_read_preserves_registration_fields(logged_page, fdg_url):
    page = logged_page()
    go(page, fdg_url, ROUTE, "发现工具")
    page.locator("[data-protocol=MCP]").click()
    button(page, "填入示例").click()
    spec = page.locator("textarea[name=spec]")
    original = spec.input_value()
    box = discover(page, "MCP")
    name = box.locator("[name=name]")
    name.fill("已核对的会话工具")
    page.once("dialog", lambda dialog: dialog.dismiss())
    button(page, "填入示例").click()
    expect(name).to_have_value("已核对的会话工具")
    page.once("dialog", lambda dialog: dialog.accept())
    page.locator("input[type=file]").set_input_files(
        {"name": "broken.json", "mimeType": "application/json", "buffer": b"\xff"}
    )
    expect(page.locator("[data-discovery-note]")).to_contain_text("读取失败")
    expect(spec).to_have_value(original)
    expect(name).to_have_value("已核对的会话工具")
    expect(button(box, "登记插件")).to_be_enabled()


def test_connector_deep_link_does_not_bypass_review_role(logged_page, fdg_url):
    page = logged_page("expert1")
    page.goto(fdg_url + "/#" + ROUTE)
    expect(page).to_have_url(fdg_url + "/#tasks")
    expect(link(page, "工具连接器")).to_have_count(0)
    expect(page.locator("[data-cap=discover], #cap-connectors")).to_have_count(0)
    response = page.request.get(
        fdg_url + "/api/capabilities/catalog", headers={"X-Tenant": "jc"}
    )
    assert response.status == 403
