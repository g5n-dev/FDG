"""Exercise the native modeling client with synthetic, session-scoped site responses."""

import json
from copy import deepcopy

import pytest
from playwright.sync_api import expect

from fdg import site_browser
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go

URL = "https://desk.example.invalid/login"
ENDPOINT = "/api/capabilities/site-scan"
REPORT = {
    "product": "服务台",
    "version": "2.1",
    "match": "partial",
    "basis": "template",
    "fingerprint": "a1" * 8,
    "model_version": "b2" * 8,
    "pages": [
        {
            "name": "客服",
            "kind": "list",
            "path": "/support",
            "fields": [{"label": "工单编号", "type": "text"}],
        },
        {
            "name": "工单",
            "kind": "detail",
            "path": "/tickets/{id}",
            "fields": [
                {"label": "工单编号", "type": "unknown", "suggestion": "text"},
                {"label": "创建日期", "type": "date"},
            ],
        },
    ],
    "candidates": [{"source": "客服", "target": "工单", "field": "工单编号"}],
    "gaps": [],
    "diff": {
        "reused": 3,
        "added": ["工单 · 详情 · 创建日期"],
        "missing": [],
        "changed": ["工单 · 详情 · 工单编号"],
    },
}


def fixture_site():
    return {
        "name": "服务台 · 华东",
        "target": "booking",
        "url": URL,
        "product": "服务台",
        "version": "2.1",
        "shared": True,
        "pages": 2,
        "job": None,
        "saved": None,
    }


def job(status):
    return {
        "id": "scan_1",
        "tenant": "jc",
        "target": "booking",
        "status": status,
        "message": "请在原站登录" if status == "login" else "",
        "count": 2 if status == "ready" else 0,
        "report": deepcopy(REPORT) if status == "ready" else None,
        "base_revision": 0,
    }


def open_scan(page, fdg_url, site, fail_readback=False):
    view = page.request.get(fdg_url + "/api/session").json()["view"]
    writes = []

    def deliver(route):
        nonlocal fail_readback
        request = route.request
        path = request.url.split(ENDPOINT, 1)[1]
        if request.method == "POST":
            writes.append((path, request.post_data_json))
        if path == "":
            if fail_readback and site["saved"]:
                fail_readback = False
                return route.fulfill(status=503, json={"detail": "回读中断"})
            result = {"tenant": "jc", "sites": [site]}
        elif path == "/start":
            result = site["job"] = job("login")
        elif path == "/jobs/scan_1":
            result = site["job"] = job("ready")
        elif path == "/jobs/scan_1/stop":
            result = site["job"] = job("stopped")
        elif path == "/jobs/scan_1/save":
            result = site["saved"] = {
                "revision": 1,
                "report": deepcopy(site["job"]["report"]),
                "created_at": "2026-12-21T12:00:00+00:00",
            }
        else:
            raise AssertionError(path)
        route.fulfill(json=result, headers={"X-FDG-View": view})

    page.route("**" + ENDPOINT + "**", deliver)
    go(page, fdg_url, "modeling", "业务建模")
    return page.get_by_role("region", name="原站只读扫描"), writes


@pytest.mark.parametrize("width", [320, 1440])
def test_native_site_scan_login_to_verified_personal_model(logged_page, fdg_url, width):
    page = logged_page(width=width)
    box, writes = open_scan(page, fdg_url, fixture_site(), fail_readback=width == 320)
    url = box.get_by_label("目标系统网址")
    start = button(box, "打开原站登录")
    expect(url).to_have_value(URL)
    url.fill("https://elsewhere.example.invalid")
    expect(start).to_be_disabled()
    assert not writes
    url.fill(URL)
    start.click()
    expect(box).to_contain_text("等待原站登录")
    expect(start).to_be_disabled()
    expect(url).to_be_disabled()
    report = box.get_by_role("region", name="扫描结果")
    expect(report).to_contain_text(REPORT["fingerprint"])
    expect(report).to_contain_text("工单 · 详情 · 创建日期")
    expect(report).to_contain_text("/tickets/{id}")
    expect(report).to_contain_text("客服 ↔ 工单")
    expect(report).to_contain_text("建议文本")
    fits(page)
    button(box, "确认保存草稿").click()
    if width == 320:
        expect(box).to_contain_text("保存结果待核对")
        expect(box).not_to_contain_text("已保存个人草稿")
        button(box, "重新核对扫描").click()
    expect(box).to_contain_text("已保存个人草稿 · v1")
    page.reload()
    expect(box).to_contain_text("已保存个人草稿 · v1")
    assert [item[0] for item in writes] == ["/start", "/jobs/scan_1/save"]
    assert writes[0][1]["url"] == URL and writes[0][1]["operation_id"]
    assert writes[1][1] == {
        "base_revision": 0,
        "model_version": REPORT["model_version"],
    }
    fits(page)


