"""Real disposable browsers, loopback-only business pages, no live accounts."""

import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import Mock

import pytest

from fdg.site_browser import ScanError, scan
from fdg.site_contract import Site


@pytest.fixture()
def portal():
    pages = {}
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_GET(self):
            seen.append((self.command, self.path))
            payload = pages.get(self.path, 404)
            if callable(payload):
                payload = payload()
            if isinstance(payload, int):
                self.send_response(payload)
                self.end_headers()
                return
            if isinstance(payload, tuple):
                self.send_response(302)
                self.send_header("Location", payload[0])
                self.end_headers()
                return
            data = payload.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_GET

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever, daemon=True)
    worker.start()
    try:
        yield f"http://127.0.0.1:{server.server_port}", pages, seen
    finally:
        server.shutdown()
        server.server_close()
        worker.join(2)


READY = '<span data-tenant="jc">云桥演练</span>'
LIST = {"path": "/tickets", "name": "工单", "kind": "list"}
DETAIL = {"path": "/tickets/{id}", "name": "工单", "kind": "detail"}


def grant(url, rules=None, **kwargs):
    return Site(
        tenant="jc",
        target="service",
        product="云桥",
        version="1",
        url=url + "/login",
        ready='[data-tenant="jc"]',
        pages=rules or [LIST, DETAIL],
        settle_ms=120,
        **kwargs,
    )


def test_sign_in_then_follow_only_visible_approved_reads(portal):
    origin, pages, seen = portal
    pages["/login"] = (
        READY
        + """
    <label>演练账号<input value="do-not-read"></label>
    <label>演练密码<input type="password"></label>
    <a href="/tickets/T-0099">不得在登录页打开</a>
    <script>setTimeout(()=> location.replace('/portal'), 250)</script>
    """
    )
    pages["/portal"] = (
        READY
        + """
    <a href="/tickets/T-0203" style="display:none">隐藏的详情</a>
    <a href="/tickets/T-0204" style="opacity:0">透明的详情</a>
    <a href="/tickets/T-0205" aria-hidden="true">不可见的详情</a>
    <a href="/tickets/T-0206" download>下载</a>
    <a href="/tickets/delete">删除</a>
    <a href="/tickets?export=1">导出</a>
    <svg><a href="/tickets/111"></a></svg>
    <a href="/other">其他</a>
    <a href="/tickets" onclick="fetch('/write',{method:'POST'})">查看工单</a>
    <a href="/tickets">重复菜单</a>
    """
    )
    pages["/tickets"] = (
        READY
        + """
    <table><thead><tr>
    <th><div><span>工单号</span></div></th><th>工单状态</th><th hidden>不可见</th>
    <th>工单状态</th><th>密码</th><th>13800138000</th>
    </tr></thead><tbody><tr><td>T-0201</td><td>处理中</td></tr></tbody></table>
    <a href="/tickets/T-0201">查看详情</a><a href="/tickets/T-0202">另一条</a>
    <script>
    fetch('/write', {method:'POST'}).catch(()=>{});
    fetch('/read').then(r=>r.text()).then(text=>{
      const label=document.createElement('label');
      label.textContent=text;
      document.body.appendChild(label);
    });
    </script>
    """
    )
    pages["/read"] = "所属业务"
    pages["/tickets/T-0201"] = (
        READY
        + """
    <dl><dt>会话号：</dt><dd>C-1042</dd></dl>
    <label>总额<input value="10420" type="number"></label>
    <label>提交日期<input type="date"></label>
    <label>类型<select><option>物流</option></select></label>
    <label>已复核<input type="checkbox"></label>
    <label>备注<textarea>不应采集</textarea></label>
    <label>演练令牌<input value="sensitive"></label>
    <label>账户<input autocomplete="username"></label>
    <label>订单编号<span>SO-42</span></label>
    <label>地址<span hidden>隐藏的说明</span><input type="hidden"></label>
    <a href="/tickets">回到列表</a>
    """
    )
    log = []
    report = scan(
        grant(origin, read_paths=["/read"]),
        lambda *p: log.append(p),
        lambda: False,
        headless=True,
    )
    assert log == [("login", 0), ("scanning", 0), ("scanning", 1), ("scanning", 2)]
    assert report == {
        "pages": [
            {
                "path": "/tickets",
                "fields": [
                    {"label": "工单号", "type": "unknown"},
                    {"label": "工单状态", "type": "unknown"},
                    {"label": "所属业务", "type": "unknown"},
                ],
            },
            {
                "path": "/tickets/{id}",
                "fields": [
                    {"label": "会话号", "type": "unknown"},
                    {"label": "总额", "type": "number"},
                    {"label": "提交日期", "type": "date"},
                    {"label": "类型", "type": "enum"},
                    {"label": "已复核", "type": "boolean"},
                    {"label": "备注", "type": "text"},
                ],
            },
        ],
        "gaps": [],
    }
    assert [(m, p) for m, p in seen if p != "/favicon.ico"] == [
        ("GET", "/login"),
        ("GET", "/portal"),
        ("GET", "/tickets"),
        ("GET", "/read"),
        ("GET", "/tickets/T-0201"),
    ]


