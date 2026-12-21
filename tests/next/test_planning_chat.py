"""Local planning may edit a draft. Only an explicit submission creates a run."""

import pytest
from playwright.sync_api import expect

from tests.browser.test_opt_browser import fits
from tests.next.test_automation_ui import request, run_button

GOAL = "帮我规划减少预约误报"
LIMITS = "最多两轮，回放上限 300 次，改为手动验收"
APPLY = "应用到执行设置"
CREATE = "/api/optimization/automated-runs"


def open_planner(page, url):
    page.goto(url + "/#automation")
    chat = page.locator("[data-planning-chat]")
    expect(chat).to_be_visible()
    writes = []

    def record(req):
        if req.method not in {"GET", "HEAD", "OPTIONS"}:
            writes.append((req.method, req.url))

    page.on("request", record)
    return chat, writes


def send(chat, text):
    field = chat.get_by_label("描述优化目标或追问", exact=True)
    field.fill(text)
    chat.get_by_role("button", name="发送规划消息", exact=True).click()
    expect(field).to_have_value("")
    expect(chat).to_contain_text(text)


def applicable(chat):
    return chat.get_by_role("button", name=APPLY, exact=True, disabled=False)


def ask_run(page, question, *expected):
    panel = page.locator("[data-run-questions]")
    field = panel.get_by_label("追问本次任务", exact=True)
    field.fill(question)
    field.press("Enter")
    answer = panel.locator("[data-run-answer]").last
    for fragment in expected:
        expect(answer).to_contain_text(fragment)


