"""Local assistant, explicit confirmation and one-template, one-tool delegation."""

import re
from time import monotonic, sleep

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


def run_assistant_flow(page, fdg_url):
    expect(page.get_by_role("heading", name="智能小助手", exact=True)).to_be_visible()
    form = page.get_by_label("给助手的指令", exact=True)
    form.fill("只对异常通话做时间质检，不生成报告")
    button(page, "发送指令").click()
    plan = page.get_by_label("执行配置")
    expect(plan).to_contain_text("时间异常")
    expect(plan).to_contain_text("不生成")
    expect(plan).not_to_contain_text("意图评测")
    form.fill("自动评测")
    expect(button(page, "确认执行")).to_have_count(0)
    button(page, "自动优化").click()
    expect(plan).to_contain_text("自动搜索并对照")
    button(page, "取消执行").click()
    expect(page.get_by_label("任务模板").locator("option")).to_have_count(1)
    expect(button(page, "确认执行")).to_have_count(0)

    def command(response):
        return response.request.method == "POST" and response.url.endswith(
            "/replays/assistant"
        )

    with page.expect_response(command) as preview:
        button(page, "自动评测").click()
    assert not preview.value.request.post_data_json["execute"]
    assert preview.value.json()["requires_confirmation"]
    with page.expect_response(command) as executed:
        button(page, "确认执行").click()
    assert executed.value.request.post_data_json == {
        **preview.value.request.post_data_json,
        "execute": True,
    }
    task = executed.value.json()["task_id"]
    endpoint = executed.value.url
    expect(page.get_by_role("link", name="查看任务详情", exact=True)).to_have_attribute(
        "href", re.compile("/replay/" + re.escape(task) + "$")
    )
    # Poll the real worker, then refresh the user's own template list.
    deadline = monotonic() + 30
    while monotonic() < deadline:
        response = page.request.get(endpoint, headers={"X-Tenant": "jc"})
        assert response.status == 200
        rows = response.json()["templates"]
        assert len(rows) == 1 and rows[0]["id"] == task
        if rows[0]["status"] not in ("queued", "running"):
            break
        sleep(0.15)
    assert rows[0]["status"] == "completed"
    button(page, "刷新任务").click()
    choices = page.get_by_label("任务模板", exact=True)
    expect(choices.locator("option").last).to_contain_text("已完成")
    choices.select_option(task)
    button(page, "查看评测结果").click()
    expect(page.get_by_text("已完成，已评测", exact=False)).to_be_visible()
    expect(button(page, "确认执行")).to_have_count(0)
    button(page, "生成报告").click()
    button(page, "确认执行").click()
    expect(page.get_by_text("沙盒评测", exact=False).last).to_be_visible()
    button(page, "停止任务").click()
    expect(page.get_by_text("该任务已结束。", exact=True)).to_be_visible()
    fits_screen(page)

    page.set_viewport_size({"width": 360, "height": 800})
    button(page, "接入授权").click()
    for kind in ("mcp", "a2a"):
        expect(
            page.get_by_text(fdg_url + "/api/agent/replay/" + kind, exact=True)
        ).to_be_visible()
    page.get_by_label("授权名称", exact=True).fill("质检只读测试")
    page.get_by_label("授权模板", exact=True).select_option(task)
    expect(button(page, "创建授权")).to_be_disabled()
    page.get_by_role("checkbox", name="查看任务状态与聚合指标").check()
    page.get_by_label("有效期（小时）").fill("169")
    expect(button(page, "创建授权")).to_be_disabled()
    page.get_by_label("有效期（小时）").fill("1")
    button(page, "创建授权").click()
    key = page.get_by_label("一次性密钥", exact=True)
    expect(key).to_be_visible()
    credential = key.inner_text()
    assert credential and credential not in page.url
    assert page.evaluate(
        "value => ![localStorage,sessionStorage].some(s => JSON.stringify(s).includes(value))",
        credential,
    )
    fits_screen(page)

    def allowed():
        return page.request.post(
            fdg_url + "/api/agent/replay/mcp",
            headers={"Authorization": "Bearer " + credential},
            data={"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}},
        )

    result = allowed()
    assert result.status == 200
    assert [tool["name"] for tool in result.json()["result"]["tools"]] == ["replay_get"]
    button(page, "清除密钥").click()
    expect(key).to_have_count(0)
    button(page, "刷新授权").click()
    expect(page.get_by_text("生效中", exact=True)).to_be_visible()
    assert credential not in page.content()
    button(page, "撤销授权").click()
    assert allowed().status == 200
    button(page, "确认撤销").click()
    expect(page.get_by_text("已撤销", exact=True)).to_be_visible()
    assert allowed().status == 401
    fits_screen(page)


def test_assistant_confirmation_report_and_revocable_minimum_permission(
    logged_page, fdg_url
):
    page = logged_page()
    open_demo(page, fdg_url)
    page.goto(page.url + "/assistant")
    run_assistant_flow(page, fdg_url)
