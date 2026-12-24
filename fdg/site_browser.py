"""Local, interactive sign-in followed by a bounded, read-only UI adapter.

No browser profile, page content, login material or concrete detail URL is
exported. Only the operator-selected entry and visible, allowed links can
be opened. Playwright is optional until a scan starts.
"""

from __future__ import annotations

import re
from collections import deque
from collections.abc import Callable
from contextlib import suppress
from time import monotonic
from typing import TYPE_CHECKING
from urllib.parse import urlsplit

from .site_contract import Site

if TYPE_CHECKING:
    from playwright.sync_api import BrowserContext, Page, Route


class ScanError(Exception):
    """Only fixed, safe messages may be shown to the workspace."""


_INSTALL = "无法启动本机浏览器。请运行 make setup 和 .venv/bin/python -m playwright install chromium，并确认本机有桌面环境。"
_SCOPE = "原站登录已失效或工作区已变化，已停止扫描。"
_PAGE_MS = 8000
_SCAN_SECONDS = 90

# Keep the login probe separate from the extractor. Never read a control value,
# body, row, option, user name, HTML fragment, document title or screenshot.
_VISIBLE = r"""
  const visible = el => !!el && el.checkVisibility({visibilityProperty:true, opacityProperty:true})
    && !el.closest('[hidden],[inert],[aria-hidden=true]')
    && [...el.getClientRects()].some(r => r.width && r.height);
  const authenticating = () => Array.from(document.querySelectorAll(
    'input[type=password],input[autocomplete~=one-time-code]')).some(visible);
"""
_READY = (
    r"""({origin, ready}) => {
  if (location.origin !== origin || document.readyState === 'loading') return false;
"""
    + _VISIBLE
    + r"""
  try {
    return visible(document.querySelector(ready)) && !authenticating();
  } catch {return null}
}"""
)

_STRUCTURE = (
    r"""({origin, ready, fields, menus}) => {
"""
    + _VISIBLE
    + r"""
  const marker = document.querySelector(ready);
  if (location.origin !== origin || !visible(marker) || authenticating()) return null;
  const links = new Set();
  const names = [];
  let kind = "other";
  const columns = new Map();
  let limited = false;
  for (const a of document.querySelectorAll('a[href]:not([download])')) {
    if (!(a instanceof HTMLAnchorElement) || !a.href.startsWith(origin + '/') ||
        a.search || (a.hash && !a.hash.startsWith('#/')) ||
        a.href.length > 512 || a.closest('[aria-disabled=true]') || !visible(a)) continue;
    if (links.size === 256) {limited = true;break}
    links.add(a.href);
    // Only static menu items pointing at expressly granted, non-detail routes.
    if (menus.includes(a.href) && a.closest('nav,[role=navigation],[role=menu],[role=menuitem]')) {
      const label = a.innerText.normalize('NFKC').trim();
      if (/^[\p{L}][\p{L} _-]{0,30}$/u.test(label)) names.push([a.href,label]);
    }
  }
  if (fields) {
    const types = {checkbox:'boolean', radio:'enum', 'select-one':'enum', 'select-multiple':'enum',
      number:'number',range:'number',date:'date',time:'date',month:'date',week:'date',
      'datetime-local':'date',text:'text',textarea:'text',search:'text'};
    const headers = 'thead th,th[scope=col],tr:first-child:not(:has(td)) > th:not([scope])';
    for (const el of document.querySelectorAll(headers + ',[role=columnheader],dl dt,label')) {
      if (!visible(el)) continue;
      const control = el.control || (el.htmlFor && document.getElementById(el.htmlFor));
      if (el.querySelector('input[type=hidden]')) continue;
      if (control && (!visible(control) || !Object.hasOwn(types,control.type) ||
          /password|username|one-time-code|cc-/i.test(control.autocomplete))) continue;
      // A label may wrap controls or current selections. Only keep static text.
      const pieces = [];
      const collect = node => {
        for (const child of node.childNodes) {
          if (child.nodeType === Node.TEXT_NODE) {
            const text = child.data.trim().replace(/^[* ]+|[ *:：]+$/g,'');
            if (text) pieces.push(text);
          }
          else if (child.nodeType === Node.ELEMENT_NODE &&
              child.matches('span,strong,b,em,small,div,button') && visible(child)) collect(child);
        }
      };
      collect(el);
      if (pieces.length !== 1) continue;
      const label = pieces[0].normalize('NFKC').replace(/\s+/g,' ').trim();
      if (!/^[\p{L}][\p{L}\p{N} _()/-]{0,47}$/u.test(label) ||
          /\d{3}|[A-Za-z0-9]{30}|密码|验证码|密钥|口令|令牌|授权码|通行码|动态码|password|passwd|secret|token|cookie|captcha|authorization|api[ _-]?key|\botp\b/i.test(label)) continue;
      if (el.matches(headers + ',[role=columnheader]')) kind='list';
      else if (kind!=='list' && el.matches('dl dt')) kind='detail';
      if (!columns.has(label) && columns.size === 80) {limited = true;break}
      if (!columns.has(label) || control) columns.set(label,control ? types[control.type] : 'unknown');
    }
  }
  return {links:[...links], names, kind, fields:Array.from(columns, ([label,type]) => ({label,type})), limited};
}"""
)


