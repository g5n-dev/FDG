"""Check saved preferences on a fresh visit, before opening a workspace."""

import pytest
from playwright.sync_api import expect


@pytest.mark.parametrize(
    "theme,system,expected",
    [("system", "dark", "dark"), ("light", "dark", "light"), ("dark", "light", "dark")],
)
def test_saved_theme_survives_reload(browser, fdg_url, theme, system, expected):
    page = browser.new_page(color_scheme=system)
    try:
        page.goto(fdg_url)
        expect(page.get_by_label("账号", exact=True)).to_be_visible()
        root = page.locator("html")
        expect(root).to_have_attribute("data-theme", "light")
        background = "el => getComputedStyle(el).getPropertyValue('--bg').trim()"
        light = root.evaluate(background)
        assert light and light != "#101613"
        page.evaluate("(value) => localStorage.setItem('fdg:theme', value)", theme)
        page.reload()
        expect(page.get_by_label("账号", exact=True)).to_be_visible()
        expect(root).to_have_attribute("data-theme", expected)
        expect(root).to_have_css("color-scheme", expected)
        assert root.evaluate(background) == ("#101613" if expected == "dark" else light)
    finally:
        page.close()
