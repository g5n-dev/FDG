"""A standalone loopback portal with synthetic UI data for interactive FDG demos."""

import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

_STYLE = """<style>
body{font:16px/1.65 system-ui;color:#123a33;background:#f4f8f7;max-width:760px;margin:9vh auto;padding:16px}
main{background:white;border:1px solid #d7e5df;border-radius:15px;padding:26px}
nav{display:flex;gap:18px;align-items:center;margin-bottom:24px}
a{color:#006449}small{color:#526761}td,th{text-align:left;padding:10px}
table{border-collapse:collapse;width:100%}tr{border-bottom:1px solid #dae7e4}
button{padding:11px 18px;font:inherit;background:#07614d;color:white;border:none;border-radius:8px}
</style>"""
_NAV = """<nav data-workspace="demo-jc"><strong>云桥服务台</strong>
<a href="/tickets">工单中心</a><a href="/conversations">会话记录</a></nav>"""
_LOGIN = """<h1>云桥服务台</h1><p>本机合成站点 · 登录演练不需要密码</p>
<form action="/home" method="get"><button type="submit">以演示客服身份进入</button></form>"""
_PAGES = {
    "/login": _LOGIN,
    "/home": _NAV + "<h2>工作台</h2><p>登录成功，已开放本机演练页面。</p>",
    "/tickets": _NAV
    + """<h2>全部工单</h2><table>
    <thead><tr><th>工单号</th><th>会话号</th><th>状态</th></tr></thead>
    <tbody><tr><td><a href="/tickets/T-2071">T-2071</a></td><td>C-1042</td>
    <td>处理中</td></tr></tbody></table>""",
    "/tickets/T-2071": _NAV
    + """<h2>配送咨询</h2>
    <dl><dt>工单号</dt><dd>T-2071</dd><dt>会话号</dt><dd>C-1042</dd></dl>
    <label>创建时间 <input type="date" value="2026-12-21" readonly></label>
    <a href="/export">导出记录</a>""",
    "/conversations": _NAV
    + """<h2>会话记录</h2><table>
    <thead><tr><th>会话号</th><th>接入渠道</th></tr></thead>
    <tbody><tr><td>C-1042</td><td>在线客服</td></tr></tbody></table>""",
}


class DemoPortal(BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.rstrip("?")
        # Simulate a protected deep link returning to the dashboard. This
        # local synthetic fixture never receives or verifies credentials.
        if path == "/" or (
            path not in ("/login", "/home")
            and "demo_entered=1" not in self.headers.get("Cookie", "")
        ):
            self.send_response(302)
            self.send_header("Location", "/login")
            self.end_headers()
            return
        page = _PAGES.get(path)
        if not page:
            self.send_error(404)
            return
        payload = (
            '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
            "<title>云桥服务台 · 本机演练</title>"
            + _STYLE
            + "<main><small>本机演练 · 合成数据</small>"
            + page
            + "</main></html>"
        ).encode("utf-8")
        self.send_response(200)
        if path == "/home":
            self.send_header(
                "Set-Cookie", "demo_entered=1; Path=/; HttpOnly; SameSite=Strict"
            )
        self.send_header("Content-Type", "text/html;charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args):
        pass


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8429)
    args = parser.parse_args()
    with ThreadingHTTPServer(("127.0.0.1", args.port), DemoPortal) as server:
        print(f"本机演练站点 http://127.0.0.1:{server.server_port}/", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
