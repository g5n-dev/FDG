"""Exercise the real FDG worker, tenant checks and draft API with local browser observations."""

import json
import threading

import pytest
from playwright.sync_api import expect

from fdg import site_browser
from tests.next.test_administration import button, fits, open_enterprise

OBSERVE_MODEL_SESSION = True
SITES = "**/api/capabilities/site-scan"
LOGIN = "https://desk.example.invalid/login"
DETAIL = "https://desk.example.invalid/calls/C-2071"


@pytest.fixture
def source(tmp_path, monkeypatch):
    manifest = tmp_path / "sites.json"
    manifest.write_text(
        json.dumps(
            [
                {
                    "tenant": "jc",
                    "target": "booking",
                    "product": "云桥",
                    "version": "v3",
                    "template_group": "test",
                    "url": LOGIN,
                    "ready": "main[data-grant=jc]",
                    "pages": [
                        {"path": "/cases", "name": "工单", "kind": "list"},
                        {"path": "/calls/{id}", "name": "会话", "kind": "detail"},
                    ],
                }
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(manifest))
    observations = [
        {
            "path": "/cases",
            "fields": [
                {"label": "工单编号", "type": "text"},
                {"label": "处理进度", "type": "enum"},
            ],
        },
        {
            "path": "/calls/{id}",
            "fields": [
                {"label": "工单编号", "type": "text"},
                {"label": "会话时长", "type": "number"},
            ],
        },
    ]
    signed_in = threading.Event()

    def scan(site, progress, cancelled):
        assert site.url in (LOGIN, DETAIL)
        progress("login", 0)
        while not signed_in.wait(0.05):
            if cancelled():
                raise site_browser.ScanError("已停止扫描。")
        progress("scanning", 1)
        return {"pages": observations, "gaps": []}

    monkeypatch.setattr(site_browser, "scan", scan)
    yield signed_in, observations
    signed_in.set()


@pytest.mark.parametrize("width", [320, 1440])
def test_login_progress_review_and_incremental_scan(logged_page, source, width):
    signed_in, observations = source
    page = logged_page(width=width)
    section = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    url = section.get_by_label("目标系统网址")
    start = button(section, "打开原站登录")
    expect(url).to_have_value(LOGIN)
    url.fill(LOGIN + "?other=1")
    expect(start).to_be_disabled()
    url.fill(LOGIN)
    with page.expect_response(SITES + "/start") as created:
        url.press("Enter")
    assert set(created.value.request.post_data_json) == {"url", "operation_id"}
    expect(section).to_contain_text("等待原站登录")
    expect(url).to_be_disabled()
    # Returning from the original login window remounts the modeling page.
    page.reload()
    expect(section).to_contain_text("等待原站登录")
    signed_in.set()
    result = section.get_by_role("region", name="扫描结果")
    expect(result).to_contain_text("产品指纹")
    expect(result).to_contain_text("接口覆盖范围未知")
    expect(result).to_contain_text("工单编号")
    expect(result).to_contain_text("候选关系 · 1 条")
    result.get_by_role("button", name="会话 · 详情").click()
    expect(result).to_contain_text("会话时长")
    expect(result).to_contain_text("数值")
    expect(section).to_contain_text("仅复用结构摘要与字段类型")
    fits(page)
    save = button(section, "确认保存草稿")
    with page.expect_response(SITES + "/jobs/*/save") as receipt:
        save.click()
    assert receipt.value.request.post_data_json["base_revision"] == 0
    expect(section).to_contain_text("已保存个人草稿 · v1")
    expect(save).to_have_count(0)
    page.reload()
    expect(section).to_contain_text("已保存个人草稿 · v1")
    observations[0]["fields"][1] = {"label": "归属团队", "type": "text"}
    start.click()
    expect(result).to_contain_text("结构有差异")
    expect(result).to_contain_text("新增 1 项")
    expect(result).to_contain_text("本次未见 1 项")
    expect(result).to_contain_text("归属团队")
    expect(result).to_contain_text("处理进度")
    expect(section).to_contain_text("将替换个人草稿 v1")
    fits(page)
    page.get_by_label("切换租户", exact=True).select_option("hl")
    enterprise = open_enterprise(page)
    expect(enterprise).not_to_contain_text("工单编号")
    expect(section).to_have_count(0)


def test_stop_scan_and_block_partial_save(logged_page, source):
    signed_in, observations = source
    page = logged_page(width=390)
    section = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    start = button(section, "打开原站登录")
    start.click()
    expect(section).to_contain_text("等待原站登录")
    button(section, "停止扫描").click()
    expect(section.get_by_role("status")).to_contain_text("已停止扫描")
    expect(start).to_be_enabled()
    observations.pop()
    signed_in.set()
    page.reload()
    start.click()
    expect(section).to_contain_text("仅供预览")
    expect(section).to_contain_text("未读取 会话")
    expect(button(section, "确认保存草稿")).to_have_count(0)
    fits(page)


def test_save_requires_matching_readback_and_recovers_without_reposting(
    logged_page, source
):
    source[0].set()
    page = logged_page()
    section = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    button(section, "打开原站登录").click()
    save = button(section, "确认保存草稿")
    expect(save).to_be_visible()
    writes = []
    page.on("request", lambda r: writes.append(r.url) if r.method == "POST" else None)

    def changed(route):
        reply = route.fetch()
        data = reply.json()
        data["sites"][0]["saved"]["report"]["fingerprint"] = "f" * 16
        route.fulfill(response=reply, json=data)

    page.route(SITES, changed, times=1)
    save.click()
    expect(section.get_by_role("alert")).to_contain_text("保存结果待核对")
    expect(section).not_to_contain_text("已保存个人草稿")
    expect(section.get_by_role("region", name="扫描结果")).to_have_count(0)
    button(section, "重新核对扫描").click()
    expect(section).to_contain_text("已保存个人草稿 · v1")
    assert len(writes) == 1 and writes[0].endswith("/save")


def test_connection_instructions_without_approved_sites(logged_page, monkeypatch):
    monkeypatch.delenv("FDG_BROWSER_SITES_FILE", raising=False)
    page = logged_page(width=320)
    section = open_enterprise(page)
    section.get_by_text("原站只读扫描 · 尚未登记网址").click()
    expect(section.get_by_label("目标系统网址")).to_be_disabled()
    expect(section).to_contain_text("manual/site-scan.md")
    expect(button(section, "打开原站登录")).to_have_count(0)
    fits(page)


def test_workspace_remount_keeps_target_but_rereads_registered_url(logged_page, source):
    page = logged_page(width=320)
    address = "https://desk.example.invalid/v1"

    def catalog(route):
        reply = route.fetch()
        data = reply.json()
        data["sites"].append(
            dict(
                data["sites"][0],
                target="second",
                name="第二实例",
                url=address,
            )
        )
        route.fulfill(response=reply, json=data)

    page.route(SITES, catalog)
    section = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    picker = section.get_by_label("已登记的系统")
    # Both installations declare /cases and /calls/{id} on one origin.
    expect(picker.locator("option")).to_have_count(2)
    url = section.get_by_label("目标系统网址")
    for ambiguous in ("https://desk.example.invalid/cases", DETAIL):
        url.fill(ambiguous)
        expect(button(section, "打开原站登录")).to_be_disabled()
    picker.select_option(address)
    expect(url).to_have_value(address)
    address = "https://desk.example.invalid/v2"
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    expect(url).to_have_value(address)
    expect(section).to_contain_text("第二实例")
    fits(page)


def _register_contract(tmp_path, document):
    config = tmp_path / "sites.json"
    sites = json.loads(config.read_text(encoding="utf-8"))
    sites[0]["openapi_file"] = "customer-service.json"
    config.write_text(json.dumps(sites), encoding="utf-8")
    (tmp_path / "customer-service.json").write_text(
        json.dumps(document), encoding="utf-8"
    )


def _contract():
    def body(schema):
        return {"content": {"application/json": {"schema": schema}}}

    case = {"$ref": "#/components/schemas/Case"}
    return {
        "openapi": "3.0.3",
        "paths": {
            "/v1/cases": {
                "get": {
                    "operationId": "listCases",
                    "responses": {"200": body({"type": "array", "items": case})},
                },
                "post": {
                    "operationId": "createCases",
                    "x-fdg-pages": ["/cases"],
                    "parameters": [
                        {"in": "query", "name": "dryRun", "schema": {"type": "boolean"}}
                    ],
                    "requestBody": body(
                        {
                            "type": "object",
                            "properties": {"cases": {"type": "array", "items": case}},
                        }
                    ),
                    "responses": {
                        "201": body(case),
                        "422": body({"$ref": "#/components/schemas/Problem"}),
                    },
                },
            },
        },
        "components": {
            "schemas": {
                "Case": {
                    "type": "object",
                    "required": ["id"],
                    "properties": {
                        "id": {
                            "type": "string",
                            "format": "uuid",
                            "example": "DO-NOT-STORE",
                        }
                    },
                },
                "Problem": {
                    "type": "object",
                    "properties": {"reason": {"type": "string", "nullable": True}},
                },
            }
        },
    }


@pytest.mark.parametrize("width", [320, 1440])
def test_business_url_and_local_contract_inspection(
    logged_page, source, tmp_path, width
):
    _register_contract(tmp_path, _contract())
    page = logged_page(width=width)
    calls = []
    page.on("request", lambda r: calls.append(r.url) if "/v1/cases" in r.url else None)
    scan = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    url = scan.get_by_label("目标系统网址")
    start = button(scan, "打开原站登录")
    scan.get_by_label("已登记的系统").select_option(
        "https://desk.example.invalid/cases"
    )
    expect(url).to_have_value("https://desk.example.invalid/cases")
    scan.get_by_text("本次会读取什么").click()
    expect(scan).to_contain_text("从本地 OpenAPI 清单读取")
    expect(scan).to_contain_text("/calls/{id}")
    fits(page)
    url.fill(DETAIL + "?other=1")
    expect(start).to_be_disabled()
    url.fill(DETAIL)
    with page.expect_request(SITES + "/start") as submitted:
        start.click()
    assert submitted.value.post_data_json["url"] == DETAIL
    expect(url).to_have_value(LOGIN)
    source[0].set()
    inventory = scan.get_by_role("region", name="业务接口与数据结构")
    expect(inventory).to_contain_text("已建模 2 / 2 个声明接口")
    expect(scan).not_to_contain_text("C-2071")
    expect(inventory).not_to_contain_text("DO-NOT-STORE")
    search = inventory.get_by_role("searchbox", name="查找接口")
    search.fill("notPresent")
    expect(inventory).to_contain_text("没有匹配的接口")
    search.fill("post /v1/ createCases")
    operation = inventory.get_by_role("region", name="接口详情")
    expect(operation).to_contain_text("工单 · 列表 · /cases")
    for label in (
        "query.dryRun",
        "请求体",
        "$.cases[].id",
        "string · uuid",
        "必填 · 不可空",
        "成功响应 201",
        "失败响应 422",
        "可选 · 可空",
    ):
        expect(operation).to_contain_text(label)
    button(operation, "Problem").click()
    expect(inventory.get_by_label("选择数据对象")).to_have_value("Problem")
    expect(inventory.get_by_role("region", name="数据对象")).to_contain_text("$.reason")
    fits(page)
    search.fill("")
    inventory.get_by_role("button", name="listCases").click()
    expect(operation).to_contain_text("成功响应 200")
    expect(operation).not_to_contain_text("失败响应 422")
    button(scan, "确认保存草稿").click()
    expect(scan).to_contain_text("已保存个人草稿 · v1")
    page.reload()
    expect(inventory).to_contain_text("已建模 2 / 2 个声明接口")
    assert not calls


def test_incomplete_contract_does_not_claim_full_coverage(
    logged_page, source, tmp_path
):
    doc = _contract()
    doc["paths"]["/v1/cases"]["post"].pop("responses")
    _register_contract(tmp_path, doc)
    source[0].set()
    page = logged_page(width=390)
    scan = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    button(scan, "打开原站登录").click()
    expect(scan).to_contain_text("已建模 1 / 2 个声明接口")
    scan.get_by_role("searchbox", name="查找接口").fill("POST")
    expect(scan).to_contain_text("该接口仍有缺口")
    expect(button(scan, "确认保存草稿")).to_have_count(0)


def test_invalid_file_reports_unknown_instead_of_zero_coverage(
    logged_page, source, tmp_path
):
    _register_contract(tmp_path, {"invalid": "DO-NOT-STORE"})
    source[0].set()
    page = logged_page(width=320)
    scan = open_enterprise(page).get_by_role("region", name="原站只读扫描")
    button(scan, "打开原站登录").click()
    inventory = scan.get_by_role("region", name="业务接口与数据结构")
    expect(inventory).to_contain_text("接口覆盖范围未知")
    expect(inventory).to_contain_text("接口清单缺口")
    expect(inventory).not_to_contain_text("DO-NOT-STORE")
    expect(button(scan, "确认保存草稿")).to_have_count(0)
    fits(page)
