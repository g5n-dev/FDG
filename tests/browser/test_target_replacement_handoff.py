"""An old source must not be rebound implicitly after a grant change."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_cap_browser import button, go
from tests.browser.test_result_access import grant, tenant
from tests.browser.test_target_binding_handoff import BIND, CHECK, MODE, record


@pytest.mark.parametrize("width", [390, 1440])
def test_recovery_of_a_disabled_target_cannot_resubmit_the_old_form(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    if MODE == "next":
        admin.reload()
        admin.locator("#newTarget").click()
        name = admin.get_by_label("系统名称")
        admin.get_by_label("系统类型").select_option("result")
        submit = button(admin, "确认绑定")
        notice = admin.get_by_role("dialog")
    else:
        go(admin, fdg_url, "connections/tools", "目标实例")
        name = admin.get_by_label("新实例名称")
        admin.get_by_label("接入类型").select_option("result")
        submit = button(admin, "绑定本地文件来源")
        notice = admin.locator("[data-cap-errors]")
    name.fill("已停用的独立来源")
    writes = []

    def lose(route):
        res = route.fetch()
        assert res.ok
        writes.append(res.json()["id"])
        route.abort("failed")

    admin.route(BIND, lose)
    submit.click()
    check = button(admin, "核对绑定结果")
    expect(check).to_be_enabled()
    other = logged_page("admin", width=width)
    tenant(other, fdg_url)
    go(other, fdg_url, "connections/tools", "目标实例")
    button(other, "停用结果读取").click()
    expect(button(other, "恢复结果读取")).to_be_visible()
    with admin.expect_response(CHECK) as response:
        check.click()
    assert response.value.json()["status"] == "changed"
    expect(notice).to_contain_text("授权已变更")
    if submit.is_visible() and submit.is_enabled():
        with admin.expect_request(BIND):
            submit.click()
        expect(check).to_be_enabled()
    assert len(writes) == 1
    expect(name).to_be_disabled()
    button(admin, "查看目标实例").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    expect(admin.get_by_label("新实例名称")).to_have_value("")
    expect(button(admin, "绑定本地文件来源")).to_be_enabled()
    other.reload()
    expect(button(other, "恢复结果读取")).to_have_count(1)
    expect(button(other, "停用结果读取")).to_have_count(0)
    record(admin, "disabled", width, writes=writes, status="changed", active=0)
