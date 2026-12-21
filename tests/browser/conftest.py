"""Run each browser test against its own temporary database on a private loopback socket."""

import os
import time
import socket
import threading

import pytest
import uvicorn
from playwright.sync_api import sync_playwright
from fdg.main import create_app


@pytest.fixture(scope="module")
def browser():
    with sync_playwright() as pw:
        instance = pw.chromium.launch(headless=True)
        yield instance
        instance.close()


@pytest.fixture
def fdg_url(tmp_path, monkeypatch):
    monkeypatch.setenv("FDG_FRONTEND", os.environ.get("FDG_TEST_FRONTEND", "native"))
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        config = uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
            access_log=False,
            ws="none",
            proxy_headers=False,
        )
        server = uvicorn.Server(config)
        t = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        t.start()
        try:
            until = time.monotonic() + 12
            while not server.started and t.is_alive() and time.monotonic() < until:
                time.sleep(0.01)
            assert server.started, "服务器未完成初始化。"
            yield f"http://127.0.0.1:{port}"
        finally:
            server.should_exit = True
            t.join(12)
            assert not t.is_alive(), "测试服务器未正常退出。"


@pytest.fixture
def logged_page(browser, fdg_url, request):
    contexts = []

    def login(name="fde", width=1440, height=900):
        context = browser.new_context(
            viewport={"width": width, "height": height}, locale="zh-CN"
        )
        contexts.append(context)
        page = context.new_page()
        page.set_default_timeout(5000)
        page.goto(fdg_url)
        page.get_by_label("账号", exact=True).fill(name)
        page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
        page.get_by_role("button", name="登录").click()
        page.locator(".wb-view").wait_for()
        if getattr(request.module, "OBSERVE_MODEL_SESSION", False):
            # Keep Chromium interception active when a one-shot discovery route
            # ends just as the real session read starts. Never stub its response.
            page.route("**/api/session", lambda route: route.fallback())
        return page

    yield login
    for c in contexts:
        c.close()
