"""The project agenda is scoped to the signed-in human and current edition."""

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_delivery import fits, picture, view
from tests.support import client_for
from tests.test_delivery_contracts import URL, act, definition, post, submit


def pending(tmp_path):
    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as client:
        for number in ("CT-A", "CT-B"):
            draft = post(client, URL, definition=definition(number=number))
            current = act(client, draft, "activate")
            if number == "CT-A":
                submit(client, current, 1)


@pytest.mark.parametrize("width", [390, 1440])
def test_navigate_agenda_by_owner_and_due_date(fdg_url, logged_page, tmp_path, width):
    pending(tmp_path)
    page = logged_page(width=width)
    view(page, fdg_url, "/tasks")
    agenda = page.get_by_role("region", name="交付日程")
    expect(agenda.get_by_role("button", name="由我处理 1")).to_have_attribute(
        "aria-pressed", "true"
    )
    expect(agenda.get_by_role("listitem")).to_have_count(1)
    expect(agenda).to_contain_text("CT-B")
    agenda.get_by_role("button", name="已逾期 2").click()
    expect(agenda.get_by_role("listitem")).to_have_count(2)
    fits(page)
    picture(page, "agenda")
    agenda.get_by_role("link").filter(has_text="CT-B").click()
    task = page.locator("[data-task-row=T1]")
    expect(task).to_be_focused()
    expect(task.get_by_role("button", name="提交凭据")).to_be_enabled()
    reviewer = logged_page("approver", width=width)
    view(reviewer, fdg_url, "/tasks")
    inbox = reviewer.get_by_role("region", name="交付日程")
    expect(inbox.get_by_role("listitem")).to_have_count(1)
    expect(inbox).to_contain_text("CT-A")
    inbox.get_by_role("link").click()
    expect(reviewer.locator("[data-task-row=T1]")).to_be_focused()
    expect(reviewer.get_by_role("button", name="验收通过")).to_be_enabled()
    expect(reviewer.get_by_role("link", name="业务口径")).to_have_count(0)


def test_auditor_and_narrow_layout(fdg_url, logged_page, tmp_path):
    pending(tmp_path)
    page = logged_page("auditor", width=320)
    view(page, fdg_url, "/tasks")
    inbox = page.get_by_role("region", name="交付日程")
    expect(inbox.get_by_role("listitem")).to_have_count(2)
    inbox.get_by_role("button", name="由我处理 0").click()
    expect(inbox).to_contain_text("当前筛选下没有可办理的任务")
    fits(page)
    inbox.get_by_role("button", name="全部可办理 2").click()
    inbox.get_by_role("link").filter(has_text="CT-A").click()
    expect(page.locator("[data-task-row=T1]")).to_be_focused()
    expect(page.locator("[data-task-row] button")).to_have_count(0)
    expect(page.get_by_role("button", name="登记统计")).to_have_count(0)
    fits(page)


def test_agenda_includes_my_tasks_outside_the_first_page(
    fdg_url, logged_page, tmp_path
):
    from tests.test_delivery_contracts import same_time_editions

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as client:
        for number in ("CT-A", "CT-B"):
            draft = post(client, URL, definition=definition(number=number))
            current = act(client, draft, "activate")
        same_time_editions(app, submit(client, current, 1), 27)
    page = logged_page(width=390)
    pending_reads = []
    page.route(
        "**/api/delivery?section=agenda", lambda route: pending_reads.append(route)
    )
    view(page, fdg_url, "/tasks")
    expect(page.locator("[data-contracts] article")).to_have_count(24)
    expect(page.locator("[data-contracts]")).not_to_contain_text("CT-A")
    expect(page.get_by_text("正在核对全部生效合同的交付日程…")).to_be_visible()
    assert len(pending_reads) == 1
    pending_reads.pop().continue_()
    agenda = page.get_by_role("region", name="交付日程")
    expect(agenda.get_by_role("listitem")).to_have_count(1)
    expect(agenda.get_by_role("button", name="全部可办理 28")).to_be_visible()
    expect(agenda).to_contain_text("CT-A")
    fits(page)