def _origin(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}"


def _check(cancelled):
    if cancelled():
        raise ScanError("已停止扫描。")


def _wait(page: Page, ms: int, cancelled):
    while ms > 0:
        _check(cancelled)
        page.wait_for_timeout(min(ms, 150))
        ms -= 150
    _check(cancelled)


def _login(context: BrowserContext, site: Site, cancelled) -> Page:
    from playwright.sync_api import Error

    _check(cancelled)
    allowed = {site.origin, *site.login_origins}
    page = context.new_page()
    deadline = monotonic() + site.timeout_seconds
    page.goto(
        site.url, wait_until="commit", timeout=min(site.timeout_seconds * 1000, 15000)
    )
    while monotonic() < deadline:
        _check(cancelled)
        tabs = context.pages
        if not tabs:
            raise ScanError("登录窗口已关闭。")
        for tab in tabs:
            if tab.url == "about:blank":
                continue
            origin = _origin(tab.url)
            if origin not in allowed:
                raise ScanError("登录跳转到未配置的站点，请管理员核对登录来源。")
            if origin == site.origin:
                try:
                    ready = tab.evaluate(
                        _READY, {"origin": site.origin, "ready": site.ready}
                    )
                except Error:
                    # The original document can be replaced during SSO.
                    continue
                if ready is None:
                    raise ScanError("登录完成标记无效，请管理员核对配置。")
                if ready:
                    return tab
        with suppress(Error):
            tabs[0].wait_for_timeout(150)
    raise ScanError("等待登录超时，请核对已登录的企业和登录完成标记。")


class _Reads:
    """Deny writes and unapproved navigation once the user has signed in."""

    def __init__(self, site: Site, page: Page):
        self.site = site
        self.page = page
        self.document = ""
        self.expired = False
        self.incomplete = False
        self.pending = 0

    def __call__(self, route: Route):
        from playwright.sync_api import Error

        self.pending += 1
        try:
            self._handle(route)
        except Error:
            # Network errors in an asynchronous route must never leak the
            # failing request's URL via Playwright callback diagnostics.
            self.incomplete = True
            with suppress(Error):
                route.abort()
        finally:
            self.pending -= 1

    def _handle(self, route: Route):
        request = route.request
        url, kind = request.url, request.resource_type
        if request.method != "GET" or _origin(url) != self.site.origin:
            return route.abort()
        if request.is_navigation_request():
            if (
                not self.document
                or url != self.document
                or request.frame != self.page.main_frame
            ):
                return route.abort()
            self.document = ""
        elif kind in ("xhr", "fetch"):
            if not self.site.can_read(url):
                self.incomplete = True
                return route.abort()
        elif kind not in ("stylesheet", "script", "font") or not re.search(
            r"\.(?:m?js|css|woff2?|ttf)$", urlsplit(url).path
        ):
            return route.abort()
        # A normal continue_() would follow a 3xx without consulting route
        # handlers again. Do not follow any redirect on behalf of the user.
        response = route.fetch(max_redirects=0, timeout=_PAGE_MS)
        try:
            if response.status in (401, 403):
                self.expired = True
            if not response.ok:
                self.incomplete = True
                return route.abort()
            route.fulfill(response=response)
        finally:
            response.dispose()


