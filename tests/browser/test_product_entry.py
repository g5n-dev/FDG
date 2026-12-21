"""Check the platform identity in the login header, page title and role workspace."""

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize("width", [390, 1440])
def test_platform_name_and_workspace_are_distinct(browser, fdg_url, width):
    page = browser.new_page(viewport={"width": width, "height": 860})
    try:
        page.goto(fdg_url)
        expect(page.get_by_role("heading", name="登录 FDG", exact=True)).to_be_visible()
        label = page.get_by_text("企业级 FDE 治理工具", exact=True).filter(visible=True)
        expect(label).to_have_count(1)
        assert "企业级 FDE 治理工具" in page.title()
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
        assert label.evaluate(
            "(el) => el.clientHeight <= parseFloat(getComputedStyle(el).fontSize) * 1.8"
        )
        page.get_by_label("账号", exact=True).fill("fde")
        page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
        page.get_by_role("button", name="登录", exact=True).click()
        expect(page.get_by_role("heading", name="FDE 大盘")).to_be_visible()
        if width >= 1000:
            expect(label).to_be_visible()
            assert label.evaluate(
                "(el) => el.getBoundingClientRect().right <= el.closest('aside').getBoundingClientRect().right"
            )
    finally:
        page.close()
