"""Run the example manifest through two real Chromium instances and two tenants."""

import json
import sqlite3
import threading
from functools import partial
from http.server import ThreadingHTTPServer

from playwright.sync_api import expect

from fdg import site_browser
from fdg.core import ROOT
from scripts.demos import site_scan as demo
from tests.next.test_administration import button, open_enterprise


def test_live_portal_template_and_tenant_switch(logged_page, tmp_path, monkeypatch):
    seen = []

    class ObservedPortal(demo.DemoPortal):
        def do_GET(self):
            seen.append(self.path)
            return super().do_GET()

    # Only this synthetic portal drives its own demo button, never a login on a real site.
    monkeypatch.setitem(
        demo._PAGES,
        "/login",
        demo._LOGIN
        + "<script>setTimeout(()=>document.querySelector('button').click(),250)</script>",
    )
    with ThreadingHTTPServer(("127.0.0.1", 0), ObservedPortal) as portal:
        worker = threading.Thread(target=portal.serve_forever, daemon=True)
        worker.start()
        try:
            manifest = json.loads(
                (ROOT / "examples/site-scan.json").read_text(encoding="utf-8")
            )[0]
            manifest.update(
                url=f"http://127.0.0.1:{portal.server_port}/",
                settle_ms=120,
                template_group="portal-demo",
                timeout_seconds=10,
            )
            second = dict(manifest, tenant="hl", ready="[data-workspace='demo-hl']")
            (tmp_path / manifest["openapi_file"]).write_bytes(
                (ROOT / "examples" / manifest["openapi_file"]).read_bytes()
            )
            path = tmp_path / "sites.json"
            path.write_text(json.dumps([manifest, second]), encoding="utf-8")
            monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(path))
            monkeypatch.setattr(
                site_browser, "scan", partial(site_browser.scan, headless=True)
            )
            with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
                db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
                db.execute("""INSERT INTO targets SELECT 'hl',id,name,kind,mode,config,created_at
                         FROM targets WHERE tenant='jc' AND id='booking'""")
            page = logged_page()
            scan = open_enterprise(page).get_by_role("region", name="原站只读扫描")
            start = button(scan, "打开原站登录")
            scan.get_by_label("目标系统网址").fill(manifest["url"] + "tickets/T-2071")
            start.click()
            result = scan.get_by_role("region", name="扫描结果")
            expect(result).to_contain_text("新建模型", timeout=20000)
            expect(result).to_contain_text("候选关系 · 1 条")
            expect(result).not_to_contain_text("T-2071")
            expect(result).to_contain_text("已建模 4 / 4 个声明接口")
            expect(result).to_contain_text("createTicket")
            expect(scan.get_by_label("目标系统网址")).to_have_value(manifest["url"])
            original = result.locator("code").first.inner_text()
            button(scan, "确认保存草稿").click()
            expect(scan).to_contain_text("已保存个人草稿 · v1")
            page.get_by_label("切换租户", exact=True).select_option("hl")
            open_enterprise(page)
            expect(start).to_be_enabled()
            expect(result).to_have_count(0)
            expect(scan).not_to_contain_text("已保存个人草稿")
            for key, content in demo._PAGES.items():
                monkeypatch.setitem(
                    demo._PAGES, key, content.replace("demo-jc", "demo-hl")
                )
            start.click()
            expect(result).to_contain_text("结构一致", timeout=20000)
            expect(result).to_contain_text("通用产品模板")
            expect(result).to_contain_text(original)
            assert seen.count("/login") == 2
            assert seen.count("/tickets/T-2071") == 3 and "/export" not in seen
            assert not any(url.startswith("/api/") for url in seen)
        finally:
            portal.shutdown()
            worker.join(3)
