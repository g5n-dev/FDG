"""Workspace and Tools must agree on independent outcome access."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, go
from tests.browser.test_result_access import grant, tenant
from tests.browser.test_target_binding_handoff import BIND, CHECK, record


@pytest.mark.parametrize("width", [390, 1440])
def test_workspace_result_binding_rechecks_the_grant_after_receipt_loss(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    admin.reload()
    admin.locator("#newTarget").click()
    options = admin.get_by_label("系统类型")
    assert options.locator("option").evaluate_all("e=>e.map(x=>x.value)") == [
        "service",
        "result",
    ]
    options.select_option("result")
    admin.get_by_label("系统名称").fill("独立回执演练")
    writes = []

    def lost(route):
        result = route.fetch()
        assert result.ok
        writes.append(result.json()["id"])
        route.fulfill(status=200, json={"id": writes[0]})

    admin.route(BIND, lost)
    button(admin, "确认绑定").click()
    check = button(admin, "核对绑定结果")
    expect(check).to_be_enabled()
    other = logged_page("admin", width=width)
    tenant(other, fdg_url)
    go(other, fdg_url, "connections/tools", "目标实例")
    expect(other.get_by_text(writes[0], exact=True)).to_be_visible()
    button(other, "停用结果读取").click()
    expect(button(other, "恢复结果读取")).to_be_visible()
    with admin.expect_response(CHECK) as looked:
        check.click()
    assert (
        looked.value.json()["status"] == "changed"
        and looked.value.json()["id"] == writes[0]
    )
    expect(admin.get_by_role("dialog")).to_contain_text("授权已变更")
    button(admin, "取消").click()
    admin.reload()
    expect(admin.get_by_text(writes[0], exact=True)).to_be_visible()
    go(admin, fdg_url, "connections/tools", "目标实例")
    expect(button(admin, "恢复结果读取")).to_be_visible()
    assert len(writes) == 1
    record(admin, "inactive", width, writes=writes, receipt=looked.value.json())
