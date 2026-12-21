"""Keep each membership and its action in the same horizontal viewport."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import fits


@pytest.mark.parametrize("width", [390, 1440])
def test_member_confirmation_keeps_login_role_and_target_in_view(
    logged_page, tmp_path, width
):
    account = "sample_" + "a" * 42
    tenant = "智能客服运营"
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE users SET name='同名成员' WHERE id IN ('fde','expert1')")
        db.execute("UPDATE users SET username=? WHERE id='fde'", (account,))
        db.execute(
            "INSERT INTO targets VALUES('jc', ?, '合成回执来源', 'business', 'full', '{}', '2026-12-01')",
            ("target_" + "T" * 25,),
        )
    page = logged_page("admin", width=width)
    change = page.locator('[data-fde-scope="fde"]')
    remove = page.locator('[data-remove="fde"]')
    expect(change).to_be_attached()
    expect(page.locator("tbody")).to_have_count(2)
    fits(page)
    clipped = page.locator("main table").evaluate_all("""tables => tables.flatMap(t => {
      const container=t.parentElement.getBoundingClientRect();
      return [...t.querySelectorAll("tbody td, button")].filter(x => {
        const r=x.getBoundingClientRect();
        return r.left < container.left - 1 || r.right > container.right + 1 || r.right > innerWidth || x.scrollWidth > x.clientWidth + 1
      }).map(x=>x.innerText.slice(0,12));
    })""")
    assert clipped == []
    assert page.get_by_text("同名成员", exact=True).count() == 2
    remove.click()
    dialog = page.get_by_role("dialog")
    for text in [tenant, account, "同名成员", "FDE"]:
        expect(dialog).to_contain_text(text)
    assert dialog.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    path = Path("artifacts/intent-depth")
    path.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=path / f"round20-member-{mode}-confirm-{width}.png")
    dialog.get_by_role("button", name="取消").click()
    expect(remove).to_be_visible()
    page.screenshot(
        full_page=True, path=path / f"round20-member-{mode}-layout-{width}.png"
    )
