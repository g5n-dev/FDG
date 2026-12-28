"""FDE landing is domain-neutral. Scenario links live under the current tenant’s business model."""

import re

import pytest
from playwright.sync_api import expect


def open_modeling(page):
    main = page.locator("main")
    expect(main.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    menu = page.get_by_role("navigation", name="主导航", include_hidden=True)
    expect(menu.locator("div").first.locator("a")).to_have_text(
        ["FDE 大盘", "项目交付", "业务建模", "流程指引"]
    )
    expect(menu.locator('a[href^="#voice"]')).to_have_count(0)
    expect(main.locator('a[href^="#voice"]')).to_have_count(0)
    link = main.get_by_role("link", name="业务建模", exact=True)
    expect(link).to_have_attribute("href", "#modeling")
    link.click()
    expect(main.get_by_role("heading", name="业务建模", exact=True)).to_be_visible()
    expect(menu.locator('[aria-current="page"]')).to_have_text("业务建模")
    for label in ("目标系统", "业务证据", "验收标准"):
        expect(main.get_by_role("heading", name=label, exact=True)).to_be_visible()
    expect(main.get_by_role("link", name="查看金标规则")).to_have_attribute(
        "href", "#rubrics"
    )


def test_default_dashboard_offers_both_examples_in_each_access_mode(logged_page):
    page = logged_page()
    main = page.locator("main")
    tenants = page.get_by_label("切换租户", exact=True)
    expect(tenants.locator("option[value=jc]")).to_have_text("智能客服运营")
    expect(tenants.locator("option[value=hl]")).to_have_text("智能质检中心")
    examples = main.get_by_role("navigation", name="业务演示")
    for tenant, name, width in (
        ("jc", "智能客服运营", 1366),
        ("hl", "智能质检中心", 390),
    ):
        page.set_viewport_size({"width": width, "height": 844})
        if tenant != "jc":
            tenants.select_option(tenant)
        expect(main.locator(".page-head")).to_contain_text(name)
        expect(main).not_to_contain_text("智能客服服务")
        expect(main).not_to_contain_text("智能质检服务")
        open_modeling(page)
        if tenant == "jc":
            expect(main.get_by_role("link", name="编排业务流程")).to_have_attribute(
                "href", "#optimization/flows"
            )
        else:
            expect(main.locator('a[href^="#optimization/flows"]')).to_have_count(0)
        expect(
            examples.get_by_role("link", name="智能客服演示", exact=True)
        ).to_have_attribute("href", "#voice/demo/service")
        expect(
            examples.get_by_role("link", name="智能质检演示", exact=True)
        ).to_have_attribute("href", "#voice/demo/qa")
        expect(main.get_by_role("link", name="语音客服", exact=True)).to_have_attribute(
            "href", "#voice"
        )
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


@pytest.mark.parametrize(
    ("business", "access"), [("智能质检", "full"), ("智能客服", "io"), ("零售", "full")]
)
def test_custom_workspace_keeps_its_template_and_has_no_demo_shortcuts(
    logged_page, business, access
):
    admin = logged_page("admin")
    expect(admin.locator('a[href^="#voice/demo/"]')).to_have_count(0)
    admin.get_by_role("button", name="新建租户").click()
    admin.get_by_label("租户名称").fill("独立服务团队")
    template = admin.locator('select[name="industry"]')
    expect(template).to_have_value("智能客服")
    template.select_option(business)
    mode = admin.get_by_label("接入范围")
    mode.select_option(access)
    expect(mode).to_have_value(access)
    expect(template).to_have_value(business)
    admin.get_by_role("button", name="创建并进入").click()
    expect(admin.locator("main .page-head")).to_contain_text(
        "独立服务团队 · " + business
    )
    if business == "零售":
        expect(admin.locator("main")).to_contain_text("订单系统")
    admin.get_by_role("button", name="添加成员").click()
    admin.get_by_label("账号来源").select_option("existing")
    admin.get_by_label("登录名").fill("fde")
    admin.get_by_label("当前租户角色").select_option("fde")
    admin.get_by_role("button", name="添加", exact=True).click()
    expect(admin.get_by_role("dialog")).to_have_count(0)
    fde = logged_page()
    fde.get_by_label("切换租户").select_option(label="独立服务团队")
    main = fde.locator("main")
    expect(main.locator(".page-head")).to_contain_text("独立服务团队 · " + business)
    expect(main.locator('a[href^="#voice/demo/"]')).to_have_count(0)
    open_modeling(fde)
    expect(main.locator('a[href^="#voice/demo/"]')).to_have_count(0)
    if business == "零售":
        expect(main).to_contain_text("订单系统")
    expect(main.get_by_role("link", name="语音客服", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [320, 1440])
def test_modeling_keeps_voice_contract_and_returns_to_business_context(
    logged_page, width
):
    page = logged_page(width=width, height=900)
    main = page.locator("main")
    open_modeling(page)
    button = main.get_by_role("link", name="语音客服", exact=True)
    assert button.bounding_box()["height"] >= 44
    button.focus()
    page.keyboard.press("Enter")
    expect(main.get_by_role("heading", name="语音客服与智能质检")).to_be_visible()
    expect(page.locator('#sidebar [aria-current="page"]')).to_have_text("业务建模")
    main.get_by_role("button", name="载入智能客服演示").click()
    expect(main.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    main.get_by_role("link", name="返回业务建模", exact=True).click()
    project = main.get_by_role("link", name="综合服务热线", exact=False)
    expect(project).to_be_visible()
    url = project.get_attribute("href")
    assert url.startswith("#voice/") and url.endswith("/1")
    page.reload()
    expect(project).to_have_attribute("href", url)
    project.click()
    expect(main.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    assert page.url.endswith(url)
    page.go_back()
    expect(project).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.get_by_label("切换租户", exact=True).select_option("hl")
    open_modeling(page)
    expect(main.get_by_text("尚未建立语音项目", exact=True)).to_be_visible()
    expect(project).to_have_count(0)


def test_modeling_catalog_error_is_recoverable_without_hiding_other_tools(logged_page):
    page = logged_page()
    page.route(
        "**/api/capabilities/catalog",
        lambda route: route.fulfill(
            status=503, json={"detail": "本次系统清单暂不可用"}
        ),
        times=1,
    )
    open_modeling(page)
    main = page.locator("main")
    expect(main).to_contain_text("本次系统清单暂不可用")
    expect(main.get_by_role("link", name="语音客服", exact=True)).to_be_visible()
    main.get_by_role("button", name="重试").click()
    expect(main).to_contain_text("业务工单与预约结果")
    expect(main).not_to_contain_text("本次系统清单暂不可用")
    main.get_by_role("link", name="编排业务流程").click()
    expect(main.get_by_role("heading", name="流程与规则编辑器")).to_be_visible()
    page.go_back()
    expect(main).to_contain_text("业务工单与预约结果")


@pytest.mark.parametrize("width", [320, 1440])
def test_portfolio_distribution_is_weighted_filterable_and_drills_into_tenant(
    logged_page, width
):
    page = logged_page(width=width)
    with page.expect_response("**/api/dashboard") as response:
        page.reload()
    rows = response.value.json()["portfolio"]
    assert len(rows) >= 2
    panel = page.get_by_role("region", name="指标分析")
    expect(panel).to_be_visible()
    samples = sum(x["samples"] for x in rows)
    expect(panel.locator("[data-aggregate]")).to_have_text(f"{samples} 条")
    field = panel.get_by_label("分析指标")
    group = panel.get_by_label("分组维度")
    scope = panel.get_by_label("分析范围")
    field.select_option("coverage")
    group.select_option("industry")
    known = sum(x["known"] for x in rows)
    expect(panel.locator("[data-aggregate]")).to_have_text(f"{known / samples:.1%}")
    expect(panel.locator("[data-aggregate-base]")).to_contain_text(
        f"{known} / {samples}"
    )
    expect(panel.locator("[data-group]")).to_have_count(
        len({r["industry"] for r in rows})
    )
    group.select_option("mode")
    expect(panel.locator("[data-group]")).to_have_count(len({r["mode"] for r in rows}))
    field.select_option("closure")
    scope.select_option("current")
    current = next(r for r in rows if r["id"] == "jc")
    if current["cases_total"] == 0:
        expect(panel.locator("[data-aggregate]")).to_have_text("—")
    panel.get_by_label("分布字段").select_option("turns")
    expect(panel.locator("[data-bin-count]")).to_have_text(
        [str(n) for n in current["distributions"]["turns"]]
    )
    scope.select_option("all")
    expect(panel.locator("[data-bin-count]")).to_have_text(
        [str(sum(r["distributions"]["turns"][i] for r in rows)) for i in range(5)]
    )
    group.select_option("tenant")
    field.select_option("samples")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    panel.get_by_role("button", name="智能质检中心", exact=True).click()
    panel.get_by_role("button", name="进入智能质检中心查看明细").click()
    expect(page.get_by_label("切换租户", exact=True)).to_have_value("hl")
    expect(page.locator("main h1").first).to_have_text("数据与变异点")


def test_portfolio_missing_distribution_is_never_zero_filled(logged_page):
    page = logged_page()

    def older_dashboard(route):
        reply = route.fetch()
        data = reply.json()
        data["portfolio"][0].pop("distributions", None)
        data["portfolio"][0]["known"] = None
        route.fulfill(response=reply, json=data)

    page.route("**/api/dashboard", older_dashboard, times=1)
    page.reload()
    panel = page.get_by_role("region", name="指标分析")
    expect(panel.get_by_text("分布数据不完整", exact=True)).to_be_visible()
    expect(panel.locator("[data-bin-count]")).to_have_count(0)
    panel.get_by_label("分析指标").select_option("coverage")
    expect(panel.locator("[data-aggregate]")).to_have_text("—")
    expect(panel.locator("[data-aggregate-base]")).to_contain_text("数据不完整")
    expect(
        page.locator("main").get_by_text("时点证据数据不完整", exact=True)
    ).to_be_visible()
    page.get_by_role("button", name="刷新页面").click()
    expect(panel.locator("[data-bin-count]")).to_have_count(4)


def test_metric_histogram_reconciles_zero_empty_and_group_widths(logged_page):
    page = logged_page(width=390)
    region = page.get_by_role("region", name="指标分析")
    field = region.get_by_label("分析指标")
    field.select_option("coverage")
    tracks = region.locator("button[data-group] i").evaluate_all(
        "els=>els.map(e=>e.getBoundingClientRect().width)"
    )
    assert len(tracks) == 2 and min(tracks) > 200 and max(tracks) - min(tracks) < 1, (
        tracks
    )
    region.get_by_label("分布字段").select_option("metric")
    expect(region.locator("[data-bin-count]")).to_have_text(["1", "0", "0", "1", "0"])
    expect(region.get_by_text("37.5%", exact=True)).to_be_visible()
    expect(region.get_by_text("67.5%", exact=True)).to_be_visible()
    field.select_option("closure")
    expect(region.locator("[data-bin-count]")).to_have_text(["0", "0", "0", "0", "2"])
    expect(region.locator("[data-aggregate]")).to_have_text("—")
    field.select_option("samples")
    expect(region.locator("[data-bin-count]")).to_have_text(
        ["0", "1", "0", "0", "1", "0"]
    )
    region.get_by_role("button", name="智能客服运营", exact=True).click()
    expect(region.get_by_text("智能客服运营 · 1 个租户", exact=True)).to_be_visible()
    assert sum(map(int, region.locator("[data-bin-count]").all_inner_texts())) == 1


@pytest.mark.parametrize(
    "width,metric,stale",
    [(1440, "ready", False), (320, "samples", True), (390, "known", True)],
)
def test_metric_drill_preserves_scope_without_reusing_catalog_search(
    logged_page, width, metric, stale
):
    page = logged_page(width=width)
    if stale:
        page.evaluate("location.hash='samples'")
        page.get_by_label("检索样本").fill("找不到的测试样本")
        page.get_by_label("检索样本").press("Enter")
        expect(page.get_by_text("没有符合条件的样本")).to_be_visible()
        page.evaluate("location.hash='dashboard'")
    panel = page.get_by_role("region", name="指标分析")
    panel.get_by_label("分析范围").select_option("current")
    panel.get_by_label("分析指标").select_option(metric)
    panel.get_by_label("分布字段").select_option("turns")
    panel.locator("[data-group]").click()
    panel.get_by_role("button", name="进入智能客服运营查看明细").click()
    rows = page.locator("main tbody tr")
    expected = 4 if metric == "samples" else 3
    expect(rows).to_have_count(expected)
    if metric == "ready":
        assert (
            min(map(float, rows.locator('[data-name="优先分"]').all_inner_texts()))
            >= 80
        )
    if metric == "known":
        expect(rows.get_by_text("回执可核验", exact=True)).to_have_count(3)
    page.reload()
    expect(rows).to_have_count(expected)
    page.go_back()
    expect(panel.get_by_label("分析指标")).to_have_value(metric)
    expect(panel.get_by_label("分析范围")).to_have_value("current")
    expect(panel.get_by_label("分布字段")).to_have_value("turns")
    expect(panel.locator("[data-group]")).to_have_attribute("aria-pressed", "true")


@pytest.mark.parametrize("width", [320, 1440])
def test_sample_cohorts_drill_into_numerator_and_restore_on_return(logged_page, width):
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").press("Enter", timeout=4500)
    picker = panel.get_by_label("样本分组")
    for axis in ("month", "revision", "origin"):
        picker.select_option(axis)
        expect(panel.locator("[data-cohort]")).to_have_count(1)
        expect(panel.locator("[data-cohort]")).to_contain_text("75.0%")
    button = panel.get_by_role("link", name="本地样本 · 有时点证据 3 条")
    assert button.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    button.press("Enter")
    expect(page.locator("main tbody tr")).to_have_count(3)
    expect(page.locator("main")).to_contain_text("本地样本")
    page.get_by_role("link", name="MC-01 详情").click()
    expect(page.locator("main")).to_contain_text("样本 v")
    page.go_back()
    page.reload()
    expect(page.locator("main tbody tr")).to_have_count(3)
    page.go_back()
    expect(button).to_be_visible()
    page.evaluate("location.hash='samples//hl/known/origin/local'")
    expect(page.locator("main")).to_contain_text("与当前租户不符")
    expect(page.locator("main tbody tr")).to_have_count(0)


def test_all_data_link_ignores_old_search_and_has_touch_sized_exits(logged_page):
    page = logged_page(width=390)
    page.evaluate("location.hash='samples'")
    page.get_by_label("检索样本").fill("找不到的测试样本")
    page.get_by_label("检索样本").press("Enter")
    expect(page.get_by_text("没有符合条件的样本")).to_be_visible()
    page.evaluate("location.hash='dashboard'")
    page.get_by_role("link", name="全部数据", exact=True).click()
    expect(page.locator("main tbody tr")).to_have_count(4)
    for label in ("返回大盘", "退出明细"):
        assert (
            page.get_by_role("link", name=label, exact=True).bounding_box()["height"]
            >= 44
        )
    page.get_by_role("link", name="退出明细", exact=True).click()
    expect(page.get_by_label("检索样本")).to_have_value("找不到的测试样本")


def test_cohorts_refuse_mismatched_totals_and_recover_read_failures(logged_page):
    page = logged_page(width=390)
    panel = page.get_by_role("region", name="样本溯源")
    target = "**/api/dashboard/sample-groups?dimension=origin"
    mismatch = [{"bucket": "local", "samples": 4, "known": 2, "ready": 3}]
    attempts = []

    def read_cohort(route):
        # Keep one handler through the failed read, bad totals and real
        # refresh so Chromium never loses interception between attempts.
        attempts.append(route.request.method)
        if len(attempts) == 1:
            return route.abort()
        if len(attempts) == 2:
            return route.fulfill(response=route.fetch(), json=mismatch)
        return route.fallback()

    page.route(target, read_cohort)
    panel.get_by_role("button", name="展开样本溯源").click()
    expect(panel.get_by_role("alert")).to_be_visible()
    with page.expect_response(target) as retry:
        panel.get_by_role("button", name="重试").click()
    assert retry.value.ok and retry.value.json() == mismatch
    expect(panel.get_by_role("alert")).to_contain_text("无法核对")
    expect(panel.locator("[data-cohort]")).to_have_count(0)
    with page.expect_response(target) as refreshed:
        panel.get_by_role("button", name="刷新大盘").click()
    assert refreshed.value.ok and attempts == ["GET"] * 3
    expect(panel.locator("[data-cohort]")).to_contain_text("75.0%")
    page.evaluate("location.hash='samples//jc/all/revision/00'")
    expect(page.locator("main")).to_contain_text("样本分组链接无效")
    expect(page.locator("main tbody tr")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_contract_slice_preserves_project_and_opens_the_original_call(
    logged_page, width
):
    page = logged_page(width=width)
    page.evaluate("location.hash='voice/demo/service'")
    with page.expect_response("**/api/voice/projects/demo") as created:
        page.get_by_role("button", name="载入智能客服演示", exact=True).click()
    contract = created.value.json()
    expect(page.get_by_text("可判 5 / 6 通", exact=True)).to_be_visible()
    page.evaluate("location.hash='dashboard'")
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").press("Enter")
    picker = panel.get_by_label("样本分组")
    expect(picker.locator("option[value=contract]")).to_have_count(1)
    picker.select_option("contract")
    rows = panel.locator("[data-cohort]")
    expect(rows).to_have_count(2)
    group = rows.filter(has_text=contract["contract_no"])
    expect(group).to_contain_text("v1")
    expect(group).to_contain_text("有证据 0")
    expect(group).to_contain_text("待补证 6")
    expect(rows.filter(has_text="非语音样本")).to_contain_text("样本 4")
    link = group.get_by_role("link", name="查看合同", exact=False)
    path = "#voice/" + contract["project_id"] + "/1"
    expect(link).to_have_attribute("href", path + "/contract")
    assert link.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    with page.expect_response(lambda r: "/api/samples?" in r.url) as detail:
        group.get_by_role("link", name="全部样本 6 条", exact=False).press("Enter")
    samples = detail.value.json()
    assert len(samples) == 6
    expect(page.locator("main tbody tr")).to_have_count(6)
    expect(page.locator("main")).to_contain_text("合同 v1")
    sample = samples[0]
    page.get_by_role("link", name=sample["id"] + " 详情", exact=True).click()
    back = page.get_by_role("link", name="通话与合同目标")
    call = sample["meta"]["voice_call_id"]
    expect(back).to_have_attribute("href", path + "/call/" + call)
    back.click()
    expect(page.get_by_role("link", name="查看关联样本")).to_have_attribute(
        "href", "#samples/" + sample["id"]
    )
    page.reload()
    expect(page.get_by_role("link", name="查看关联样本")).to_have_attribute(
        "href", "#samples/" + sample["id"]
    )
    page.go_back()
    expect(back).to_be_visible()
    page.go_back()
    expect(page.locator("main tbody tr")).to_have_count(6)
    page.go_back()
    expect(picker).to_have_value("contract")
    expect(group).to_contain_text(contract["name"])


@pytest.mark.parametrize("width", [320, 1440])
def test_experiment_metric_opens_only_its_own_runs_and_rejects_stale_selection(
    logged_page, tmp_path, width
):
    from fdg.main import create_app
    from tests.support import client_for
    from tests.test_experiment_return_closure import past_observations
    from tests.test_optimization import act, start

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        live = past_observations(app, c)
        waiting = act(c, act(c, start(c), "search"), "gate")
        assert waiting["state"] == "approval"
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="指标分析")
    picker = page.locator("[data-open]")
    main = page.locator("main")
    panel.get_by_label("分析范围").select_option("current")
    panel.get_by_label("分析指标").select_option("waiting")
    panel.locator("[data-group]").click()
    link = panel.get_by_role("button", name="进入智能客服运营查看明细")
    expect(panel.locator("[data-aggregate]")).to_have_text("1 个")
    link.click()
    expect(picker).to_have_value(waiting["id"])
    expect(picker.locator("option")).to_have_count(1)
    page.reload()
    expect(picker).to_have_value(waiting["id"])
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.go_back()
    expect(panel.get_by_label("分析指标")).to_have_value("waiting")
    panel.get_by_label("分析指标").select_option("active")
    link.click()
    expect(picker).to_have_value(live["id"])
    expect(picker.locator("option")).to_have_count(1)
    expect(page.locator("[data-traffic]")).to_contain_text("目标实际候选比例 50%")
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_targets SET operation_id='other' WHERE tenant='jc'"
            ).rowcount
            == 1
        )
    page.reload()
    expect(main).to_contain_text("当前没有已核实的分流实验")
    expect(picker).to_have_count(0)
    expect(main.locator("[data-feed]")).to_have_count(0)
    page.go_back()
    expect(panel.locator("[data-aggregate]")).to_have_text("0 项")
    panel.get_by_label("分析指标").select_option("traffic_pending")
    expect(panel.locator("[data-aggregate]")).to_have_text("1 项")
    link.click()
    expect(picker).to_have_value(live["id"])
    expect(main).to_contain_text("无法确认当前分流")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.evaluate("location.hash='experiments//hl/active'")
    expect(main).to_contain_text("与当前租户不符")
    expect(picker).to_have_count(0)
    page.evaluate("location.hash='experiments//jc/other'")
    expect(main).to_contain_text("实验筛选链接无效")
    expect(picker).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1440])
