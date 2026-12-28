"""Run each browser test against its own temporary database on a private loopback socket."""

from contextlib import ExitStack, contextmanager
import os
import socket
import threading
import time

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


@contextmanager
def _serve(database, listener):
    # Only the duplicate belongs to uvicorn. Keep the original bound so that
    # restarting the app cannot lose the browser origin to another worker.
    with listener.dup() as sock:
        config = uvicorn.Config(
            create_app(database, testing=True),
            host="127.0.0.1",
            port=listener.getsockname()[1],
            log_level="error",
            access_log=False,
            ws="none",
            proxy_headers=False,
        )
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            until = time.monotonic() + 12
            while not server.started and thread.is_alive() and time.monotonic() < until:
                time.sleep(0.01)
            assert server.started, "服务器未完成初始化。"
            yield
        finally:
            server.should_exit = True
            thread.join(12)
            assert not thread.is_alive(), "测试服务器未正常退出。"


_RESTARTS = pytest.StashKey[dict]()


@pytest.fixture
def fdg_url(tmp_path, monkeypatch, request):
    monkeypatch.setenv("FDG_FRONTEND", os.environ.get("FDG_TEST_FRONTEND", "native"))
    # Two independent desks can share a database, but never a listener.
    with socket.socket() as listener, ExitStack() as running:
        listener.bind(("127.0.0.1", 0))
        url = f"http://127.0.0.1:{listener.getsockname()[1]}"

        def restart():
            running.close()
            running.enter_context(_serve(tmp_path / "browser.sqlite3", listener))

        restart()
        restarts = request.node.stash.setdefault(_RESTARTS, {})
        restarts[url] = restart
        try:
            yield url
        finally:
            del restarts[url]


@pytest.fixture
def restart_fdg(fdg_url, request):
    """Recreate the app on the same port and database, leaving other desks alone."""
    return request.node.stash[_RESTARTS][fdg_url]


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