def _collect(site: Site, page: Page, progress, cancelled) -> dict:
    from playwright.sync_api import Error

    reads = _Reads(site, page)
    page.context.route("**/*", reads)
    page.context.route_web_socket("**/*", lambda ws: ws.close())
    # The initial landing URL may contain transient auth parameters. Inspect
    # the page in place and never navigate back to it.
    queue = deque([(page.url, False)])
    first = site.match(page.url)
    scheduled = {first.path} if first else set()
    # Some SSO flows discard the return address and always show a dashboard.
    # Read its visible navigation first, but reserve the original signed-in
    # page ahead of any example links. Never replay an identity callback.
    requested = site.match(site.url)
    if requested and page.url != site.url:
        if first == requested:
            queue.clear()
        queue.append((site.url, True))
        scheduled.add(requested.path)
    menus = [
        site.origin + r.path for r in site.pages if not r.name and "{id}" not in r.path
    ]
    names: dict[str, set[str]] = {}
    pages: list[dict] = []
    gaps: list[str] = []
    deadline = monotonic() + _SCAN_SECONDS
    progress("scanning", 0)
    while queue:
        _check(cancelled)
        if monotonic() >= deadline:
            gaps.append("已达到扫描时限，未读完所有页面。")
            break
        url, follow = queue.popleft()
        rule = site.match(url)
        if url != page.url:
            if not follow or not rule:
                raise ScanError(_SCOPE)
            reads.document = url.partition("#")[0]
            try:
                page.goto(url, wait_until="domcontentloaded", timeout=_PAGE_MS)
            except Error:
                if reads.expired or page.is_closed():
                    raise ScanError(_SCOPE) from None
                gaps.append("部分授权页面加载失败或发生跳转。")
                continue
            finally:
                reads.document = ""
        until = monotonic() + _PAGE_MS / 1000
        args = {
            "origin": site.origin,
            "ready": site.ready,
            "fields": rule is not None,
            "menus": menus,
        }
        while not page.evaluate(_READY, args):
            if page.url != url or monotonic() >= until or reads.expired:
                raise ScanError(_SCOPE)
            _wait(page, 150, cancelled)
        _wait(page, site.settle_ms, cancelled)
        while reads.pending or (
            rule
            and rule.wait_for
            and not page.evaluate(
                _READY, {"origin": site.origin, "ready": rule.wait_for}
            )
        ):
            if page.url != url or reads.expired or not page.evaluate(_READY, args):
                raise ScanError(_SCOPE)
            if monotonic() >= min(deadline, until):
                raise ScanError("页面数据尚未就绪，请核对页面加载标记或原站访问范围。")
            _wait(page, 120, cancelled)
        if page.url != url or reads.expired:
            raise ScanError(_SCOPE)
        result = page.evaluate(_STRUCTURE, args)
        if not result or page.url != url or reads.expired:
            raise ScanError(_SCOPE)
        if result["limited"]:
            gaps.append("页面结构超出采集上限，已截断。")
        for href, name in result["names"]:
            if href in menus:
                names.setdefault(href[len(site.origin) :], set()).add(name)
        if rule:
            observed = {"path": rule.path, "fields": result["fields"]}
            if not rule.kind:
                observed["kind"] = result["kind"]
            pages.append(observed)
            progress("scanning", len(pages))
        for link in result["links"]:
            match = site.match(link)
            if match and match.path not in scheduled:
                queue.append((link, True))
                scheduled.add(match.path)
    _check(cancelled)
    for item in pages:
        options = names.get(item["path"], set())
        if len(options) == 1:
            item["menu"] = next(iter(options))
    if reads.incomplete:
        gaps.append("部分页面资源或数据请求未获准或加载失败。")
    return {"pages": pages, "gaps": list(dict.fromkeys(gaps))}


def scan(
    site: Site,
    progress: Callable[[str, int], None],
    cancelled: Callable[[], bool],
    *,
    headless: bool = False,
) -> dict:
    """Run in the calling worker thread, with a fresh disposable browser."""
    _check(cancelled)
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        raise ScanError(_INSTALL) from None
    error = _INSTALL
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch(
                headless=headless, chromium_sandbox=not headless, timeout=15000
            )
            try:
                context = browser.new_context(
                    accept_downloads=False, service_workers="block"
                )
                progress("login", 0)
                error = "无法完成原站登录，请核对网址、登录页面和浏览器窗口。"
                page = _login(context, site, cancelled)
                error = "原站页面已关闭或无法读取，请检查登录状态后重试。"
                return _collect(site, page, progress, cancelled)
            finally:
                browser.close()
    except Error:
        raise ScanError(error) from None