def test_system_cohort_label_and_scope_survive_refresh_and_withdrawal(
    logged_page, tmp_path, width
):
    from fdg.main import create_app
    from tests.support import client_for
    from tests.test_capabilities import commit, request_body, sample

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET name='华东预约中心' WHERE tenant='jc' AND id='booking'"
        )
    with client_for(app) as c:
        sid = commit(c, request_body(sample("EQ-42")))["first_sample"]
        commit(c, request_body(sample("EQ-42"), target="service"))
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").press("Enter")
    picker = panel.get_by_label("样本分组")
    expect(picker.locator("option[value=target]")).to_have_text(
        "接入系统", timeout=1800
    )
    picker.select_option("target")
    rows = panel.locator("[data-cohort]")
    expect(rows).to_have_count(3)
    assert picker.bounding_box()["height"] >= 44
    assert rows.first.evaluate(
        "row => row.parentElement.scrollHeight <= row.parentElement.clientHeight + 1"
    )
    expect(panel).to_contain_text("已归属 2 条 · 2 个系统")
    expect(panel).to_contain_text("未归属 4 条")
    link = rows.filter(has_text="华东预约中心").locator('a[href*="/known/target/"]')
    expect(link).to_contain_text("1")
    assert link.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    link.press("Enter")
    main = page.locator("main")
    for _ in range(2):
        expect(main.locator("tbody tr")).to_have_count(1)
        expect(main).to_contain_text("华东预约中心")
        expect(main).to_contain_text(sid)
        page.reload()
    page.go_back()
    expect(picker).to_have_value("target")
    link.press("Enter")
    expect(main.locator("tbody tr")).to_have_count(1)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    page.reload()
    expect(main).to_contain_text("当前无可核验的系统归属")
    expect(main).not_to_contain_text("华东预约中心")
    expect(main.locator("tbody tr")).to_have_count(0)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'")
    page.reload()
    expect(main).to_contain_text("华东预约中心")
    expect(main.locator("tbody tr")).to_have_count(1)
    main.get_by_role("link", name="返回大盘", exact=True).click()
    expect(picker).to_have_value("target")
    expect(link).to_contain_text("1")
    page.get_by_label("切换租户", exact=True).select_option("hl")
    expect(panel.get_by_role("button", name="展开样本溯源")).to_be_visible()
    panel.get_by_role("button", name="展开样本溯源").click()
    expect(picker.locator("option[value=target]")).to_have_count(0)
    expect(panel).not_to_contain_text("华东预约中心")