@pytest.mark.parametrize("width", [390, 1440])
def test_planning_followup_keeps_draft_until_explicit_start(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    chat, writes = open_planner(page, fdg_url)
    rounds = page.locator('input[name="max_rounds"]')
    replays = page.locator('input[name="max_replays"]')
    gate = page.get_by_label("达标后自动提交一次独立验收")
    selected = page.locator("[data-scope-sample]:checked").evaluate_all(
        "rows => rows.map(row => row.dataset.scopeSample)"
    )
    assert selected
    for message in (GOAL, LIMITS, "为什么"):
        send(chat, message)
    expect(chat).to_contain_text(GOAL)
    expect(chat).to_contain_text(LIMITS)
    expect(rounds).to_have_value("3")
    expect(replays).to_have_value("2000")
    expect(gate).to_be_checked()
    fits(page)
    applicable(chat).click()
    expect(rounds).to_have_value("2")
    expect(replays).to_have_value("300")
    expect(gate).not_to_be_checked()
    assert writes == []
    assert request(page, fdg_url + "/api/optimization")["runs"] == []

    with page.expect_response(fdg_url + CREATE) as response:
        run_button(page).click()
    receipt = response.value
    assert receipt.ok, receipt.text()
    body = receipt.request.post_data_json
    assert body["auto_gate"] is False
    plan = body["plan"]
    assert plan["objective"] == "reply.success.condition"
    assert plan["max_rounds"] == 2 and plan["max_replays"] == 300
    assert plan["sample_ids"] == selected
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    ident = receipt.json()["id"]
    saved = request(page, fdg_url + "/api/optimization/" + ident)
    assert saved["state"] == "candidate" and not saved.get("gate")
    assert saved["automation"]["auto_gate"] is False
    assert saved["config"]["max_rounds"] == 2
    assert saved["config"]["max_replays"] == 300
    ask_run(page, "还剩多少回放预算", str(300 - saved["used"]), "条")
    ask_run(page, "下一步怎么做", "提交一次独立验收")
    ask_run(page, "帮我审批上线", "不会")
    current = request(page, fdg_url + "/api/optimization/" + ident)
    assert current["version"] == saved["version"] and current["state"] == "candidate"
    assert [r["id"] for r in request(page, fdg_url + "/api/optimization")["runs"]] == [
        ident
    ]
    assert writes == [("POST", fdg_url + CREATE)]
    fits(page)


def test_saving_replays_keeps_historical_proof_separate(logged_page, fdg_url):
    page = logged_page(width=390)
    chat, writes = open_planner(page, fdg_url)
    send(chat, GOAL)
    expect(chat).to_contain_text("历史原话可判 2 条")
    expect(chat).to_contain_text("可回放 3 条")
    expect(chat).to_contain_text("首轮预计回放 6 次")
    send(chat, "帮我节省回放预算")
    applicable(chat).click()
    expected = {
        "strategy": "strict",
        "max_rounds": 1,
        "max_candidates": 1,
        "max_replays": 3,
    }
    for name, value in expected.items():
        expect(page.locator(f'[name="{name}"]')).to_have_value(str(value))
    expect(page.get_by_label("达标后自动提交一次独立验收")).to_be_checked()
    assert writes == []
    fits(page)

    with page.expect_response(fdg_url + CREATE) as response:
        run_button(page).click()
    assert response.value.ok, response.value.text()
    ident = response.value.json()["id"]
    expect(page.get_by_role("status")).to_have_text("待审批", timeout=12000)
    saved = request(page, fdg_url + "/api/optimization/" + ident)
    assert {key: saved["config"][key] for key in expected} == expected
    assert saved["state"] == "approval" and saved["used"] == 3
    assert saved["observed"]["known"] == 2 and saved["historical_check"]["fixed"] == 1
    ask_run(page, "修复了几笔历史误报？", "修正 1 笔")
    assert writes == [("POST", fdg_url + CREATE)]
    fits(page)


@pytest.mark.parametrize("change", ["budget", "selection"])
def test_invalid_budget_or_changed_selection_blocks_old_draft(
    logged_page, fdg_url, change
):
    page = logged_page(width=390)
    chat, writes = open_planner(page, fdg_url)
    send(chat, GOAL)
    expect(applicable(chat)).to_be_visible()
    if change == "budget":
        send(chat, "最多 9 轮，回放上限 9999 次")
    else:
        page.locator("[data-scope-sample]:checked").first.uncheck()
    expect(applicable(chat)).to_have_count(0)
    expect(page.locator('input[name="max_rounds"]')).to_have_value("3")
    expect(page.locator('input[name="max_replays"]')).to_have_value("2000")
    assert writes == []
    fits(page)


def test_undo_restores_previous_manual_settings_without_starting(logged_page, fdg_url):
    page = logged_page(width=390)
    chat, writes = open_planner(page, fdg_url)
    page.get_by_text("搜索预算与通过条件", exact=True).click()
    budget = page.get_by_label("回放额度", exact=True)
    rounds = page.get_by_label("轮数上限", exact=True)
    gate = page.get_by_label("达标后自动提交一次独立验收")
    budget.fill("750")
    send(chat, LIMITS)
    applicable(chat).click()
    expect(budget).to_have_value("300")
    expect(rounds).to_have_value("2")
    expect(gate).not_to_be_checked()
    undo = chat.get_by_role("button", name="撤销应用", exact=True)
    undo.click()
    expect(budget).to_have_value("750")
    expect(rounds).to_have_value("3")
    expect(gate).to_be_checked()
    expect(undo).to_have_count(0)
    assert writes == []
    fits(page)


def test_manual_edit_invalidates_pending_draft_and_previous_undo(logged_page, fdg_url):
    page = logged_page()
    chat, writes = open_planner(page, fdg_url)
    send(chat, LIMITS)
    applicable(chat).click()
    undo = chat.get_by_role("button", name="撤销应用", exact=True)
    expect(undo).to_be_visible()
    page.get_by_text("搜索预算与通过条件", exact=True).click()
    budget = page.get_by_label("回放额度", exact=True)
    budget.fill("450")
    expect(undo).to_have_count(0)
    send(chat, "最多一轮")
    expect(applicable(chat)).to_be_visible()
    budget.fill("350")
    expect(applicable(chat)).to_have_count(0)
    # Restoring the field by hand must not resurrect the old proposal.
    budget.fill("450")
    expect(applicable(chat)).to_have_count(0)
    expect(undo).to_have_count(0)
    expect(page.get_by_label("轮数上限", exact=True)).to_have_value("2")
    assert writes == []


def test_date_planning_creates_only_a_manual_handoff(logged_page, fdg_url):
    page = logged_page(width=390)
    chat, writes = open_planner(page, fdg_url)
    send(chat, "帮我规划日期继承问题")
    expect(chat).to_contain_text("交接")
    applicable(chat).click()
    expect(page.get_by_label("调优目标", exact=True)).to_have_value("dialogue.date")
    expect(run_button(page)).to_have_count(0)
    assert writes == []
    with page.expect_response(fdg_url + CREATE) as response:
        page.get_by_role("button", name="核对日期并交接", exact=True).click()
    assert response.value.ok, response.value.text()
    assert response.value.request.post_data_json["auto_gate"] is False
    run = response.value.json()
    assert run["config"]["objective"] == "dialogue.date"
    assert run["state"] == "handoff" and not run.get("automation")
    assert not run["rounds"] and not run.get("gate")
    expect(page.get_by_role("status")).to_have_text("待人工交接")
    expect(page.locator("[data-objective]")).to_contain_text("MC-01")
    ask_run(page, "为什么停下", "人工交接")
    current = request(page, fdg_url + "/api/optimization/" + run["id"])
    assert current["version"] == run["version"] and current["state"] == "handoff"
    assert writes == [("POST", fdg_url + CREATE)]
    fits(page)