def test_native_site_scan_resumes_login_and_stops(logged_page, fdg_url):
    page = logged_page()
    site = fixture_site()
    site["job"] = job("login")
    box, writes = open_scan(page, fdg_url, site)
    button(box, "停止扫描").click()
    expect(box).to_contain_text("已停止扫描")
    expect(button(box, "打开原站登录")).to_be_enabled()
    assert writes == [("/jobs/scan_1/stop", {})]
    page.get_by_label("切换租户").select_option("hl")
    expect(page.locator("main h1")).to_have_text("FDE 大盘")
    go(page, fdg_url, "modeling", "业务建模")
    expect(box).to_have_count(0)


def test_native_site_scan_missing_pages_or_mixed_job(logged_page, fdg_url):
    page = logged_page(width=320)
    site = fixture_site()
    site["job"] = job("ready")
    site["job"]["tenant"] = "hl"
    box, writes = open_scan(page, fdg_url, site)
    expect(box.get_by_role("alert")).to_contain_text("工作区或目标系统不一致")
    expect(box).not_to_contain_text("创建日期")
    site["job"]["tenant"] = "jc"
    site["job"]["report"]["candidates"][0]["source"] = "未知对象"
    button(box, "重新核对扫描").click()
    expect(box.get_by_role("alert")).to_contain_text("工作区或目标系统不一致")
    site["job"]["report"]["candidates"] = []
    site["job"]["report"]["gaps"] = ["工单详情读取不完整"]
    button(box, "重新核对扫描").click()
    expect(box).to_contain_text("工单详情读取不完整")
    expect(button(box, "确认保存草稿")).to_have_count(0)
    assert not writes


def test_native_site_scan_real_draft_and_simulated_directory_are_separate(
    logged_page, fdg_url, tmp_path, monkeypatch
):
    manifest = tmp_path / "sites.json"
    site = {
        "tenant": "jc",
        "target": "booking",
        "url": URL,
        "product": "合成服务台",
        "version": "1",
        "ready": "[data-workspace=jc]",
        "openapi_file": "tickets.json",
        "pages": [{"name": "工单", "kind": "list", "path": "/tickets"}],
    }
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            """INSERT INTO targets VALUES(
                'jc','aux','其他服务台','business','full','{}','2026-12-21')"""
        )
    first = dict(site, target="aux", url=URL + "/")
    contract = {
        "openapi": "3.0.3",
        "paths": {
            "/api/tickets": {
                "get": {
                    "x-fdg-pages": ["/tickets"],
                    "responses": {"204": {"description": "响应无正文"}},
                }
            }
        },
    }
    (tmp_path / "tickets.json").write_text(json.dumps(contract), encoding="utf-8")
    manifest.write_text(json.dumps([first, site]), encoding="utf-8")
    monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(manifest))

    def observe(grant, progress, cancelled):
        assert grant.target == "booking" and not cancelled()
        progress("scanning", 1)
        return {
            "pages": [
                {"path": "/tickets", "fields": [{"label": "归属组", "type": "text"}]}
            ],
            "gaps": [],
        }

    monkeypatch.setattr(site_browser, "scan", observe)
    page = logged_page(width=320)
    go(page, fdg_url, "modeling", "业务建模")
    box = page.get_by_role("region", name="原站只读扫描")
    picker = box.get_by_label("已登记的系统")
    box.get_by_label("目标系统网址").fill("https://desk.example.invalid/tickets")
    expect(button(box, "打开原站登录")).to_be_disabled()
    picker.select_option(URL)
    expect(box.get_by_label("目标系统网址")).to_have_value(URL)
    button(box, "打开原站登录").click()
    expect(box).to_contain_text("归属组")
    expect(box).to_contain_text("成功响应")
    expect(box).to_contain_text("204")
    expect(box).to_contain_text("页面线索 · /tickets（工单 · 列表）")
    button(box, "确认保存草稿").click()
    expect(box).to_contain_text("已保存个人草稿 · v1")
    page.get_by_label("模拟授权范围").select_option("partial")
    button(page, "模拟授权并发现系统").click()
    preview = page.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("部分目录")
    expect(preview).not_to_contain_text("归属组")
    expect(box).to_contain_text("归属组")
    picker.select_option(URL + "/")
    expect(box).not_to_contain_text("归属组")
    fits(page)