@pytest.mark.parametrize("width", [320, 1440])
def test_environment_group_stays_identifiable_through_detail_and_return(
    logged_page, tmp_path, width
):
    from fdg.main import create_app
    from tests.support import client_for
    from tests.test_capabilities import PENDING, commit, request_body, sample

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        test = commit(
            c, request_body(sample("EQ-58", environment="test", events=[PENDING]))
        )["first_sample"]
        prod = commit(
            c,
            request_body(
                sample(
                    "EQ-58",
                    environment="production",
                    events=[dict(PENDING, status="REJECTED")],
                )
            ),
        )["first_sample"]
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").press("Enter")
    picker = panel.get_by_label("样本分组")
    expect(picker.locator("option[value=environment]")).to_have_text(
        "接入环境", timeout=2000
    )
    picker.select_option("environment")
    rows = panel.locator("[data-cohort]")
    expect(rows).to_have_count(3)
    expect(panel).to_contain_text("未归属 4 条")
    button = rows.filter(has_text="production").locator(
        'a[href*="/known/environment/"]'
    )
    expect(button).to_have_accessible_name(re.compile("production.*有时点证据 1 条"))
    assert button.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    button.press("Enter")
    main = page.locator("main")
    expect(main.locator("tbody tr")).to_have_count(1)
    expect(main).to_contain_text(prod)
    expect(main).not_to_contain_text(test)
    page.reload()
    expect(main).to_contain_text("production")
    main.get_by_role("link", name=prod + " 详情").click()
    expect(main.get_by_text("接入环境", exact=True)).to_be_visible()
    expect(main.get_by_text("production", exact=True)).to_be_visible()
    expect(main).to_contain_text("已拒绝")
    page.reload()
    expect(main.get_by_text("production", exact=True)).to_be_visible()
    page.go_back()
    expect(main).to_contain_text("production")
    main.get_by_role("link", name="返回大盘", exact=True).click()
    expect(picker).to_have_value("environment")
    expect(rows).to_have_count(3)
    page.get_by_label("切换租户", exact=True).select_option("hl")
    panel.get_by_role("button", name="展开样本溯源").click()
    expect(picker.locator("option[value=environment]")).to_have_count(0)


