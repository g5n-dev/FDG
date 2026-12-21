"""Compare two revisions even when the source, request, receipt, and time all match."""

import os
import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from fdg.opt_rules import CONFIRM, decide
from tests.browser.test_opt_browser import fits
from tests.next.test_optimization_evidence import screenshot
from tests.support import client_for
from tests.test_capabilities import PENDING, commit, request_body, sample

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def review_replies(logged_page, fdg_url, tmp_path, width, automated=False):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    wrong = "已预约成功。"
    fixed = decide("PENDING", CONFIRM)["reply"]
    with client_for(app) as client:
        versions = [
            commit(
                client,
                request_body(
                    sample("SAME-18", user="合成预约", reply=reply, events=[PENDING])
                ),
            )
            for reply in (wrong, fixed)
        ]
    page = logged_page(width=width)
    page.goto(fdg_url + ("/#automation" if automated else "/#optimization/new"))
    if automated:
        page.get_by_label("跨来源只读比较", exact=True).check()
        page.get_by_role("button", name="清空", exact=True).click()
    else:
        page.locator("[data-all]").uncheck()
    for entry, reply in zip(versions, (wrong, fixed), strict=True):
        checkbox = page.locator('[data-scope-sample="' + entry["first_sample"] + '"]')
        row = checkbox.locator("..")
        expect(row).to_contain_text("待确认")
        expect(row).to_contain_text(reply, timeout=1800)
        expect(row).to_contain_text(entry["id"])
        checkbox.scroll_into_view_if_needed()
    checkbox.check()
    expect(page.locator("[data-scope-sample]:checked")).to_have_count(1)
    assert checkbox.input_value() == versions[1]["first_sample"]
    assert (
        page.locator("[data-scope-sample]:checked").input_value()
        == versions[1]["first_sample"]
    )
    fits(page)
    screenshot(page, f"round18-returned-{'auto' if automated else MODE}-{width}")


@pytest.mark.parametrize("width", [390, 1440])
def test_same_receipt_versions_show_original_and_returned_replies(
    logged_page, fdg_url, tmp_path, width
):
    review_replies(logged_page, fdg_url, tmp_path, width)
