"""Test the full workspace through the browser, including the anonymous service page."""

import os
import pytest
from playwright.sync_api import expect

OBSERVE_MODEL_SESSION = True


def button(page, title):
    return page.get_by_role("button", name=title, exact=True)


def go(page, url, route, title):
    page.goto(url + "/#" + route)
    expect(page.get_by_role("heading", name=title, exact=True).first).to_be_visible()


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"), (
        page.url
    )


@pytest.mark.parametrize("width", [1440, 390])
def test_dashboard_to_alignment_evidence_and_insights(logged_page, fdg_url, width):
    page = logged_page(width=width)
    expect(page.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    expect(page.locator('#tenant option[value="jc"]')).to_have_text("智能客服运营")
    expect(page.locator('#tenant option[value="hl"]')).to_have_text("智能质检中心")
    expect(page.locator(".wb-top .context")).to_have_text("智能客服")
    fits(page)
    page.locator('.wb-view [href="#guide"]').first.click()
    expect(page.get_by_role("heading", name="流程指引")).to_be_visible()
    fits(page)
    go(page, fdg_url, "samples/MC-01", "数据与变异点")
    page.get_by_label("搜索样本").fill("指代")
    expect(page.locator("#matches")).to_contain_text("MC-01")
    button(page, "多轮变异点").click()
    page.get_by_label("仅看差异").check()
    diff = page.locator("#diff")
    expect(diff.locator("tbody tr")).to_have_count(1)
    expect(diff.locator("table")).to_contain_text("往后推一天，还是这个点。")
    expect(diff.locator("table")).to_contain_text("改到周日，还是上午九点。")
    button(page, "保存对齐版本").click()
    page.get_by_label("历史对齐版本").select_option("1")
    expect(diff).to_contain_text("历史快照 v1")
    expect(button(page, "保存对齐版本")).to_have_count(0)
    fits(page)
    button(page, "金标与评测").click()
    button(page, "运行评测").click()
    result = page.locator("#result")
    expect(result).to_contain_text("可判项通过 1 / 3")
    expect(result).to_contain_text("第 4 轮恢复")
    page.locator('select[name="mode"]').select_option("io")
    button(page, "运行评测").click()
    expect(result).to_contain_text("证据覆盖 2 / 3")
    expect(result).to_contain_text("未知 1")
    expect(page.locator("#history details")).to_have_count(2)
    button(page, "对比共同可判项").click()
    pair = page.locator("[data-comparison]")
    expect(pair).to_contain_text("共同可判 2 项")
    expect(pair).to_contain_text("仅 A 可判 1")
    expect(pair).to_contain_text("A 通过 1 / 2")
    expect(pair).to_contain_text("B 通过 1 / 2")
    fits(page)
    go(page, fdg_url, "insights", "评测与分析")
    expect(page.locator("#sum")).to_contain_text("2 次运行，涉及 1 条不同样本")
    page.get_by_label("选择评测范围").select_option("io")
    expect(page.locator("#runs")).to_contain_text("66.7%")
    button(page, "明细").click()
    expect(page.locator("dialog")).to_contain_text("仅评价对外可见的数据")
    fits(page)


def test_dimension_preview_is_not_counted_until_persisted(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "samples/MC-01/eval", "数据与变异点")
    button(page, "运行评测").click()
    expect(page.locator("#result")).to_contain_text("可判项通过 1 / 3")
    page.locator('input[value="日期"]').uncheck()
    button(page, "预览判定").click()
    expect(page.locator("#result")).to_contain_text("预览 · 未保存")
    expect(page.locator("#result")).to_contain_text("可判项通过 3 / 3")
    expect(page.locator("#history details")).to_have_count(1)
    button(page, "运行评测").click()
    expect(page.locator("#history details")).to_have_count(2)
    expect(page.locator("#result")).to_contain_text("仅部分字段")
    button(page, "对比共同可判项").click()
    expect(page.locator("[data-comparison]")).to_contain_text("断言字段")
    page.reload()
    expect(page.locator("#history details")).to_have_count(2)
    expect(page.locator("#history details").last).to_contain_text("通过 1 / 3")
    fits(page)


def test_agent_surface_creates_only_one_case_and_retains_history(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "ai", "AI 委托")
    page.locator("#propose select[name=sample_id]").select_option("MC-01")
    page.get_by_label("任务意图").fill("复核日期变动 <b>无执行权限</b>")
    button(page, "生成受控界面").click()
    expect(page.locator("#surface form")).to_contain_text("<b>无执行权限</b>")
    expect(page.locator("#surface form b")).to_have_count(0)
    page.get_by_label("问题依据").fill("第二轮状态保留了周六，影响复述")
    button(page, "确认创建问题单").click()
    receipt = page.get_by_role("link", name="追踪处理进度")
    expect(receipt).to_be_visible()
    fits(page)
    page.reload()
    receipt.click()
    expect(page.locator(".wb-view")).to_contain_text("第二轮状态保留了周六")
    button(page, "转为诊断中").click()
    page.get_by_label("本次处理依据").fill("从第三轮向前核对状态")
    button(page, "记录并继续").click()
    expect(page.locator(".wb-event")).not_to_have_count(1)
    expect(page.locator(".wb-view")).to_contain_text("从第三轮向前核对状态")
    expect(page.locator("[data-state]")).to_have_count(1)
    fits(page)
    go(page, fdg_url, "cases/not_mine", "问题跟进")
    expect(page.locator(".wb-view")).to_contain_text("找不到该问题单")
    expect(page.locator(".wb-view")).not_to_contain_text("第二轮状态保留了周六")


def test_grant_revoke_and_clear_one_time_secret(logged_page, fdg_url):
    page = logged_page()
    go(page, fdg_url, "ai", "AI 委托")
    page.locator("#grant").click()
    page.get_by_label("用途").fill("周期性概览")
    button(page, "签发限时密钥").click()
    dialog = page.locator("#promptBox")
    expect(dialog.get_by_text("密钥仅显示一次")).to_be_visible()
    key = dialog.locator("pre").inner_text()
    assert len(key) > 30
    request = page.context.request
    headers = {"Authorization": "Bearer " + key}
    assert request.get(fdg_url + "/api/agent/tools", headers=headers).status == 200
    button(page, "关闭").click()
    expect(dialog.locator("pre")).to_have_count(0)
    assert key not in page.content()
    button(page, "撤销授权").click()
    button(page, "确认撤销").click()
    expect(page.locator(".wb-view")).to_contain_text("已撤销")
    assert request.get(fdg_url + "/api/agent/tools", headers=headers).status == 401


def test_customer_minimal_feedback_followup_without_backoffice(
    browser, logged_page, fdg_url
):
    page = logged_page()
    go(page, fdg_url, "samples/MC-01", "数据与变异点")
    page.locator("#link").click()
    button(page, "生成链接").click()
    url = page.locator("#promptBox a").get_attribute("href")
    assert url.startswith(fdg_url + "/#service/")
    with browser.new_context(viewport={"width": 375, "height": 800}) as context:
        customer = context.new_page()
        customer.goto(url)
        expect(customer.get_by_text("这次办理费劲吗？")).to_be_visible()
        assert "MC-01" not in customer.content()
        assert "往后推一天" not in customer.content()
        customer.get_by_label("费劲", exact=True).check()
        customer.get_by_label("还需要帮助", exact=False).check()
        expect(customer.get_by_label("这是另一件事，请单独跟进")).not_to_be_checked()
        customer.locator("textarea").fill("时间还没有确认")
        button(customer, "提交").click()
        expect(customer.get_by_text("已登记继续跟进的请求")).to_be_visible()
        fits(customer)
        customer.reload()
        expect(customer.get_by_text("已登记继续跟进的请求")).to_be_visible()
        expect(customer.get_by_text("跟进进度 · 待核实")).to_be_visible()
        expect(button(customer, "提交")).to_have_count(0)
    go(page, fdg_url, "insights", "评测与分析")
    expect(page.locator(".wb-view")).to_contain_text("请求继续跟进 1 条")
    expect(page.locator(".wb-view")).to_contain_text("时间还没有确认")
    go(page, fdg_url, "cases", "问题跟进")
    expect(page.locator("[data-state]")).to_have_count(1)


def test_admin_new_workspace_roles_and_revocation(logged_page, fdg_url, browser):
    page = logged_page("admin")
    page.locator("#newWorkspace").click()
    page.get_by_label("租户名称").fill("江南零售")
    page.get_by_label("行业模板").select_option("零售")
    page.get_by_label("接入范围").select_option("full")
    button(page, "创建并进入").click()
    expect(page.locator(".wb-view")).to_contain_text("江南零售")
    expect(page.locator(".wb-view")).to_contain_text("订单系统")
    button(page, "添加成员").click()
    page.get_by_label("登录名").fill("new_ops")
    page.get_by_label("姓名").fill("新成员")
    page.get_by_label("当前租户角色").select_option("fde")
    button(page, "添加").click()
    secret = page.locator("#promptBox pre")
    expect(secret).to_be_visible()
    password = secret.inner_text()
    button(page, "关闭").click()
    expect(secret).to_have_count(0)
    expect(page.locator(".wb-view")).to_contain_text("新成员")
    with browser.new_context() as context:
        other = context.new_page()
        other.goto(fdg_url)
        other.get_by_label("账号", exact=True).fill("new_ops")
        other.get_by_label("密码", exact=True).fill(password)
        other.get_by_role("button", name="登录").click()
        expect(other.locator(".wb-view")).to_contain_text("江南零售")
        expect(other.locator("#tenant option")).to_have_count(1)
        expect(other.locator(".wb-view")).not_to_contain_text("MC-01")
        button(page, "移除").click()
        button(page, "确认移除").click()
        expect(page.locator(".wb-view")).not_to_contain_text("新成员")
        other.reload()
        expect(other.get_by_role("heading", name="登录 FDG")).to_be_visible()


@pytest.mark.parametrize("width", [1440, 320])
def test_business_modeling_matches_current_workspace_and_sample(logged_page, width):
    page = logged_page(width=width)
    main = page.locator("main")
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    nav = page.locator(".wb-side nav")
    assert nav.locator("a").all_text_contents()[:4] == [
        "FDE 大盘",
        "项目交付",
        "业务建模",
        "流程指引",
    ]
    expect(nav.locator('a[href^="#voice"]')).to_have_count(0)
    entry = main.get_by_role("link", name="业务建模", exact=True)
    with (
        page.expect_response("**/api/capabilities/catalog") as catalog,
        page.expect_response("**/api/dashboard") as dashboard,
    ):
        entry.click()
    expect(main.locator("h1")).to_have_text("业务建模")
    expect(nav.locator('a[aria-current="page"]')).to_have_text("业务建模")
    for name in ("目标系统", "业务证据", "验收标准"):
        expect(main.get_by_role("heading", name=name, exact=True)).to_be_visible()
    for target in catalog.value.json()["targets"]:
        expect(main).to_contain_text(target["name"])
    expect(main).to_contain_text("业务工单与预约结果")
    for path in ("connections", "ontology", "rubrics", "optimization/flows"):
        expect(main.locator(f'a[href="#{path}"]')).to_be_visible()
    fits(page)
    sample = dashboard.value.json()["samples"][0]
    proof = main.locator(f'a[href="#ontology/{sample["id"]}"]')
    expect(proof).to_contain_text(sample["title"])
    assert proof.bounding_box()["height"] >= 44
    proof.focus()
    page.keyboard.press("Enter")
    expect(main.locator('[name="selected"]')).to_have_value(sample["id"])
    page.go_back()
    expect(main.locator("h1")).to_have_text("业务建模")
    page.reload()
    expect(proof).to_be_visible()
    page.get_by_label("切换租户", exact=True).select_option("hl")
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    entry.click()
    expect(main.locator("h1")).to_have_text("业务建模")
    expect(main).to_contain_text("智能质检中心")
    expect(main).not_to_contain_text("业务工单与预约结果")
    expect(main.locator('a[href="#optimization/flows"]')).to_have_count(0)
    fits(page)
    main.locator('a[href="#dashboard"]').click()
    expect(main.locator("h1")).to_have_text("FDE 大盘")


def test_business_modeling_read_recovery_and_role_boundary(logged_page, fdg_url):
    page = logged_page(width=390)
    main = page.locator("main")
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    page.route(
        "**/api/capabilities/catalog",
        lambda r: r.fulfill(status=503, json={"detail": "暂时无法核对目标"}),
        times=1,
    )
    page.goto(fdg_url + "/#modeling")
    expect(main).to_contain_text("暂时无法核对目标")
    expect(main.locator('a[href^="#ontology"]')).to_have_count(0)
    button(page, "重试").click()
    expect(main.locator("h1")).to_have_text("业务建模")
    expect(main).to_contain_text("业务工单与预约结果")
    admin = logged_page("admin")
    expect(admin.locator('.wb-side [href="#modeling"]')).to_have_count(0)
    admin.goto(fdg_url + "/#modeling")
    expect(admin).to_have_url(fdg_url + "/#workspace")
    expect(admin.locator("main h1")).not_to_have_text("业务建模")


@pytest.mark.parametrize("width", [1440, 320])
def test_native_portfolio_distribution_preserves_scope_and_denominators(
    logged_page, width
):
    page = logged_page(width=width)
    main = page.locator("main")
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    read = []

    def unequal_groups(route):
        response = route.fetch()
        report = response.json()
        one, two = report["portfolio"]
        one.update(name="同名", industry="零售", samples=2, known=1, gold=0)
        two.update(name="同名", industry="零售", samples=8, known=8, gold=4)
        one.update(pending=0, evaluations=0, open=2, runs=1)
        two.update(pending=None, evaluations=2, open=1, runs=4)
        read.append(report)
        route.fulfill(response=response, json=report)

    page.route("**/api/dashboard", unequal_groups)
    page.reload()
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    assert len(read) == 1
    chart = main.get_by_role("region", name="指标分析")
    expect(chart).to_be_visible()
    scope = chart.get_by_label("统计范围")
    metric = chart.get_by_label("分析指标")
    axis = chart.get_by_label("分组维度")
    scope.select_option(label="全部授权租户")
    metric.select_option(label="时点证据覆盖率")
    axis.select_option(label="按租户")
    expect(chart).to_contain_text("同名 · jc")
    expect(chart).to_contain_text("同名 · hl")
    expect(chart).to_contain_text("50%")
    expect(chart).to_contain_text("100%")
    axis.select_option(label="按行业")
    expect(chart.locator("li")).to_have_count(1)
    expect(chart.locator("li")).to_contain_text("零售")
    expect(chart.locator("li")).to_contain_text("90%")
    expect(chart.locator("li")).to_contain_text("9 / 10")
    metric.select_option(label="金标覆盖率")
    expect(chart.locator("li")).to_contain_text("40%")
    axis.select_option(label="按接入范围")
    metric.select_option(label="专家待收")
    expect(chart.locator("li").filter(has_text="全轨迹")).to_contain_text("0 份")
    expect(chart.locator("li").filter(has_text="仅输入输出")).to_contain_text("未提供")
    for label, total in (
        ("样本量", "10 条"),
        ("评测次数", "2 次"),
        ("待跟进问题", "3 个"),
        ("调优任务", "5 项"),
    ):
        metric.select_option(label=label)
        expect(chart.locator("output")).to_contain_text(total)
    scope.select_option(label="当前租户")
    expect(chart.locator("li")).to_have_count(1)
    expect(chart.locator("output")).to_contain_text("1 项")
    expect(chart).not_to_contain_text("仅输入输出")
    assert len(read) == 1
    fits(page)
    for select in (scope, metric, axis):
        assert select.bounding_box()["height"] >= 44


@pytest.mark.parametrize("width", [1440, 390])
def test_voice_sample_needs_evidence_even_with_complete_transcript(
    logged_page, fdg_url, width, monkeypatch
):
    import os
    from pathlib import Path

    from fdg import voice_calls
    from tests.test_voice_calls import payload

    page = logged_page(width=width)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}

    def post(path, data):
        response = page.request.post(fdg_url + path, headers=headers, data=data)
        assert response.ok, response.text()
        return response.json()

    contract = post("/api/voice/projects/demo", {})
    # Keep the same synthetic sample reference across viewport comparisons.
    uid = voice_calls.uid
    monkeypatch.setattr(
        voice_calls,
        "uid",
        lambda prefix: "voice_logistics" if prefix == "voice_" else uid(prefix),
    )
    sid = post("/api/voice/calls", payload(contract))["sample_id"]
    pending = page.request.get(fdg_url + "/api/samples?filter=missing", headers=headers)
    assert pending.ok
    missing = {row["id"]: row["meta"] for row in pending.json()}
    assert missing[sid]["complete"] is True and missing[sid]["status"] == "UNKNOWN"
    assert "MC-01" not in missing

    go(page, fdg_url, "samples/" + sid, "数据与变异点")
    voice = page.locator("#matches a.on")
    expect(voice).to_contain_text(sid)
    known = page.locator('#matches a[href="#samples/MC-01"]')
    expect(known).to_contain_text("MC-01")
    expect(known).not_to_contain_text("待补证")
    page.get_by_label("搜索样本").fill("物流咨询")
    expect(page.locator("#matches a")).to_have_count(1)
    fits(page)
    if dest := os.environ.get("FDG_TEST_SCREENSHOTS"):
        page.screenshot(
            path=Path(dest) / f"voice-missing-{width}.png", animations="disabled"
        )
    assert "待补证" in voice.inner_text()
    page.reload()
    expect(voice).to_contain_text("待补证")
    fits(page)