def monthly_samples(tmp_path):
    from fdg.core import connect

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.executemany(
            "UPDATE samples SET created_at=? WHERE tenant='jc' AND id=?",
            [
                ("2024-01-31T23:59:59.999999Z", "MC-01"),
                ("2024-02-29", "LC-07"),
                ("2024-04-01T00:00:00Z", "MC-03"),
                ("2024-05-31T23:59:00Z", "MC-02"),
            ],
        )
        db.executemany(
            """INSERT INTO samples
               SELECT tenant, ?, title, turns, score, uncertainty, tags, chat, outputs, trace,
                      json_set(meta,'$.family',?), revision, ?
               FROM samples WHERE tenant='jc' AND id=?""",
            [
                ("feb", "feb", "2024-03-01T06:00:00+08:00", "LC-07"),
                ("may", "may", "2024-05-01", "LC-07"),
                ("old", "old", "2022-12-01", "MC-01"),
                ("undated", "undated", "2024-02-30", "MC-01"),
            ],
        )


@pytest.mark.parametrize("width", [320, 1440])
def test_month_trend_and_snapshot_drill_preserve_gaps_scope_and_return(
    logged_page, tmp_path, width
):
    monthly_samples(tmp_path)
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").press("Enter")
    picker = panel.get_by_label("样本分组")
    with page.expect_response("**/dashboard/sample-groups?dimension=month") as response:
        picker.select_option("month")
    rows = response.value.json()
    assert sum(row["samples"] for row in rows) == 8
    trend = panel.get_by_role("region", name="入库月份趋势")
    expect(trend).to_be_visible(timeout=1800)
    expect(trend).to_contain_text("3 / 6")
    expect(trend).to_contain_text("50.0%")
    expect(trend).to_contain_text("中位数 75.0%")
    expect(trend).to_contain_text("P90 100.0%")
    expect(trend).to_contain_text("2024-01 → 2024-02")
    expect(trend).to_contain_text("下降 100.0 个百分点")
    expect(trend).to_contain_text("月份未知 1 条")
    expect(trend).to_contain_text("更早 1 条")
    expect(trend.locator("[data-month='2024-03']")).to_contain_text("无样本")
    expect(trend.locator("[data-month='2024-03'] a")).to_have_count(0)
    expect(trend.locator("[data-month='2024-02']")).to_contain_text("0.0%")
    expect(
        panel.locator("[data-cohort]").filter(has_text="入库月份未知")
    ).to_have_count(1)
    point = trend.get_by_role("link", name="2024-02 · 待补证 2 条")
    expect(point).to_have_attribute("href", "#samples//jc/missing/month/2024-02")
    assert point.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    point.press("Enter")
    expect(page.locator("main tbody tr")).to_have_count(2)
    page.reload()
    expect(page.locator("main tbody tr")).to_have_count(2)
    for key in ("feb", "LC-07"):
        expect(page.get_by_role("link", name=key + " 详情", exact=True)).to_be_visible()
    page.get_by_role("link", name="返回大盘", exact=True).click()
    expect(picker).to_have_value("month")
    expect(point).to_be_visible()
    page.reload()
    expect(picker).to_have_value("month")
    expect(point).to_be_visible()
    picker.select_option("revision")
    expect(trend).to_have_count(0)
    page.reload()
    expect(picker).to_have_value("revision")


