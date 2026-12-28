"""Run in a new database on the same origin as the exported Next.js app."""

import os
import pytest

from fdg.frontend import EXPORT
from tests.browser.conftest import (  # noqa: F401
    browser,
    fdg_url,
    logged_page,
    restart_fdg,
)


@pytest.fixture(autouse=True)
def compiled_workbench(monkeypatch):
    if not (EXPORT / "index.html").is_file():
        if os.environ.get("FDG_TEST_FRONTEND") == "next":
            pytest.fail("缺少 Next.js 产物，请先运行 npm --prefix frontend run build")
        pytest.skip("Next.js 尚未构建，请运行 make verify")
    monkeypatch.setenv("FDG_TEST_FRONTEND", "next")
