"""An automation must not silently run on a newer sample than the one displayed."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_automation_ui import run_button
from tests.next.test_optimization_evidence import screenshot
from tests.browser.test_opt_browser import fits


@pytest.mark.parametrize("width", [390, 1440])
def test_background_draft_requires_explicit_reselection_after_change(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    selected = page.locator('[data-scope-sample="MC-01"]')
    expect(selected).to_be_checked()
    expect(selected.locator("..")).to_contain_text("v1")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=2 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    with page.expect_response("**/api/optimization/automated-runs") as first:
        run_button(page).click()
    assert first.value.status == 409
    with connect(tmp_path / "browser.sqlite3") as db:
        for table in ("opt_runs", "opt_automations", "opt_run_requests"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    expect(page.locator("main").get_by_role("alert")).to_contain_text("冻结依据已变化")
    expect(run_button(page)).to_be_disabled()
    page.get_by_role("button", name="重新核对样本", exact=True).click()
    expect(selected.locator("..")).to_contain_text("v2")
    expect(selected).not_to_be_checked()
    expect(page.get_by_label("达标后自动提交一次独立验收")).not_to_be_checked()
    selected.check()
    with page.expect_response("**/api/optimization/automated-runs") as accepted:
        run_button(page).click()
    assert accepted.value.ok
    run = accepted.value.json()
    assert next(x for x in run["snapshot"] if x["id"] == "MC-01")["revision"] == 2
    assert run["automation"]["auto_gate"] is False
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    page.reload()
    expect(page.get_by_role("status")).to_have_text("待独立验收")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
    fits(page)
    screenshot(page, f"round18-freeze-auto-{width}")