def test_hash_navigation_and_unapproved_api(portal):
    origin, pages, seen = portal
    pages["/login"] = (
        READY
        + """
    <a href="#/tickets">工单</a>
    <script>
    onhashchange=()=>{
      fetch('/unknown').catch(()=>{});
      setTimeout(()=>document.body.insertAdjacentHTML('beforeend',
        '<div role="columnheader">合同号</div>'),30);
    }
    </script>
    """
    )
    path = "/login#/tickets"
    report = scan(
        grant(origin, [{**LIST, "path": path}]),
        lambda *_: None,
        lambda: False,
        headless=True,
    )
    assert report["pages"] == [
        {"path": path, "fields": [{"label": "合同号", "type": "unknown"}]}
    ]
    assert report["gaps"]
    assert ("GET", "/unknown") not in seen


def test_no_following_redirects_or_using_metadata_from_failed_pages(portal):
    origin, pages, seen = portal
    pages["/login"] = READY + '<a href="/tickets">工单</a><a href="/tickets/1">详情</a>'
    pages["/tickets"] = ("/action",)
    pages["/tickets/1"] = 500
    report = scan(grant(origin), lambda *_: None, lambda: False, headless=True)
    assert report["pages"] == [] and report["gaps"]
    assert ("GET", "/action") not in seen


def test_cancel_during_collection(portal):
    origin, pages, seen = portal
    pages["/login"] = READY + '<a href="/tickets">工单</a>'
    log = []
    with pytest.raises(ScanError, match="停止"):
        scan(
            grant(origin),
            lambda *p: log.append(p),
            lambda: ("scanning", 0) in log,
            headless=True,
        )
    assert ("GET", "/tickets") not in seen


def test_incorrect_tenant_never_grants_access(portal):
    origin, pages, seen = portal
    pages["/login"] = '<span data-tenant="other">其他</span><a href="/tickets">工单</a>'
    with pytest.raises(ScanError, match="等待登录超时"):
        scan(
            grant(origin, timeout_seconds=1),
            lambda *_: None,
            lambda: False,
            headless=True,
        )
    assert ("GET", "/tickets") not in seen


def test_expired_login_discards_partial_results(portal):
    origin, pages, _ = portal
    pages["/login"] = READY + '<a href="/tickets">工单</a>'
    pages["/tickets"] = 401
    with pytest.raises(ScanError, match="登录已失效"):
        scan(grant(origin), lambda *_: None, lambda: False, headless=True)


def test_sso_only_collects_after_return_to_configured_site(portal):
    origin, pages, _ = portal
    idp = origin.replace("127.0.0.1", "localhost")
    pages["/login"] = (idp + "/sso",)
    pages["/sso"] = (
        READY
        + f"""
        <label>身份页字段</label>
        <script>setTimeout(() => location.replace('{origin}/tickets'), 350)</script>
    """
    )
    pages["/tickets"] = READY + "<dl><dt>合同编号</dt><dd>样例值</dd></dl>"
    report = scan(
        grant(origin, [LIST], login_origins=[idp]),
        lambda *_: None,
        lambda: False,
        headless=True,
    )
    assert report["pages"] == [
        {"path": "/tickets", "fields": [{"label": "合同编号", "type": "unknown"}]}
    ]
    pages["/sso"] = READY
    with pytest.raises(ScanError, match="未配置的站点"):
        scan(grant(origin), lambda *_: None, lambda: False, headless=True)


def test_late_response_does_not_log_detail_id(portal, capfd, monkeypatch):
    origin, pages, seen = portal
    monkeypatch.setattr("fdg.site_browser._PAGE_MS", 600)
    detail = "/tickets/T-082632"
    pages["/login"] = READY + f'<a href="{detail}">详情</a>'

    def slow():
        time.sleep(1.0)
        return 204

    pages[detail] = slow
    report = scan(grant(origin), lambda *_: None, lambda: False, headless=True)
    assert ("GET", detail) in seen
    assert not report["pages"] and report["gaps"]
    assert detail not in str(report) + str(capfd.readouterr())