@pytest.mark.parametrize("width", [320, 1440])
def test_native_discovery_keeps_simulation_out_of_enterprise_evidence(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_cap_browser import save

    page = logged_page(width=width)
    main = page.locator("main")
    reads = []
    page.on(
        "request", lambda req: reads.append(req) if "/discovery" in req.url else None
    )
    main.get_by_role("link", name="业务建模", exact=True).click()
    enterprise = main.get_by_role("region", name="企业与业务系统")
    expect(enterprise).to_contain_text("企业租户 · 智能客服运营")
    expect(enterprise).to_contain_text("2 套业务系统")
    assert not reads
    discover = button(enterprise, "模拟授权并发现系统")
    expect(discover).to_be_in_viewport()
    assert discover.bounding_box()["height"] >= 44
    discover.focus()
    with page.expect_response("**/api/capabilities/discovery/preview") as reply:
        page.keyboard.press("Enter")
    assert reply.value.ok and reply.value.json()["complete"]
    assert len(reads) == 1 and reads[0].post_data_json == {
        "tenant": "jc",
        "platform": "suite",
    }
    simulated = enterprise.get_by_role("region", name="模拟平台模型草稿")
    expect(simulated).to_contain_text("3 套系统 · 2 个域名")
    for app in reply.value.json()["systems"]:
        card = simulated.get_by_role("region", name=app["name"], exact=True)
        for value in (app["id"], app["domain"], *app["paths"], *app["basis"]):
            expect(card).to_contain_text(value)
        for field in app["fields"]:
            expect(card).to_contain_text(field["key"])
    for candidate in reply.value.json()["candidates"]:
        expect(simulated).to_contain_text(candidate["basis"])
    expect(simulated).to_contain_text("候选关系 · 待核对")
    expect(enterprise).to_contain_text("2 套业务系统")
    fits(page)
    enterprise.get_by_label("模拟授权范围").select_option("partial")
    expect(simulated).to_have_count(0)
    assert len(reads) == 1
    discover.click()
    expect(simulated).to_contain_text("部分目录")
    expect(simulated).to_contain_text("2 套系统")
    expect(simulated).to_contain_text("缺少第 2 页")
    expect(simulated).not_to_contain_text("工单中心")
    assert len(reads) == 2 and reads[1].post_data_json["platform"] == "partial"
    button(enterprise, "生成模型草稿").click()
    draft = enterprise.get_by_role("region", name="只读模型草稿")
    expect(draft).to_contain_text("暂无可归属的授权样本")
    expect(draft).not_to_contain_text("0 / 0")
    expect(simulated).to_contain_text("部分目录")
    assert len(reads) == 3 and reads[2].method == "GET"
    enterprise.get_by_role("link", name="接入数据", exact=True).click()
    page.locator("#cap-source select[name=target]").select_option("booking")
    path = tmp_path / "预约回执.csv"
    path.write_text(
        "编号,用户输入,回复,回复时间,业务状态,发生时间,可见时间,规则版本\n"
        "A01,预约,预约成功,2026-12-19T10:00:00Z,待确认,2026-12-19T09:50:00Z,2026-12-19T09:59:00Z,R1\n"
        "A02,预约,处理中,2026-12-19T10:01:00Z,,,,R1\n",
        encoding="utf-8-sig",
    )
    page.get_by_label("选择文件", exact=True).set_input_files(path)
    button(page, "探测字段").click()
    page.locator("select[name=request_id]").select_option("编号")
    button(page, "更新预览").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    save(page)
    go(page, fdg_url, "modeling", "业务建模")
    expect(simulated).to_have_count(0)
    with page.expect_response("**/api/capabilities/discovery") as report:
        button(enterprise, "生成模型草稿").click()
    result = report.value.json()
    sample = next(s for s in result["systems"] if s["id"] == "booking")
    assert (sample["samples"], sample["evidence"]) == (2, 1)
    expect(enterprise).to_contain_text(f"{result['unassigned']} 条样本未归属")
    expect(draft).to_contain_text("回复时点可核对的回执 1 / 2")
    for item in sample["fields"] + sample["steps"]:
        expect(
            draft.get_by_role("listitem").filter(has_text=item["label"]).first
        ).to_contain_text(f"{item['count']} / 2")
    expect(draft).to_contain_text(sample["gaps"][0])
    fits(page)
    other = enterprise.get_by_role("button", name="客服平台")
    other.click()
    expect(other).to_have_attribute("aria-pressed", "true")
    expect(draft).not_to_contain_text("1 / 2")
    expect(draft).to_contain_text("暂无可归属的授权样本")
    expect(other).to_be_focused()
    enterprise.get_by_role("link", name="查看系统配置").click()
    expect(main.locator("h1")).to_have_text("租户与目标系统")
    page.go_back()
    expect(enterprise).to_be_visible()
    expect(draft).to_have_count(0)
    page.get_by_label("切换租户", exact=True).select_option("hl")
    expect(main.locator("h1")).to_have_text("FDE 大盘")
    main.get_by_role("link", name="业务建模", exact=True).click()
    expect(enterprise).to_contain_text("智能质检中心")
    expect(discover).to_have_count(0)
    expect(button(enterprise, "生成模型草稿")).to_have_count(0)
    expect(enterprise).not_to_contain_text("业务工单与预约结果")
    fits(page)
    assert len(reads) == 4


def test_native_discovery_rejects_mixed_receipts_and_retries_without_old_draft(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    go(page, fdg_url, "modeling", "业务建模")
    area = page.get_by_role("region", name="企业与业务系统")
    start = button(area, "模拟授权并发现系统")
    expect(start).to_be_visible()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    start.click()
    expect(draft).to_be_visible()

    def mix(route):
        response = route.fetch()
        data = response.json()
        data["tenant"] = "other"
        data["systems"][0]["name"] = "无关系统"
        route.fulfill(response=response, json=data)

    page.route("**/api/capabilities/discovery/preview", mix, times=1)
    start.click()
    expect(area.get_by_role("alert")).to_contain_text("目录")
    expect(draft).to_have_count(0)
    expect(area).not_to_contain_text("无关系统")
    button(area, "重试").click()
    expect(draft).to_be_visible()
    actual = area.get_by_role("region", name="只读模型草稿")
    button(area, "生成模型草稿").click()
    expect(actual).to_be_visible()
    page.route(
        "**/api/capabilities/discovery",
        lambda route: route.fulfill(status=503, json={"detail": "暂时无法生成草稿"}),
        times=1,
    )
    button(area, "重新生成").click()
    expect(area.get_by_role("alert")).to_contain_text("暂时无法生成草稿")
    expect(actual).to_have_count(0)
    expect(draft).to_be_visible()
    button(area, "重试").click()
    expect(actual).to_be_visible()
    page.reload()
    expect(start).to_be_visible()
    expect(actual).to_have_count(0)
    expect(draft).to_have_count(0)


@pytest.mark.parametrize("fault", ["pages", "domain", "tenant"])
def test_native_discovery_missing_scope_requires_new_read(logged_page, fdg_url, fault):
    page = logged_page(width=390)
    go(page, fdg_url, "modeling", "业务建模")
    area = page.get_by_role("region", name="企业与业务系统")
    actual = fault == "tenant"
    endpoint = "/api/capabilities/discovery" + ("" if actual else "/preview")
    action = "生成模型草稿" if actual else "模拟授权并发现系统"
    draft = area.get_by_role(
        "region", name="只读模型草稿" if actual else "模拟平台模型草稿"
    )
    touched = []

    def omit(route):
        response = route.fetch()
        data = response.json()
        if fault == "domain":
            assert data["candidates"][0].pop("from_domain")
        else:
            assert data.pop(fault)
        touched.append(fault)
        route.fulfill(response=response, json=data)

    page.route("**" + endpoint, omit, times=1)
    button(area, action).click()
    expect(area.get_by_role("alert")).to_be_visible()
    assert touched == [fault]
    expect(draft).to_have_count(0)
    button(area, "重试").click()
    expect(draft).to_be_visible()


def test_native_discovery_distinguishes_same_id_on_two_domains(logged_page, fdg_url):
    page = logged_page(width=320)
    go(page, fdg_url, "modeling", "业务建模")
    area = page.get_by_role("region", name="企业与业务系统")
    area.get_by_label("模拟授权范围").select_option("branches")
    with page.expect_response("**/api/capabilities/discovery/preview") as reply:
        button(area, "模拟授权并发现系统").click()
    assert reply.value.ok
    report = reply.value.json()
    preview = area.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("4 套系统")
    systems = {(s["domain"], s["id"]): s for s in report["systems"]}
    assert len(systems) == 4
    assert len([k for k in systems if k[1] == "service"]) == 2
    for entry in systems.values():
        app = preview.get_by_role("region", name=entry["name"], exact=True)
        expect(app).to_contain_text(entry["domain"])
        expect(app).to_contain_text(entry["suggestion"]["label"])
        for signal in entry["suggestion"]["signals"]:
            expect(app).to_contain_text(signal)
    assert report["candidates"]
    for link in report["candidates"]:
        left = systems[link["from_domain"], link["from"]]
        right = systems[link["to_domain"], link["to"]]
        pair = (
            preview.get_by_role("listitem")
            .filter(has_text=left["name"] + " 与 " + right["name"])
            .filter(has_text=link["field"])
        )
        expect(pair).to_contain_text(left["domain"])
        expect(pair).to_contain_text(right["domain"])
    fits(page)


@pytest.mark.parametrize("fault", ["no_systems", "lost_pair", "duplicate_pair"])
def test_native_catalog_never_marks_truncated_content_complete(logged_page, fault):
    page = logged_page(width=390)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    preview = area.get_by_role("region", name="模拟平台模型草稿")
    observed = []

    def truncate(route):
        original = route.fetch()
        payload = original.json()
        assert payload["complete"] and len(payload["systems"]) == 3
        assert len(payload["candidates"]) == 2
        if fault == "no_systems":
            payload.update(systems=[], candidates=[])
        elif fault == "lost_pair":
            payload["candidates"].pop()
        else:
            payload["candidates"][1] = payload["candidates"][0]
        observed.append(fault)
        route.fulfill(response=original, json=payload)

    page.route("**/api/capabilities/discovery/preview", truncate, times=1)
    button(area, "模拟授权并发现系统").press("Enter")
    alert = area.get_by_role("alert")
    expect(alert.or_(preview).first).to_be_visible()
    assert observed == [fault]
    expect(preview).to_have_count(0, timeout=1200)
    expect(alert).to_contain_text("目录与当前模拟授权不一致")
    button(alert, "重试").press("Enter")
    expect(preview).to_contain_text("3 套系统")
    expect(preview.get_by_role("listitem")).to_have_count(2)
    fits(page)


@pytest.mark.parametrize("width", [1440, 320])
def test_native_model_same_domain_instances_keep_their_own_pairs(logged_page, width):
    page = logged_page(width=width)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    scope = area.get_by_label("模拟授权范围")
    expect(scope.locator('option[value="shared"]')).to_have_text(
        "同域多实例", timeout=1500
    )
    scope.select_option("shared")
    action = button(area, "模拟授权并发现系统")
    action.focus()
    with page.expect_response("**/api/capabilities/discovery/preview") as response:
        page.keyboard.press("Enter")
    report = response.value.json()
    assert report["complete"] and report["tenant"] == "jc"
    preview = area.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("4 套系统 · 1 个域名")
    expect(preview).to_contain_text(report["model_version"])
    expect(preview).to_contain_text("未保存")
    expect(preview.get_by_role("listitem")).to_have_count(2)
    for instance, label in [("north", "北区"), ("south", "南区")]:
        group = preview.get_by_role("group", name=label, exact=True)
        expect(group).to_contain_text(instance)
        expected = [x for x in report["systems"] if x["instance_id"] == instance]
        assert {x["id"] for x in expected} == {"service", "quality"}
        for item in expected:
            card = group.get_by_role("region", name=item["name"], exact=True)
            expect(card).to_contain_text(item["domain"])
            expect(card).to_contain_text(item["id"])
        link = preview.get_by_role("listitem").filter(has_text=label)
        expect(link).to_have_count(1)
        expect(link).to_contain_text("conversation_id")
        expect(link).not_to_contain_text("北区" if label == "南区" else "南区")
    for value, hidden in [("北区", "南区"), ("南区", "北区")]:
        pick = button(preview, value)
        assert pick.bounding_box()["height"] >= 44
        pick.press("Enter")
        expect(pick).to_have_attribute("aria-pressed", "true")
        expect(preview.get_by_role("group", name=hidden, exact=True)).to_have_count(0)
        expect(preview.get_by_role("listitem")).to_have_count(1)
        expect(preview.get_by_role("listitem")).to_contain_text(value)
        expect(preview).to_contain_text("显示 2 / 4 套系统")
        fits(page)
    button(preview, "全部实例").click()
    expect(preview.get_by_role("listitem")).to_have_count(2)
    fits(page)
    scope.select_option("partial")
    expect(preview).to_have_count(0)
    action.click()
    expect(preview).to_contain_text("部分目录")
    expect(preview).not_to_contain_text(report["model_version"])
    expect(preview).not_to_contain_text("北区")
    fits(page)


@pytest.mark.parametrize("fault", ["duplicate_page", "mixed_version", "wrong_instance"])
def test_native_manifest_and_model_recover_together(logged_page, fault):
    page = logged_page(width=390)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    observed = []
    endpoint = "**/api/capabilities/discovery/preview"

    def mismatch(route):
        original = route.fetch()
        data = original.json()
        assert data["complete"] and len(data["manifest"]) == 2
        first, second = data["manifest"]
        if fault == "mixed_version":
            second["version"] = (
                "000000000000" if first["version"] != "000000000000" else "111111111111"
            )
        elif fault == "duplicate_page":
            second["page"] = first["page"]
        else:
            second["entries"][0]["instance_id"] = "unrelated"
        observed.append(fault)
        route.fulfill(response=original, json=data)

    action = button(area, "模拟授权并发现系统")
    with page.expect_response(endpoint) as response:
        action.click()
    original = response.value.json()
    expect(draft).to_contain_text("3 套系统")
    page.route(endpoint, mismatch, times=1)
    with page.expect_response(endpoint):
        action.click()
    alert = area.get_by_role("alert")
    expect(alert.or_(draft).first).to_be_visible()
    assert observed == [fault]
    expect(draft).to_have_count(0, timeout=1200)
    expect(alert).to_contain_text("目录与当前模拟授权不一致")
    with page.expect_response(endpoint) as valid:
        button(alert, "重试").click()
    assert valid.value.json() == original
    expect(draft).to_contain_text(original["model_version"])
    fits(page)


def test_native_catalog_filters_reset_after_mixed_workspace_reply(logged_page):
    page = logged_page(width=390)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    selector = area.get_by_label("模拟授权范围")
    expect(selector.locator('[value="shared"]')).to_have_count(1, timeout=1200)
    selector.select_option("shared")
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    endpoint = "**/api/capabilities/discovery/preview"
    requests = []
    page.on(
        "request",
        lambda req: (
            requests.append(req.post_data_json)
            if req.url.endswith("/discovery/preview")
            else None
        ),
    )
    action = button(area, "模拟授权并发现系统")
    action.click()
    button(draft, "南区").click()
    expect(draft.get_by_role("listitem")).to_have_count(1)
    assert requests == [{"tenant": "jc", "platform": "shared"}]
    altered = []

    def cross_scope(route):
        original = route.fetch()
        data = original.json()
        left, right = data["candidates"]
        assert left["from_instance"] != right["from_instance"]
        left["to_instance"] = right["to_instance"]
        altered.append(True)
        route.fulfill(response=original, json=data)

    page.route(endpoint, cross_scope, times=1)
    action.click()
    alert = area.get_by_role("alert")
    expect(alert).to_contain_text("目录与当前模拟授权不一致")
    assert altered == [True]
    expect(draft).to_have_count(0)
    button(alert, "重试").click()
    expect(button(draft, "全部实例")).to_have_attribute("aria-pressed", "true")
    expect(draft.get_by_role("listitem")).to_have_count(2)
    assert len(requests) == 3
    fits(page)


@pytest.mark.parametrize("loss", ["missing_target", "duplicate_entry", "no_pages"])
def test_native_model_requires_received_pages_and_bound_targets(
    logged_page, fdg_url, loss
):
    page = logged_page(width=320)
    go(page, fdg_url, "modeling", "业务建模")
    area = page.get_by_role("region", name="企业与业务系统")
    preview = loss != "missing_target"
    endpoint = "**/api/capabilities/discovery" + ("/preview" if preview else "")
    draft = area.get_by_role(
        "region", name="模拟平台模型草稿" if preview else "只读模型草稿"
    )
    touched = []

    def damage(route):
        reply = route.fetch()
        data = reply.json()
        if loss == "missing_target":
            assert len(data["systems"]) >= 2
            assert data["systems"].pop()["kind"] != "result"
        elif loss == "no_pages":
            data.update(
                complete=False,
                manifest=[],
                systems=[],
                candidates=[],
                gaps=["本次未取得任何页"],
            )
            data["pages"]["received"] = []
        else:
            entries = data["manifest"][0]["entries"]
            entries.append(entries[0])
        touched.append(loss)
        route.fulfill(response=reply, json=data)

    page.route(endpoint, damage, times=1)
    button(area, "模拟授权并发现系统" if preview else "生成模型草稿").click()
    alert = area.get_by_role("alert")
    expect(alert.or_(draft).first).to_be_visible()
    assert touched == [loss]
    expect(draft).to_have_count(0, timeout=900)
    button(alert, "重试").click()
    expect(draft).to_be_visible()
    fits(page)


@pytest.mark.parametrize("width", [320, 1440])
def test_native_chat_edits_cards_and_links_without_changing_scan(logged_page, width):
    page = logged_page(width=width)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    area.get_by_label("模拟授权范围").select_option("shared")
    with page.expect_response("**/api/capabilities/discovery/preview") as reply:
        button(area, "模拟授权并发现系统").click()
    scanned = reply.value.json()
    preview = area.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("4 套系统")
    message = preview.get_by_label("对话调整草稿", exact=True)
    expect(message).to_be_visible(timeout=1200)
    writes = []
    page.on(
        "request",
        lambda req: writes.append(req.url) if req.method != "GET" else None,
    )
    apply = button(preview, "应用调整")
    undo = button(preview, "撤销上一步")
    reset = button(preview, "恢复扫描结果")
    for control in (message, apply, undo, reset):
        assert control.bounding_box()["height"] >= 44
    expect(undo).to_be_disabled()
    expect(reset).to_be_disabled()
    north = preview.get_by_role("group", name="北区", exact=True)
    south = preview.get_by_role("group", name="南区", exact=True)
    renamed = south.get_by_role("region", name="售后中心", exact=True)
    message.fill("把南区客服改名为售后中心")
    message.press("Enter")
    expect(renamed).to_be_visible()
    expect(north).to_contain_text("智能客服")
    expect(north).not_to_contain_text("售后中心")
    links = preview.get_by_role("listitem")
    expect(links.filter(has_text="南区")).to_contain_text("售后中心")
    expect(links.filter(has_text="北区")).not_to_contain_text("售后中心")
    expect(preview).to_contain_text(scanned["model_version"])
    fits(page)
    button(preview, "南区").click()
    message.fill("把售后中心的类型改为工单管理")
    apply.click()
    expect(renamed).to_contain_text("工单管理")
    expect(renamed).to_contain_text("AI 类型建议 · 智能客服")
    message.fill("取消售后中心和质检的关联")
    message.press("Enter")
    expect(links).to_have_count(0)
    expect(preview).to_contain_text("显示 2 / 4 套系统 · 0 条候选")
    fits(page)
    undo.press("Enter")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("售后中心")
    expect(renamed).to_contain_text("工单管理")
    button(preview, "全部实例").click()
    expect(links).to_have_count(2)
    reset.click()
    expect(renamed).to_have_count(0)
    expect(south).to_contain_text("智能客服")
    expect(south).not_to_contain_text("工单管理")
    expect(undo).to_be_disabled()
    expect(reset).to_be_disabled()
    assert not writes
    fits(page)


def test_native_chat_disambiguates_and_discards_stale_choices(logged_page):
    page = logged_page(width=390)
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    scope = area.get_by_label("模拟授权范围")
    scope.select_option("shared")
    scan = button(area, "模拟授权并发现系统")
    scan.click()
    preview = area.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("4 套系统")
    message = preview.get_by_label("对话调整草稿", exact=True)
    expect(message).to_be_visible(timeout=1200)
    choices = preview.get_by_role("group", name="选择要调整的对象")
    north = preview.get_by_role("group", name="北区", exact=True)
    south = preview.get_by_role("group", name="南区", exact=True)
    message.fill("把客服改名为售后中心")
    message.press("Enter")
    expect(choices.get_by_role("button")).to_have_count(2)
    expect(button(preview, "撤销上一步")).to_be_disabled()
    expect(preview.get_by_role("region", name="售后中心")).to_have_count(0)
    choices.get_by_role("button").filter(has_text="南区").press("Enter")
    expect(south.get_by_role("region", name="售后中心")).to_be_visible()
    expect(north).not_to_contain_text("售后中心")
    button(preview, "恢复扫描结果").click()
    message.fill("把客服改名为售后中心")
    message.press("Enter")
    expect(choices.get_by_role("button")).to_have_count(2)
    button(preview, "北区").click()
    expect(choices).to_have_count(0)
    expect(message).to_have_value("")
    message.fill("把南区客服改名为售后中心")
    message.press("Enter")
    expect(button(preview, "撤销上一步")).to_be_disabled()
    button(preview, "全部实例").click()
    expect(preview.get_by_role("region", name="售后中心")).to_have_count(0)
    message.fill("把南区客服改名为售后中心")
    message.press("Enter")
    expect(south).to_contain_text("售后中心")
    scan.click()
    expect(button(preview, "撤销上一步")).to_be_disabled()
    expect(preview).not_to_contain_text("售后中心")
    scope.select_option("partial")
    expect(message).to_have_count(0)
    scan.click()
    expect(preview).to_contain_text("部分目录")
    expect(button(preview, "撤销上一步")).to_be_disabled()
    page.reload()
    expect(scan).to_be_visible()
    expect(message).to_have_count(0)
    fits(page)


def native_personal_draft(page):
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    area.get_by_label("模拟授权范围").select_option("shared")
    scan = button(area, "模拟授权并发现系统")
    scan.click()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    expect(draft).to_contain_text("4 套系统")
    save = button(draft, "保存个人草稿")
    restore = button(draft, "载入已存草稿")
    expect(save).to_be_visible(timeout=1100)
    expect(restore).to_be_visible(timeout=1100)
    return area, draft, scan, save, restore


@pytest.mark.parametrize("width", [1440, 320])
def test_native_personal_draft_round_trip_and_reversible_load(logged_page, width):
    page = logged_page(width=width)
    area, draft, scan, save, restore = native_personal_draft(page)
    expect(save).to_be_disabled()
    expect(restore).to_be_disabled()
    for control in (save, restore):
        assert control.bounding_box()["height"] >= 44
    writes = []
    page.on(
        "request",
        lambda q: (
            writes.append(q.url.rsplit("/", 1)[-1]) if q.method != "GET" else None
        ),
    )
    text = draft.get_by_label("对话调整草稿")
    links = draft.locator("[data-relation]")
    renamed = draft.get_by_role("region", name="售后中心", exact=True)
    for command in (
        "把南区客服改名为售后中心",
        "把售后中心的类型改为工单管理",
        "取消售后中心和质检的关联",
    ):
        text.fill(command)
        text.press("Enter")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("北区")
    assert not writes
    with page.expect_response("**/discovery/drafts") as stored:
        save.press("Enter")
    assert stored.value.ok
    outbound = stored.value.request.post_data_json
    assert outbound["base_revision"] == 0 and outbound["tenant"] == "jc"
    assert "把南区客服改名为" not in str(outbound)
    expect(draft).to_contain_text("已保存 · v1")
    expect(save).to_be_disabled()
    assert writes == ["drafts", "preview"]
    fits(page)
    page.reload()
    expect(scan).to_be_visible()
    expect(draft).to_have_count(0)
    area.get_by_label("模拟授权范围").select_option("shared")
    scan.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    expect(renamed).to_have_count(0)
    expect(links).to_have_count(2)
    text.fill("把南区客服改名为另外一个名字")
    text.press("Enter")
    expect(restore).to_be_disabled()
    expect(save).to_be_disabled()
    button(draft, "恢复扫描结果").click()
    restore.press("Enter")
    expect(renamed).to_contain_text("当前业务类型 · 工单管理")
    expect(renamed).to_contain_text("AI 类型建议 · 智能客服")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("北区")
    expect(draft).to_contain_text("已保存 · v1")
    button(draft, "撤销上一步").click()
    expect(links).to_have_count(2)
    expect(renamed).to_have_count(0)
    text.fill("把南区客服改名为第二份草案")
    text.press("Enter")
    expect(save).to_be_disabled(timeout=1100)
    expect(restore).to_be_disabled()
    button(draft, "撤销上一步").click()
    restore.click()
    expect(renamed).to_be_visible()
    button(draft, "恢复扫描结果").click()
    expect(renamed).to_have_count(0)
    expect(links).to_have_count(2)
    assert writes == ["drafts", "preview", "preview", "preview", "preview"]
    fits(page)


def test_native_personal_draft_unconfirmed_save_must_not_report_success(logged_page):
    page = logged_page(width=390)
    _, draft, scan, save, restore = native_personal_draft(page)
    text = draft.get_by_label("对话调整草稿")
    text.fill("把南区客服改名为售后中心")
    text.press("Enter")
    received = []

    def omit_receipt(route):
        original = route.fetch()
        data = original.json()
        received.append(data.pop("saved_draft")["revision"])
        route.fulfill(response=original, json=data)

    page.route("**/discovery/preview", omit_receipt, times=1)
    save.click()
    expect(draft.get_by_role("alert")).to_be_visible()
    assert received == [1]
    expect(draft).not_to_contain_text("已保存 · v1")
    expect(draft.get_by_role("region", name="售后中心")).to_be_visible()
    scan.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    expect(draft.get_by_role("region", name="售后中心")).to_have_count(0)
    restore.click()
    expect(draft.get_by_role("region", name="售后中心")).to_be_visible()
    fits(page)


def test_native_personal_draft_does_not_load_after_switch(logged_page):
    page = logged_page(width=390)
    area, draft, scan, save, restore = native_personal_draft(page)
    text = draft.get_by_label("对话调整草稿")
    text.fill("把南区客服改名为售后中心")
    text.press("Enter")
    save.click()
    expect(draft).to_contain_text("已保存 · v1")
    button(draft, "恢复扫描结果").click()
    held = []

    def stall(route):
        response = route.fetch()
        held.append((route, response))
        page.evaluate("document.documentElement.dataset.holding='yes'")

    page.route("**/discovery/preview", stall, times=1)
    restore.click()
    expect(page.locator("html")).to_have_attribute("data-holding", "yes")
    try:
        expect(restore).to_be_disabled()
        expect(text).to_be_disabled()
        area.get_by_label("模拟授权范围").select_option("partial")
        expect(draft).to_have_count(0)
        scan.click()
        expect(draft).to_contain_text("部分目录")
    finally:
        route, reply = held.pop()
        route.fulfill(response=reply)
    expect(draft).not_to_contain_text("售后中心")
    expect(draft).not_to_contain_text("已保存 · v1")
    text.fill("把客服改名为热线")
    text.press("Enter")
    expect(draft.get_by_role("region", name="热线")).to_be_visible()
    expect(save).to_be_disabled()
    expect(restore).to_be_disabled()
    fits(page)


def test_native_personal_draft_corrupt_record_never_populates_local_cards(logged_page):
    page = logged_page(width=390)
    _, draft, scan, save, restore = native_personal_draft(page)
    text = draft.get_by_label("对话调整草稿")
    text.fill("把南区客服改名为售后中心")
    text.press("Enter")
    save.click()
    expect(draft).to_contain_text("已保存 · v1")
    changed = []

    def wrong_version(route):
        original = route.fetch()
        data = original.json()
        saved = data["saved_draft"]
        changed.append(saved["revision"])
        saved["model_version"] = "wrong-version"
        route.fulfill(response=original, json=data)

    page.route("**/discovery/preview", wrong_version, times=1)
    scan.click()
    expect(draft.get_by_role("alert")).to_be_visible()
    assert changed == [1]
    expect(restore).to_be_disabled()
    expect(draft).not_to_contain_text("售后中心")
    text.fill("把南区客服改名为本地草案")
    text.press("Enter")
    expect(save).to_be_disabled()
    scan.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    restore.click()
    expect(draft.get_by_role("region", name="售后中心")).to_be_visible()
    fits(page)


def change_southern_model(draft):
    message = draft.get_by_label("对话调整草稿")
    button(draft, "南区").click()
    for command in (
        "把客服改名为售后中心",
        "把售后中心的类型改为工单管理",
        "取消售后中心和质检的关联",
    ):
        message.fill(command)
        message.press("Enter")
    expected_type = (
        "人工类型 · 工单管理"
        if os.environ.get("FDG_TEST_FRONTEND") == "next"
        else "当前业务类型 · 工单管理"
    )
    expect(draft.get_by_role("region", name="售后中心")).to_contain_text(expected_type)
    expect(draft.locator("[data-relation]")).to_have_count(0)


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_native_draft_review_before_saving_other_instances(logged_page, width):
    page = logged_page(width=width)
    _, draft, _, save, _ = native_personal_draft(page)
    sent = []
    page.on(
        "request",
        lambda req: (
            sent.append(req.post_data_json)
            if req.url.endswith("/discovery/drafts")
            else None
        ),
    )
    change_southern_model(draft)
    expect(save).to_be_enabled()
    button(draft, "北区").click()
    expect(draft.get_by_role("region", name="售后中心")).to_have_count(0)
    expect(save).to_be_disabled(timeout=1100)
    review = draft.get_by_role("region", name="调整对照")
    expect(review).to_contain_text("范围外 3 项")
    expect(draft.locator("[data-adjustments]")).to_contain_text(
        "北区 · 1 条候选 · 0 项调整", timeout=1100
    )
    show = button(review, "查看全部调整")
    assert show.bounding_box()["height"] >= 44
    fits(page)
    message = draft.get_by_label("对话调整草稿")
    message.fill("把客服改名为服务台")
    expect(show).to_be_disabled()
    expect(draft).to_contain_text("先应用或清空输入")
    expect(message).to_have_value("把客服改名为服务台")
    message.press("Enter")
    expect(save).to_be_disabled()
    expect(review).to_contain_text("范围外 3 项")
    expect(review.locator("[data-kind]")).to_have_count(4)
    assert not sent
    show.press("Enter")
    expect(button(draft, "全部实例")).to_have_attribute("aria-pressed", "true")
    expect(show).to_be_hidden()
    expect(review).not_to_contain_text("范围外")
    expect(review).to_contain_text("服务台")
    expect(review).to_contain_text("售后中心")
    expect(save).to_be_enabled()
    save.press("Enter")
    expect(draft).to_contain_text("已保存 · v1")
    assert len(sent) == 1
    patch = sent[0]["patch"]
    assert {item["instance_id"] for item in patch["systems"]} == {"north", "south"}
    assert len(patch["removed"]) == 1
    fits(page)


def test_native_draft_review_recovers_removed_relation_and_original_names(logged_page):
    page = logged_page(width=320)
    _, draft, scan, save, restore = native_personal_draft(page)
    change_southern_model(draft)
    save.click()
    expect(draft).to_contain_text("已保存 · v1")
    scan.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    expect(draft.locator("[data-kind]")).to_have_count(0)
    restore.click()
    expect(draft).to_contain_text("已保存 · v1")
    review = draft.get_by_role("region", name="调整对照")
    expect(review).to_be_visible(timeout=1100)
    expect(draft.locator("[data-adjustments]")).to_contain_text(
        "全部实例 · 1 条候选 · 3 项调整", timeout=1100
    )
    expect(review.locator("[data-kind]")).to_have_count(3)
    removal = review.locator('[data-kind="removed"]')
    for value in ("南区", "智能客服", "智能质检", "conversation_id"):
        expect(removal).to_contain_text(value)
    expect(review.locator('[data-kind="name"]')).to_contain_text("售后中心")
    expect(review.locator('[data-kind="type"]')).to_contain_text("工单管理")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    button(draft, "撤销上一步").click()
    expect(draft.locator("[data-kind]")).to_have_count(0)
    expect(draft.locator("[data-relation]")).to_have_count(2)
    restore.click()
    expect(removal).to_be_visible()
    button(draft, "恢复扫描结果").click()
    expect(draft.locator("[data-kind]")).to_have_count(0)
    expect(draft).to_contain_text("已有个人草稿 · v1")
    fits(page)


def test_native_draft_review_never_discards_unsubmitted_text(logged_page):
    page = logged_page(width=390)
    area, draft, scan, _, _ = native_personal_draft(page)
    change_southern_model(draft)
    field = draft.get_by_label("对话调整草稿")
    field.fill("把售后中心改名为售后服务")
    for action in (
        button(draft, "北区"),
        button(draft, "撤销上一步"),
        button(draft, "恢复扫描结果"),
        scan,
        area.get_by_label("模拟授权范围"),
    ):
        expect(action).to_be_disabled(timeout=1100)
    expect(field).to_have_value("把售后中心改名为售后服务")
    field.press("Enter")
    expect(scan).to_be_enabled()
    expect(area.get_by_label("模拟授权范围")).to_be_enabled()
    review = draft.get_by_role("region", name="调整对照")
    expect(review.locator('[data-kind="name"]')).to_have_count(1)
    expect(review).to_contain_text("售后服务")
    expect(review).not_to_contain_text("售后中心")
    button(draft, "撤销上一步").click()
    expect(review).to_contain_text("售后中心")
    button(draft, "恢复扫描结果").click()
    expect(draft.locator("[data-kind]")).to_have_count(0)
    fits(page)


def test_native_draft_review_repeated_unscoped_edit_does_not_cross_instances(
    logged_page,
):
    page = logged_page(width=390)
    _, draft, _, save, _ = native_personal_draft(page)
    message = draft.get_by_label("对话调整草稿")
    choices = draft.get_by_role("group", name="选择要调整的对象")
    north = draft.get_by_role("group", name="北区", exact=True)
    south = draft.get_by_role("group", name="南区", exact=True)
    message.fill("把客服改名为售后中心")
    message.press("Enter")
    choices.get_by_role("button").filter(has_text="南区").click()
    expect(south).to_contain_text("售后中心")
    message.fill("把客服改名为售后中心")
    message.press("Enter")
    expect(choices.get_by_role("button")).to_have_count(2, timeout=1100)
    expect(north).not_to_contain_text("售后中心")
    expect(save).to_be_disabled()
    message.fill("")
    message.fill("取消客服和质检的关联")
    message.press("Enter")
    choices.get_by_role("button").filter(has_text="南区").click()
    links = draft.locator("[data-relation]")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("北区")
    message.fill("取消客服和质检的关联")
    message.press("Enter")
    expect(choices.get_by_role("button")).to_have_count(1)
    expect(links).to_have_count(1)
    expect(links).to_contain_text("北区")
    fits(page)


def test_native_draft_review_partial_multi_instance_never_promises_save(logged_page):
    page = logged_page(width=320)
    injected = []
    writes = []

    def lose_last_page(route):
        upstream = route.fetch()
        data = upstream.json()
        assert data["complete"] and data["platform"] == "shared"
        data["pages"]["expected"] += 1
        data["complete"] = False
        data["gaps"] = ["模拟缺失末页"]
        injected.append(data["pages"]["expected"])
        route.fulfill(response=upstream, json=data)

    page.route("**/discovery/preview", lose_last_page, times=1)
    page.on(
        "request",
        lambda req: (
            writes.append(req.url) if req.url.endswith("/discovery/drafts") else None
        ),
    )
    _, draft, scan, save, load = native_personal_draft(page)
    expect(draft).to_contain_text("已读 2 / 3 页")
    assert injected == [3]
    change_southern_model(draft)
    button(draft, "北区").click()
    review = draft.get_by_role("region", name="调整对照")
    expect(review).to_contain_text("范围外 3 项")
    expect(review).not_to_contain_text("保存将包含", timeout=1100)
    expect(review).to_contain_text("部分目录")
    expect(save).to_be_disabled()
    button(review, "查看全部调整").click()
    expect(save).to_be_disabled()
    expect(load).to_be_disabled()
    assert not writes
    scan.click()
    expect(draft).to_contain_text("已读 2 / 2 页")
    expect(review).to_be_hidden()
    change_southern_model(draft)
    expect(save).to_be_enabled()
    button(draft, "北区").click()
    expect(review).to_contain_text("保存将包含全部实例的调整")
    expect(save).to_be_disabled()
    fits(page)


def native_previous_draft(page, monkeypatch, mismatch=""):
    from dataclasses import replace

    from fdg import capabilities as cap

    area, draft, scan, save, load = native_personal_draft(page)
    change_southern_model(draft)
    # The edits move the save button on a narrow screen. Finish the edit
    # and focus it before timing the single save and the verified readback.
    expect(save).to_be_enabled()
    save.focus()
    expect(save).to_be_focused()
    with page.expect_response("**/discovery/drafts") as first:
        save.press("Enter")
    assert first.value.ok and first.value.request.method == "POST"
    expect(draft).to_contain_text("已保存 · v1")
    assert first.value.json()["saved_draft"]["revision"] == 1
    old = first.value.json()["model_version"]
    pages = [replace(p, revision="sim-2") for p in cap._directory_pages("jc", "shared")]
    if mismatch:
        entries = []
        for row in pages[1].entries:
            if row[1] == "quality":
                if mismatch == "identity":
                    continue
                row = (*row[:5], ("inspection_id",), *row[6:])
            entries.append(row)
        pages[1] = replace(pages[1], entries=tuple(entries))
    monkeypatch.setattr(cap, "_directory_pages", lambda *_: tuple(pages))
    with page.expect_response("**/discovery/preview") as fresh:
        scan.click()
    current = fresh.value.json()
    assert current["complete"] and current["model_version"] != old
    expect(draft).to_contain_text(current["model_version"])
    expect(load).to_be_disabled()
    expect(save).to_be_disabled()
    inspect = button(draft, "查看旧版调整")
    expect(inspect).to_be_visible(timeout=1100)
    proposal = draft.get_by_role("region", name="旧版调整核对")
    return area, draft, scan, save, load, inspect, proposal, pages


@pytest.mark.parametrize("width", [1440, 320])
def test_native_previous_draft_requires_review_adoption_and_confirmed_save(
    logged_page, monkeypatch, width
):
    page = logged_page(width=width)
    _, draft, scan, save, load, inspect, proposal, _ = native_previous_draft(
        page, monkeypatch
    )
    calls = []
    page.on(
        "request",
        lambda req: (
            calls.append(req.url.rsplit("/discovery/", 1)[1])
            if "/discovery/" in req.url and req.method == "POST"
            else None
        ),
    )
    assert inspect.bounding_box()["height"] >= 44
    inspect.press("Enter")
    expect(proposal).to_contain_text("隔离 0 条")
    expect(proposal.locator("[data-proposal]")).to_have_count(3)
    expect(proposal).to_contain_text("拟移除候选关联", timeout=1200)
    expect(proposal).not_to_contain_text("已从草稿移除")
    for text in ("南区", "售后中心", "工单管理", "conversation_id", "智能质检"):
        expect(proposal).to_contain_text(text)
    renamed = draft.get_by_role("region", name="售后中心", exact=True)
    links = draft.locator("[data-relation]")
    expect(renamed).to_have_count(0)
    expect(links).to_have_count(2)
    expect(save).to_be_disabled()
    review_calls = ["preview", "drafts/review"]
    assert calls == review_calls
    fits(page)
    adopt = button(proposal, "采用可复核调整")
    assert adopt.bounding_box()["height"] >= 44
    adopt.press("Enter")
    expect(renamed).to_contain_text("当前业务类型 · 工单管理")
    expect(proposal).to_be_hidden()
    expect(draft).to_contain_text("调整未保存")
    expect(links).to_have_count(1)
    expect(links).to_contain_text("北区")
    expect(draft.locator("[data-difference]")).to_have_count(3)
    expect(inspect).to_be_disabled()
    assert calls == review_calls * 2
    button(draft, "撤销上一步").click()
    expect(renamed).to_have_count(0)
    expect(links).to_have_count(2)
    expect(save).to_be_disabled()
    inspect.click()
    adopt.click()
    expect(save).to_be_enabled()
    save.click()
    button(draft, "取消覆盖").click()
    assert calls == review_calls * 4
    save.click()
    with page.expect_response("**/discovery/drafts") as write:
        button(draft, "确认覆盖旧版").press("Enter")
    assert write.value.request.post_data_json["base_revision"] == 1
    expect(draft).to_contain_text("已保存 · v2")
    assert calls == review_calls * 4 + ["drafts", "preview"]
    scan.click()
    expect(draft).to_contain_text("已有个人草稿 · v2")
    expect(renamed).to_have_count(0)
    expect(inspect).to_be_hidden()
    load.click()
    expect(renamed).to_contain_text("当前业务类型 · 工单管理")
    expect(links).to_have_count(1)
    fits(page)


@pytest.mark.parametrize(
    "mismatch,blocked,count", [("field", 1, 2), ("identity", 2, 0)]
)
def test_native_previous_draft_isolates_missing_edges_and_changed_scope(
    logged_page, monkeypatch, mismatch, blocked, count
):
    page = logged_page(width=390)
    _, draft, _, save, _, inspect, proposal, _ = native_previous_draft(
        page, monkeypatch, mismatch
    )
    inspect.click()
    expect(proposal).to_contain_text(f"隔离 {blocked} 条")
    expect(proposal.locator("[data-proposal]")).to_have_count(count)
    expect(proposal).not_to_contain_text("conversation_id")
    adopt = button(proposal, "采用可复核调整")
    expect(save).to_be_disabled()
    if count:
        adopt.click()
        expect(draft.locator("[data-difference]")).to_have_count(count)
        expect(draft.get_by_role("region", name="售后中心")).to_be_visible()
        expect(draft.locator("[data-relation]")).to_have_count(1)
        expect(save).to_be_enabled()
    else:
        expect(adopt).to_be_hidden()
        expect(draft).not_to_contain_text("售后中心")
    fits(page)


@pytest.mark.parametrize("failure", ["revoked", "stale"])
def test_native_previous_draft_rechecks_authority_and_version_on_adoption(
    logged_page, monkeypatch, failure
):
    from dataclasses import replace

    page = logged_page(width=390)
    area, draft, _, _, _, inspect, proposal, pages = native_previous_draft(
        page, monkeypatch
    )
    inspect.click()
    expect(proposal.locator("[data-proposal]")).to_have_count(3)

    # Change the source after the fresh preview but before the final review.
    def change_source(route):
        if failure == "revoked":
            pages[1] = replace(pages[1], authorized=False)
        else:
            pages[:] = [replace(p, revision="sim-3") for p in pages]
        route.continue_()

    page.route("**/discovery/drafts/review", change_source, times=1)
    with page.expect_response("**/discovery/drafts/review") as reply:
        button(proposal, "采用可复核调整").click()
    assert reply.value.status == (403 if failure == "revoked" else 409)
    expect(proposal).to_be_hidden()
    expect(area.get_by_role("alert")).to_be_visible()
    expect(area).not_to_contain_text("售后中心")
    if failure == "revoked":
        expect(draft).to_have_count(0)
    else:
        expect(draft.locator("[data-difference]")).to_have_count(0)
        expect(draft.locator("[data-relation]")).to_have_count(2)
    fits(page)


def test_native_previous_draft_invalidates_preview_on_input_and_filter(
    logged_page, monkeypatch
):
    page = logged_page(width=320)
    _, draft, _, _, _, inspect, proposal, _ = native_previous_draft(page, monkeypatch)
    inspect.click()
    expect(proposal.locator("[data-proposal]")).to_have_count(3)
    field = draft.get_by_label("对话调整草稿")
    field.fill("把南区客服改名为客服前台")
    expect(proposal).to_be_hidden()
    expect(inspect).to_be_disabled()
    field.fill("")
    inspect.click()
    expect(proposal.locator("[data-proposal]")).to_have_count(3)
    button(draft, "北区").click()
    expect(proposal).to_be_hidden()
    expect(inspect).to_be_disabled()
    button(draft, "全部实例").click()
    expect(inspect).to_be_enabled()
    field.fill("把南区客服改名为客服前台")
    field.press("Enter")
    expect(inspect).to_be_disabled()
    expect(draft.get_by_role("region", name="客服前台")).to_be_visible()
    fits(page)


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_native_live_draft_shows_edited_card_next_to_input_and_tracks_undo(
    logged_page, width
):
    page = logged_page(width=width)
    _, draft, _, save, _ = native_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    live = draft.get_by_role("region", name="即时预览", exact=True)
    expect(live).to_be_hidden()
    field.fill("把南区客服改名为售后中心")
    # A user can apply an edit as soon as the composer reaches the screen edge.
    button(draft, "应用调整").evaluate(
        "el => el.scrollIntoView({block:'end',behavior:'instant'})"
    )
    field.press("Enter")
    expect(live).to_be_visible(timeout=1100)
    expect(live).to_be_in_viewport(ratio=0.99, timeout=1100)
    expect(field).to_be_focused()
    expect(button(live, "查看系统卡片")).to_be_in_viewport(ratio=0.99)
    expect(live).to_contain_text("未保存")
    expect(live).to_contain_text("南区")
    expect(live).to_contain_text("售后中心")
    expect(live).to_contain_text("智能质检")
    expect(live).not_to_contain_text("北区")
    assert 0 < live.bounding_box()["y"] - field.bounding_box()["y"] < 200
    field.fill("把售后中心的类型改为工单管理")
    field.press("Enter")
    expect(live).to_contain_text("工单管理")
    expect(live).to_contain_text("智能客服")
    jump = button(live, "查看系统卡片")
    assert jump.bounding_box()["height"] >= 44
    jump.press("Enter")
    target = draft.get_by_role("group", name="南区", exact=True).get_by_role(
        "region", name="售后中心", exact=True
    )
    expect(target).to_be_focused()
    expect(target).to_be_in_viewport()
    expect(target).to_contain_text("当前业务类型 · 工单管理")
    field.fill("取消售后中心和质检的关联")
    field.press("Enter")
    expect(live).to_contain_text("关联已移除")
    expect(live).to_contain_text("智能质检")
    expect(jump).to_have_count(1)
    button(draft, "北区").click()
    expect(live).to_be_hidden()
    button(draft, "南区").click()
    expect(live).to_contain_text("关联已移除")
    button(draft, "撤销上一步").click()
    expect(live).not_to_contain_text("关联已移除")
    expect(live).to_contain_text("智能质检")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    save.click()
    expect(live).to_contain_text("已保存 · v1")
    expect(live).not_to_contain_text("未保存")
    button(draft, "恢复扫描结果").click()
    expect(live).to_be_hidden()
    fits(page)


def test_native_previous_draft_rejects_changed_proposal_on_adoption(
    logged_page, monkeypatch
):
    page = logged_page(width=320)
    _, draft, _, save, _, inspect, proposal, _ = native_previous_draft(
        page, monkeypatch
    )
    inspect.click()
    expect(proposal).to_contain_text("隔离 0 条")
    intercepted = []

    def changed_count(route):
        reply = route.fetch()
        data = reply.json()
        intercepted.append(data["blocked"])
        data["blocked"] += 1
        route.fulfill(response=reply, json=data)

    page.route("**/discovery/drafts/review", changed_count, times=1)
    button(proposal, "采用可复核调整").click()
    expect(draft.get_by_role("alert")).to_contain_text("旧版调整未采用")
    assert intercepted == [0]
    expect(proposal).to_be_hidden()
    expect(draft.locator("[data-difference]")).to_have_count(0)
    expect(draft.locator("[data-relation]")).to_have_count(2)
    expect(save).to_be_disabled()
    inspect.click()
    expect(proposal).to_contain_text("隔离 0 条")
    fits(page)


def exercise_partitioned_draft(page, draft, start, scenario, removal_text):
    field = draft.get_by_label("对话调整草稿", exact=True)
    live = draft.get_by_role("region", name="即时预览")
    review = draft.get_by_role("region", name="调整对照")
    save = button(draft, "保存个人草稿")
    undo = button(draft, "撤销上一步")
    reset = button(draft, "恢复扫描结果")
    north = button(draft, "北区")
    south = button(draft, "南区")
    everyone = button(draft, "全部实例")
    links = draft.locator("[data-relation]")
    writes = []
    page.on(
        "request",
        lambda req: (
            writes.append(req.post_data_json)
            if req.url.endswith("/discovery/drafts") and req.method == "POST"
            else None
        ),
    )

    def say(text):
        field.fill(text)
        field.press("Enter")
        expect(field).to_have_value("")

    south.click()
    say("把客服改名为售后中心")
    expect(links).to_contain_text("售后中心")
    if scenario == "empty":
        north.click()
        expect(undo).to_be_disabled(timeout=1300)
        expect(reset).to_be_disabled()
        expect(live).to_be_hidden()
        expect(save).to_be_disabled()
        expect(review).to_contain_text("范围外 1 项")
        south.click()
        expect(live).to_contain_text("售后中心")
        expect(links).to_contain_text("售后中心")
        assert not writes
    elif scenario == "interleaved":
        north.click()
        say("把客服改名为北区坐席")
        south.click()
        say("把售后中心的类型改为工单管理")
        say("取消售后中心和质检的关联")
        north.click()
        expect(live).to_contain_text("北区坐席", timeout=1300)
        expect(live).not_to_contain_text("售后中心")
        undo.press("Enter")
        expect(field).to_be_focused()
        expect(links).not_to_contain_text("北区坐席")
        expect(undo).to_be_disabled()
        expect(save).to_be_disabled()
        south.click()
        expect(live).to_contain_text(removal_text)
        expect(live).to_contain_text("工单管理")
        expect(links).to_have_count(0)
        undo.click()
        expect(links).to_contain_text("售后中心")
        expect(live).to_contain_text("工单管理")
        everyone.click()
        reset.click()
        expect(links).to_have_count(2)
        expect(review).to_be_hidden()
        assert not writes
    else:
        if scenario == "saved":
            north.click()
            say("把客服改名为北区坐席")
            everyone.click()
        save.click()
        expect(draft).to_contain_text("已保存 · v1")
        page.reload()
        expect(start).to_be_visible()
        page.get_by_label("模拟授权范围").select_option("shared")
        start.click()
        expect(draft).to_contain_text("已有个人草稿 · v1")
        north.click()
        load = button(draft, "载入已存草稿")
        if scenario == "failure":
            page.route("**/discovery/preview", lambda route: route.abort(), times=1)
            load.click()
            expect(draft).to_contain_text("草稿未载入")
            expect(north).to_have_attribute("aria-pressed", "true")
            expect(live).to_be_hidden()
            expect(undo).to_be_disabled()
            expect(links).not_to_contain_text("售后中心")
        load.press("Enter")
        expect(draft).to_contain_text("已保存 · v1")
        expect(everyone).to_have_attribute("aria-pressed", "true", timeout=1300)
        expect(live).to_contain_text("售后中心")
        expect(live).to_be_in_viewport()
        expect(links).to_have_count(2)
        expect(links.filter(has_text="南区")).to_contain_text("售后中心")
        assert len(writes) == 1
        if scenario == "saved":
            south.click()
            reset.click()
            expect(links).not_to_contain_text("售后中心")
            north.click()
            expect(links).to_contain_text("北区坐席")
            expect(save).to_be_disabled()
            expect(review).to_contain_text("南区")
            expect(review).to_contain_text("已存调整")
            button(review, "查看全部调整").click()
            expect(save).to_be_enabled()
            save.click()
            expect(draft).to_contain_text("已保存 · v2")
            assert len(writes) == 2
            assert writes[-1]["base_revision"] == 1
            assert [x["name"] for x in writes[-1]["patch"]["systems"]] == ["北区坐席"]
            expect(review).not_to_contain_text("已存调整")
        else:
            undo.press("Enter")
            expect(links.filter(has_text="南区")).not_to_contain_text("售后中心")
            expect(draft).to_contain_text("已有个人草稿 · v1")
    fits(page)


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize(
    "scenario", ["empty", "interleaved", "load", "failure", "saved"]
)
def test_native_partitioned_draft_changes_stay_visible_and_reversible(
    logged_page, width, scenario
):
    page = logged_page(width=width)
    _, draft, start, _, _ = native_personal_draft(page)
    exercise_partitioned_draft(page, draft, start, scenario, "关联已移除 · 智能质检")
