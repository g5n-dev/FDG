"""Keep large tenant directories navigable before and after generating a draft."""

import sqlite3
from contextlib import closing

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, fits, go, link


def scroll_to_last(page, area, last):
    expect(area).to_have_attribute("tabindex", "0")
    assert area.evaluate(
        """el => el.clientHeight <= innerHeight / 2 && el.scrollHeight > el.clientHeight
            && el.scrollWidth <= el.clientWidth + 1"""
    )
    area.focus()
    expect(area).to_be_focused()
    page.keyboard.press("End")
    page.wait_for_function(
        "el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1",
        arg=area.element_handle(),
        timeout=3000,
    )
    expect(last).to_be_in_viewport()
    fits(page)


@pytest.mark.parametrize("width", [1440, 390])
def test_bound_directory_and_draft_keep_current_debug_destination(
    logged_page, fdg_url, tmp_path, width
):
    with closing(sqlite3.connect(tmp_path / "browser.sqlite3")) as db, db:
        db.executemany(
            "INSERT INTO targets VALUES('jc', ?, ?, 'business', 'full', '{}', '2026-12-01')",
            [(f"inventory-{n}", f"仓储复核分区 {n:02}") for n in range(30)],
        )

    page = logged_page(width=width, height=800)
    go(page, fdg_url, "modeling", "业务建模")
    directory = page.get_by_role("region", name="已绑定业务系统")
    last = directory.locator('a[href*="target=inventory-29"]')
    expect(last).to_have_text("调试此系统")
    scroll_to_last(page, directory, last)

    button(page, "生成模型草稿").click()
    choices = page.get_by_role("group", name="选择业务系统")
    target = choices.get_by_role("button", name="仓储复核分区 29")
    draft = page.get_by_role("region", name="只读模型草稿")
    jump = link(draft, "调试此系统")
    expect(jump).to_have_count(1)
    previous = jump.get_attribute("href")
    scroll_to_last(page, choices, target)
    target.click()
    expect(draft).to_contain_text("仓储复核分区 29")
    url = "#connections/debug?tenant=jc&target=inventory-29"
    assert previous != url
    expect(jump).to_have_attribute("href", url)
    jump.click()
    expect(page.get_by_label("目标系统", exact=True)).to_have_value("inventory-29")
    fits(page)


def test_read_only_result_does_not_reuse_the_previous_debug_link(
    logged_page, fdg_url, tmp_path
):
    from fdg.core import connect
    from fdg.result_access import set_access
    from tests.browser.test_result_access import setup

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        set_access(db, "jc", True)
    ident = setup(logged_page("admin"), fdg_url)
    page = logged_page(width=390)
    go(page, fdg_url, "modeling", "业务建模")
    directory = page.get_by_role("region", name="已绑定业务系统")
    expect(directory).to_contain_text("合成结果来源")
    expect(directory.locator(f'a[href*="target={ident}"]')).to_have_count(0)
    button(page, "生成模型草稿").click()
    choices = page.get_by_role("group", name="选择业务系统")
    draft = page.get_by_role("region", name="只读模型草稿")
    choices.get_by_role("button", name="客服平台").click()
    jump = link(draft, "调试此系统")
    expect(jump).to_have_attribute("href", "#connections/debug?tenant=jc&target=service")
    choices.get_by_role("button", name="合成结果来源").click()
    expect(draft).to_contain_text("合成结果来源")
    expect(jump).to_have_count(0)
    choices.get_by_role("button", name="业务工单与预约结果").click()
    expect(jump).to_have_attribute("href", "#connections/debug?tenant=jc&target=booking")
    fits(page)
