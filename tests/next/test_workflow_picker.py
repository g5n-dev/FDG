"""A frozen workflow cannot be silently substituted after a dependency is disabled."""

from playwright.sync_api import expect

from tests.browser.test_workflow_binding import TOOL, _post
from tests.browser.test_opt_browser import request


def test_automation_picker_disables_revoked_composite_and_recovers(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    tool = _post(
        page,
        fdg_url,
        "/tools",
        {"name": "组合回执工具", "dependencies": ["turns", "receipts", "alignment"]},
    )
    catalog = request(page, fdg_url, "/plans/catalog").json()
    binding = next(t for t in catalog["evidence_tools"] if t["id"] == tool["id"])
    flow = catalog["default"]
    flow["nodes"].insert(
        1,
        {
            "use": TOOL,
            "params": {
                "tool_id": tool["id"],
                "binding_digest": binding["binding_digest"],
            },
        },
    )
    saved = request(page, fdg_url, "/plans/save", flow)
    assert saved.ok, saved.text()
    sid = saved.json()["id"]
    _post(page, fdg_url, "/plugins/receipts/status", {"active": False})
    page.goto(fdg_url + "/#automation")
    option = page.locator(f'option[value="{sid}"]')
    expect(option).to_be_attached()
    # Playwright's is_disabled() reports the select's state for an option.
    # Check the individual option's native state and CSS match instead.
    assert (
        option.evaluate("(o) => o.disabled && o.matches(':disabled')")
        and "不可用" in option.inner_text()
    )
    _post(page, fdg_url, "/plugins/receipts/status", {"active": True})
    page.reload()
    expect(option).to_be_attached()
    assert (
        option.evaluate("(o) => !o.disabled && o.matches(':enabled')")
        and "不可用" not in option.inner_text()
    )