def test_missing_optional_runtime(monkeypatch):
    monkeypatch.setitem(sys.modules, "playwright.sync_api", None)
    with pytest.raises(ScanError, match="playwright install chromium"):
        scan(grant("http://127.0.0.1:18000"), lambda *_: None, lambda: False)


def test_replaced_callback_document_is_never_replayed():
    # A callback may finish or another tab may change the workspace precisely
    # between observing the marker and the first ready check of the scan.
    from playwright.sync_api import Error

    from fdg.site_browser import _collect, _login

    site = grant("http://127.0.0.1:18000")
    context, tab = Mock(), Mock()
    context.new_page.return_value = tab
    context.pages = [tab]
    tab.url = site.origin + "/auth/return?code=synthetic"
    tab.evaluate.side_effect = [Error("document replaced"), True]
    assert _login(context, site, lambda: False) is tab
    tab.goto.assert_called_once()
    tab.goto.reset_mock()

    def switch(_state, _count):
        tab.url = site.origin + "/another-workspace"

    with pytest.raises(ScanError, match="工作区"):
        _collect(site, tab, switch, lambda: False)
    tab.goto.assert_not_called()
    assert tab.evaluate.call_count == 2


@pytest.mark.parametrize("response", [None, 302, 403])
def test_approved_data_reads_never_follow_redirects_or_forward_failed_responses(
    response,
):
    from playwright.sync_api import Error

    from fdg.site_browser import _Reads

    site = grant("http://127.0.0.1:18000", read_paths=["/read"])
    reads = _Reads(site, Mock())
    route = Mock()
    route.request.url = site.origin + "/read"
    route.request.method = "GET"
    route.request.resource_type = "fetch"
    route.request.is_navigation_request.return_value = False
    if response is None:
        route.fetch.side_effect = Error("temporary network error")
    else:
        route.fetch.return_value.status = response
        route.fetch.return_value.ok = False
    reads(route)
    assert route.fetch.call_args.kwargs["max_redirects"] == 0
    route.abort.assert_called_once()
    route.fulfill.assert_not_called()
    assert reads.incomplete
    assert reads.expired == (response == 403)


def test_visible_menu_inference_and_ready_after_async_data(portal):
    from fdg.site_model import build_report

    origin, pages, _ = portal
    pages["/login"] = READY + '<nav><a href="/cases">工单中心</a></nav>'
    pages["/cases"] = (
        READY
        + """
        <a href="/cases/123">私人记录名称</a>
        <script>setTimeout(()=>document.body.insertAdjacentHTML('beforeend',
         '<table><thead><tr><th>业务编号</th></tr></thead></table>'),350)</script>"""
    )
    pages["/cases/123"] = READY + "<dl><dt>处理人</dt><dd>不读内容</dd></dl>"
    site = grant(origin, [{"path": "/cases", "wait_for": "th"}, "/cases/{id}"])
    observed = scan(site, lambda *_: None, lambda: False, headless=True)
    model = build_report(site, observed, "one")
    assert not model["gaps"]
    assert [(p["name"], p["kind"]) for p in model["pages"]] == [
        ("工单中心", "list"),
        ("工单中心", "detail"),
    ]
    assert "私人记录" not in str(model) and "不读内容" not in str(model)


@pytest.mark.parametrize("landing", ["/tickets/T-84", "/tickets/T-98", "/home"])
def test_business_url_is_resumed_exactly_once_after_original_login(portal, landing):
    origin, pages, seen = portal
    detail = "/tickets/T-84"
    pages[detail] = lambda: (
        ("/login",)
        if seen.count(("GET", detail)) == 1
        else READY + "<dl><dt>原工单字段</dt><dd>样例值</dd></dl>"
    )
    pages["/login"] = (
        f"<label>登录页字段</label><script>setTimeout(()=>location.replace('{landing}'),180)</script>"
    )
    pages["/tickets/T-98"] = READY + "<dl><dt>另一张工单</dt></dl>"
    pages["/home"] = READY + '<a href="/tickets/T-98">最近查看</a>'
    site = grant(origin, [DETAIL]).model_copy(update={"url": origin + detail})
    result = scan(site, lambda *_: None, lambda: False, headless=True)
    assert result == {
        "pages": [
            {
                "path": "/tickets/{id}",
                "fields": [{"label": "原工单字段", "type": "unknown"}],
            }
        ],
        "gaps": [],
    }
    assert seen.count(("GET", detail)) == 2 and seen.count(("GET", "/login")) == 1
    assert seen.count(("GET", "/tickets/T-98")) == int(landing == "/tickets/T-98")