def test_native_site_approved_entry_preserves_login_address(logged_page, fdg_url):
    page = logged_page(width=320)
    site = fixture_site()
    site["entries"] = ["https://desk.example.invalid/support"]
    site["entry_patterns"] = ["https://desk.example.invalid/tickets/{id}"]
    box, writes = open_scan(page, fdg_url, site)
    url = box.get_by_label("目标系统网址")
    start = button(box, "打开原站登录")
    for suffix in ["abc", "5/notes", "7?x=1", "8#other", "%39"]:
        url.fill("https://desk.example.invalid/tickets/" + suffix)
        expect(start).to_be_disabled()
    url.fill(site["entries"][0])
    expect(start).to_be_enabled()
    detail = "https://desk.example.invalid/tickets/T-123"
    url.fill(detail)
    start.click()
    expect(box).to_contain_text("接口覆盖范围未知")
    assert writes[0][1]["url"] == detail
    expect(url).to_have_value(URL)
    expect(box).not_to_contain_text("T-123")
    fits(page)


def contract_site():
    site = fixture_site()
    site["job"] = job("ready")
    site["has_contract"] = True
    field = {
        "path": "$.items[].caseId",
        "type": "string|integer",
        "required": True,
        "nullable": False,
        "ref": "",
        "format": "",
    }
    shape = {"name": "Ticket", "status": "", "media": "", "fields": [field]}
    op = {
        "method": "GET",
        "path": "/api/tickets",
        "operation_id": "listTickets",
        "parameters": [dict(field, path="query.page", type="integer")],
        "request": [],
        "responses": [dict(shape, status="200", media="application/json")],
        "pages": ["/support"],
        "gaps": [],
    }
    create = dict(
        op,
        method="POST",
        operation_id="createTicket",
        pages=[],
        parameters=[],
        request=[dict(shape, media="application/json")],
        responses=[
            dict(shape, status="201", media="application/json"),
            dict(
                shape, status="4XX", fields=[dict(field, path="$.code", type="oneOf")]
            ),
        ],
    )
    site["job"]["report"]["contracts"] = {
        "operations": [op, create],
        "objects": [shape],
        "declared": 2,
        "modeled": 2,
        "gaps": [],
    }
    return site


@pytest.mark.parametrize("width", [320, 1440])
def test_native_site_browse_contract_without_invoking_operations(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    requests = []
    page.on(
        "request", lambda r: requests.append(r.url) if "/api/tickets" in r.url else None
    )
    box, writes = open_scan(page, fdg_url, contract_site())
    box.get_by_text("本次会读取什么").click()
    expect(box).to_contain_text("从本地 OpenAPI 清单读取")
    region = box.get_by_role("region", name="业务接口与数据结构")
    expect(region).to_contain_text("已建模 2 / 2 个声明接口")
    detail = region.get_by_role("region", name="接口详情")
    expect(detail).to_contain_text("GET /api/tickets")
    expect(detail).to_contain_text("query.page")
    expect(detail).to_contain_text("页面线索 · /support")
    expect(detail).to_contain_text("$.items[].caseId")
    picker = region.get_by_label("已登记接口")
    picker.select_option(index=1)
    expect(detail).to_contain_text("请求体")
    expect(detail).to_contain_text("失败响应")
    expect(detail).to_contain_text("4XX")
    expect(detail).to_contain_text("oneOf")
    expect(detail).not_to_contain_text("query.page")
    search = region.get_by_label("查找接口")
    search.fill("absent")
    expect(detail).to_contain_text("没有匹配的接口")
    search.fill("GET listTickets")
    expect(detail).to_contain_text("GET /api/tickets")
    button(region, "Ticket").click()
    expect(region.get_by_label("选择数据对象")).to_be_focused()
    expect(region.locator("[data-object]")).to_contain_text("string|integer")
    fits(page)
    button(box, "确认保存草稿").click()
    expect(box).to_contain_text("已保存个人草稿 · v1")
    expect(detail).to_contain_text("query.page")
    assert not requests and len(writes) == 1 and writes[0][0].endswith("/save")


def test_native_site_reject_mixed_contract_and_report_gaps(logged_page, fdg_url):
    page = logged_page(width=320)
    site = contract_site()
    report = site["job"]["report"]
    contracts = report["contracts"]
    op = contracts["operations"][0]
    op["pages"] = ["/unknown"]
    box, writes = open_scan(page, fdg_url, site)
    expect(box.get_by_role("alert")).to_contain_text("工作区或目标系统不一致")
    expect(box).not_to_contain_text("Ticket")
    op.update(pages=["/support"], gaps=["缺少请求结构"])
    report["gaps"] = ["部分接口未完成建模"]
    button(box, "重新核对扫描").click()
    expect(box.get_by_role("alert")).to_contain_text("工作区或目标系统不一致")
    contracts["modeled"] = 1
    button(box, "重新核对扫描").click()
    expect(box).to_contain_text("已建模 1 / 2 个声明接口")
    expect(box).to_contain_text("缺少请求结构")
    expect(button(box, "确认保存草稿")).to_have_count(0)
    assert not writes