@pytest.mark.parametrize("width", [320, 1440])
def test_month_range_filters_only_the_utc_trend_and_resets(
    logged_page, tmp_path, width
):
    monthly_samples(tmp_path)
    page = logged_page(width=width)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").click()
    panel.get_by_label("样本分组").select_option("month")
    trend = panel.get_by_role("region", name="入库月份趋势")
    start, end = (trend.get_by_label(label) for label in ("起始月份", "结束月份"))
    months = trend.locator("[data-month]")
    expect(start).to_have_value("2023-06")
    expect(end).to_have_value("2024-05")
    expect(months).to_have_count(12)
    groups = panel.locator("[data-cohort]")
    full_table = groups.all_text_contents()
    total = page.locator("[data-aggregate]").inner_text()

    start.fill("2024-02")
    end.fill("2024-04")
    expect(months).to_have_count(3)
    expect(trend).to_contain_text("有证据 / 样本 1 / 3")
    expect(trend).to_contain_text("33.3%")
    expect(trend).to_contain_text("月中位数 50.0%")
    expect(trend).to_contain_text("月 P90 90.0%")
    expect(trend).to_contain_text("没有相邻的有效月份")
    expect(trend).to_contain_text("月份未知 1 条 · 更早 2 条 · 更晚 2 条")
    expect(trend.get_by_role("link", name="2024-02 · 待补证 2 条")).to_have_attribute(
        "href", "#samples//jc/missing/month/2024-02"
    )
    start.fill("2024-03")
    end.fill("2024-03")
    expect(trend).to_contain_text("所选区间没有入库样本")
    expect(trend).not_to_contain_text(re.compile(r"NaN|Infinity|%|P90"))
    expect(trend.get_by_role("link")).to_have_count(0)

    for value, message in (
        ("", "请选择起始月份和结束月份"),
        ("2024-04", "起始月份不能晚于结束月份"),
        ("2023-03", "最多可选 12 个月"),
        ("0001-01", "最多可选 12 个月"),
    ):
        start.fill(value)
        expect(trend).to_contain_text(message)
        expect(months).to_have_count(0)
        expect(trend).not_to_contain_text(re.compile(r"NaN|Infinity|%"))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")

    start.fill("2022-12")
    end.fill("2022-12")
    expect(months).to_have_count(1)
    expect(months).to_have_attribute("href", "#samples//jc/all/month/2022-12")
    expect(trend).to_contain_text("有证据 / 样本 1 / 1")
    assert groups.all_text_contents() == full_table
    expect(page.locator("[data-aggregate]")).to_have_text(total)
    trend.get_by_role("button", name="恢复默认").click()
    expect(start).to_have_value("2023-06")
    expect(end).to_have_value("2024-05")
    expect(months).to_have_count(12)
    expect(trend).to_contain_text("有证据 / 样本 3 / 6")


def test_month_trend_does_not_compare_nonadjacent_or_undated_samples(
    logged_page, tmp_path
):
    from fdg.core import connect

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE samples SET created_at='2024-02-01' WHERE tenant='jc'")
        db.execute(
            "UPDATE samples SET created_at='2023-12-01' WHERE tenant='jc' AND id='LC-07'"
        )
    page = logged_page(width=390)
    panel = page.get_by_role("region", name="样本溯源")
    panel.get_by_role("button", name="展开样本溯源").click()
    panel.get_by_label("样本分组").select_option("month")
    trend = panel.get_by_role("region", name="入库月份趋势")
    expect(trend).to_contain_text("没有相邻的有效月份", timeout=1800)
    expect(trend).to_contain_text("75.0%")
    expect(trend).to_contain_text("中位数 50.0%")
    expect(trend).to_contain_text("P90 90.0%")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE samples SET created_at='no-date' WHERE tenant='jc'")
    page.reload()
    expect(trend).to_contain_text("没有可用于趋势的入库月份")
    expect(trend).not_to_contain_text("%")
    expect(trend.get_by_role("link")).to_have_count(0)
    expect(
        panel.get_by_role("link", name="入库月份未知 · 全部样本 4 条")
    ).to_be_visible()
