"""The time when an event became visible must remain next to its verdict."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_graph_recovery_handoff import capture, start


@pytest.mark.parametrize("width", [390, 1440])
def test_timeline_keeps_occurrence_visibility_and_verdict_in_view(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    start(page, fdg_url)
    panel = (
        page.locator("section")
        .filter(has=page.get_by_role("heading", name="事件明细", exact=True))
        .last
    )
    table = panel.locator(":scope > .table-wrap")
    rows = table.locator("tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.nth(0)).to_contain_text("时点内")
    expect(rows.nth(1)).to_contain_text("事后可见")
    expect(rows.nth(1)).to_contain_text("10:04:18")
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    assert table.evaluate("el => el.scrollWidth <= el.clientWidth + 1"), table.evaluate(
        "el => [el.scrollWidth, el.clientWidth]"
    )
    for i in range(2):
        for cell in rows.nth(i).locator("td").all():
            bounds = cell.bounding_box()
            assert bounds and 0 <= bounds["x"] < bounds["x"] + bounds["width"] <= width
    capture(page, width, "events")
