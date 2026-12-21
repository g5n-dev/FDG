"""Exercise issue routing and anonymous customer feedback against the Next.js export."""

from playwright.sync_api import expect


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def move(page, name, note):
    page.get_by_role("button", name=name).click()
    modal = page.get_by_role("dialog")
    modal.get_by_label("本次处理依据").fill(note)
    modal.get_by_role("button", name="记录并继续").click()


def test_agent_draft_receipt_and_case_history(logged_page, fdg_url):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#ai")
    page.locator("#propose select[name=sample_id]").select_option("MC-01")
    page.get_by_label("任务意图").fill("复核日期变动 <b>无执行权限</b>")
    page.get_by_role("button", name="生成受控界面").click()
    draft = page.locator("#surface form")
    expect(draft).to_contain_text("<b>无执行权限</b>")
    expect(draft.locator("b")).to_have_count(0)
    reason = "第二轮仍保存周六，导致第三轮复述的日期错误"
    draft.get_by_label("问题依据").fill(reason)
    with page.expect_response(
        lambda response: (
            response.request.method == "POST" and response.url.endswith("/actions")
        )
    ) as created:
        draft.get_by_role("button", name="确认创建问题单").click()
    case_id = created.value.json()["case_id"]
    receipt = page.get_by_role("link", name="追踪处理进度")
    expect(receipt).to_have_attribute("href", "#cases/" + case_id)
    fits(page)
    page.reload()
    expect(receipt).to_have_attribute("href", "#cases/" + case_id)
    expect(draft).to_have_count(0)
    receipt.click()
    issue = page.get_by_role("article")
    expect(issue).to_contain_text(case_id)
    expect(issue).to_contain_text(reason)
    expect(issue.get_by_role("link", name="查看原始证据")).to_have_attribute(
        "href", "#samples/MC-01"
    )
    note = "从第三轮回复向前核对日期状态"
    move(page, "转为诊断中", note)
    expect(issue).to_contain_text(note)
    page.reload()
    history = issue.get_by_role("listitem")
    expect(history).to_have_count(2)
    expect(history.first).to_contain_text(note)
    expect(history.last).to_contain_text(reason)
    expect(page.locator("[data-state]")).to_have_count(1)
    expect(page.locator("[data-state=diagnosis]")).to_have_count(1)
    fits(page)
    page.goto(fdg_url + "/#cases/not_mine")
    expect(page.get_by_role("main")).to_contain_text("未找到问题单")
    expect(issue).to_have_count(0)
    expect(page.get_by_role("main")).not_to_contain_text(reason)


def test_create_issue_search_transition_and_closure_guard(logged_page, fdg_url):
    operator = logged_page()
    operator.goto(fdg_url + "/#samples/MC-01")
    operator.get_by_role("link", name="新建问题单").click()
    expect(operator.get_by_label("问题标题")).to_have_value(
        "客服预约改期 · 日期与时刻核对"
    )
    operator.get_by_label("问题标题").fill("预约日期核对")
    operator.get_by_label("证据与影响").fill("第 2 轮用户要求推迟一天，日期未更新。")
    operator.get_by_role("button", name="创建问题单").click()
    issue = operator.get_by_role("article")
    expect(issue.get_by_role("heading", name="预约日期核对")).to_be_visible()
    expect(issue.get_by_role("link", name="查看原始证据")).to_have_attribute(
        "href", "#samples/MC-01"
    )
    fits(operator)
    move(operator, "转为诊断中", "正在核对服务轨迹")
    expect(issue).to_contain_text("正在核对服务轨迹")
    operator.get_by_label("问题状态").select_option("closed")
    expect(operator.get_by_role("heading", name="没有匹配的问题单")).to_be_visible()
    operator.get_by_role("button", name="查看全部问题").click()
    operator.get_by_label("检索问题").fill("MC-01")
    operator.get_by_role("button", name="搜索", exact=True).click()
    expect(issue.get_by_role("heading", name="预约日期核对")).to_be_visible()
    move(operator, "转为待验证", "完成诊断，申请复验")
    expect(issue).to_contain_text("完成诊断，申请复验")
    move(operator, "验证并关闭", "核对最近一次评测")
    expect(operator.get_by_role("dialog").get_by_role("alert")).to_contain_text(
        "关闭前须有建单后"
    )
    operator.get_by_role("button", name="取消").click()
    operator.reload()
    expect(issue).to_contain_text("完成诊断，申请复验")
    expect(issue.get_by_role("button", name="验证并关闭")).to_be_visible()
    operator.set_viewport_size({"width": 375, "height": 812})
    fits(operator)


def test_anonymous_feedback_receipt_and_single_followup(logged_page, fdg_url, browser):
    operator = logged_page()
    operator.goto(fdg_url + "/#samples/MC-01")
    operator.get_by_text("服务反馈链接", exact=True).click()
    operator.get_by_role("button", name="生成反馈链接").click()
    link = operator.get_by_label("服务反馈链接")
    expect(link).to_be_visible()
    url = link.input_value()
    assert url.startswith(fdg_url + "/#service/")
    context = browser.new_context(
        viewport={"width": 360, "height": 780}, locale="zh-CN"
    )
    try:
        visitor = context.new_page()
        visitor.goto(url)
        expect(visitor.get_by_role("heading", name="尚未提交")).to_be_visible()
        expect(visitor.get_by_role("radio", name="跳过")).to_be_checked()
        expect(visitor.locator("#sidebar")).to_have_count(0)
        fits(visitor)
        second = context.new_page()
        second.goto(url)
        expect(second.get_by_role("radio", name="跳过")).to_be_checked()
        visitor.get_by_role("radio", name="费劲").check()
        visitor.get_by_label("想补充的情况（选填）").fill("请帮我核对预约是否已提交。")
        visitor.get_by_label("还需要帮助，请继续跟进这件事").check()
        expect(visitor.get_by_label("这是另一件事，请单独跟进")).not_to_be_checked()
        visitor.get_by_role("button", name="提交", exact=True).click()
        expect(
            visitor.get_by_role("heading", name="已登记继续跟进的请求")
        ).to_be_visible()
        receipt = visitor.get_by_text("回执", exact=False).inner_text()
        expect(visitor.get_by_text("跟进进度 · 待核实")).to_be_visible()
        second.get_by_role("button", name="提交", exact=True).click()
        expect(second.get_by_text(receipt)).to_be_visible()
        visitor.reload()
        expect(visitor.get_by_text(receipt)).to_be_visible()
        fits(visitor)
        expect(visitor.get_by_role("button", name="提交")).to_have_count(0)
        operator.goto(fdg_url + "/#cases")
        expect(operator.locator("[data-state=new]")).to_have_count(1)
        move(operator, "转为诊断中", "内部复核记录，不在反馈链接中显示")
        expect(operator.get_by_role("article")).to_contain_text("内部复核记录")
        visitor.reload()
        expect(visitor.get_by_text("跟进进度 · 核实中")).to_be_visible()
        expect(visitor.locator("body")).not_to_contain_text("内部复核记录")
        fits(visitor)
    finally:
        context.close()
    operator.goto(fdg_url + "/#cases")
    expect(operator.locator("[data-state=diagnosis]")).to_have_count(1)
    issue = operator.get_by_role("article")
    expect(issue).to_contain_text("服务对象请求继续跟进")
    expect(issue).to_contain_text("请帮我核对预约是否已提交。")
