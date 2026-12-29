"""Two independent operators use real delivery APIs on each exported workbench."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.support import client_for
from tests.test_delivery_contracts import URL, definition, post
from tests.test_optimization import start


def view(page, url, route):
    page.goto(url + "/#delivery" + route)
    expect(page.locator(".dl-root h1")).to_have_text("项目交付")


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth"), page.url
    for el in page.locator(".dl-root .panel").all():
        assert el.evaluate("e=>e.scrollWidth<=e.clientWidth+1")


def picture(page, name):
    destination = os.environ.get("FDG_DELIVERY_UI")
    if destination:
        base = Path(destination)
        base.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=str(base / (name + "-" + str(page.viewport_size["width"]) + ".png")),
            full_page=True,
        )


def confirm(page, label):
    box = page.get_by_role("dialog")
    box.get_by_role("button", name=label, exact=True).click()
    expect(box).not_to_be_visible()


def command(page, name):
    page.locator(".dl-root").get_by_role("button", name=name, exact=True).click()


@pytest.mark.parametrize("width", [390, 1440])
def test_contract_editor_signoff_and_cascade(fdg_url, logged_page, width):
    page = logged_page(width=width)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    view(page, fdg_url, "")
    fits(page)
    page.locator(".dl-root").get_by_role("link", name="＋ 新建合同").click()
    form = page.locator("[data-editor]")
    expect(form).to_be_visible()
    data = definition()
    for key in ["customer", "project", "title", "number", "signatory", "start", "end"]:
        form.locator("[data-general] [name=" + key + "]").fill(data[key])
    for key in ["title", "scope", "metric", "threshold", "minimum", "coverage"]:
        form.locator("[data-clause] [name=" + key + "]").fill(
            str(data["clauses"][0][key])
        )
    fits(page)
    command(page, "保存并生成任务")
    expect(page.locator("[data-task-row]")).to_have_count(6)
    page.locator(".dl-root").get_by_role("link", name="编辑任务", exact=True).click()
    command(page, "＋ 新增任务")
    expect(form.locator("[data-task]")).to_have_count(7)
    expect(form.locator("[data-weight]")).to_contain_text("105%")
    command(page, "移除此任务")
    expect(form.locator("[data-task]")).to_have_count(6)
    command(page, "保存草稿")
    command(page, "启用本版")
    confirm(page, "确认启用")
    expect(page.locator(".dl-stats")).to_contain_text("0 / 6")
    url = page.url
    picture(page, "initial")
    command(page, "登记统计")
    box = page.get_by_role("dialog")
    for k, v in [
        ("total", "11"),
        ("known", "10"),
        ("numerator", "8"),
        ("reference", "全期统计-001"),
    ]:
        box.locator("[name=" + k + "]").fill(v)
    confirm(page, "登记并核对")
    expect(page.locator("#dl-measures")).to_contain_text("80%")
    ap = logged_page("approver", width=width)
    for i in range(1, 7):
        task = "[data-task-row=T" + str(i) + "]"
        page.locator(task).get_by_role(
            "button", name="登记客户签收" if i == 6 else "提交凭据"
        ).click()
        box.locator("[name=reference]").fill("交付凭据-" + str(i))
        box.locator("[name=note]").fill("按约定范围核对")
        confirm(page, "提交独立验收")
        expect(page.locator(task)).to_contain_text("待验收")
        ap.goto(url)
        if i != 1:
            ap.reload()
        expect(ap.locator(task)).to_contain_text("待验收")
        fits(ap)
        ap.locator(task).get_by_role(
            "button", name="核实签收" if i == 6 else "验收通过"
        ).click()
        ap.get_by_role("dialog").locator("[name=note]").fill("已复核凭据")
        confirm(ap, "验收通过")
        expect(ap.locator(task)).to_contain_text("已验收")
        page.reload()
        expect(page.locator(task)).to_contain_text("已验收")
    expect(page.locator(".dl-root")).to_contain_text("签收已核验")
    fits(page)
    picture(page, "accepted")
    with page.expect_download() as download:
        command(page, "导出进度")
    content = download.value.path().read_text(encoding="utf8")
    assert "验收 100%" in content and "交付凭据-6" in content
    assert "阈值" in content and "最低覆盖率" in content and "已覆盖期末" in content
    page.locator("[data-task-row=T3] [data-dl^=withdraw]").click()
    box.locator("[name=note]").fill("基线版本撤回")
    confirm(page, "撤回交付凭据")
    expect(page.locator(".dl-stats")).to_contain_text("25%")
    view(page, fdg_url, "")
    expect(page.locator("[data-contracts]")).to_contain_text("25%")
    fits(page)
    picture(page, "home")
    assert not errors


def test_date_and_worklist_follow_immutable_run(fdg_url, logged_page, tmp_path):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        from tests.test_delivery_contracts import act

        run = start(c, sample_ids=["MC-01"], objective="dialogue.date")
        contract = act(c, post(c, URL, definition=definition()), "activate")
    page = logged_page(width=390)
    view(page, fdg_url, "/work")
    page.get_by_role("link", name="日期继承待复验").click()
    page.get_by_role("link", name="日期继承复验").click()
    command(page, "提交修订并回放")
    dialog = page.get_by_role("dialog")
    dialog.locator("[name=version]").fill("date-v2")
    dialog.locator("[name=acceptance]").select_option("date-boundaries@1")
    dialog.locator("[name=note]").fill("核对全部检查点")
    confirm(page, "提交日期修订")
    expect(page.locator(".dl-root")).to_contain_text("待审批")
    fits(page)
    picture(page, "date")
    ap = logged_page("approver")
    view(ap, fdg_url, "/date/" + run["id"])
    command(ap, "执行日期独立验收")
    ap.get_by_role("dialog").locator("[name=note]").fill("执行日期专门验收")
    confirm(ap, "执行日期验收")
    expect(ap.locator(".dl-root")).to_contain_text("已验收")
    assert ap.locator(".dl-root").get_by_text("MC-01", exact=False).count() == 0
    view(page, fdg_url, "/contract/" + contract["id"] + "/1")
    page.locator("[data-task-row=T1]").get_by_role("button", name="提交凭据").click()
    dialog.locator("[name=kind]").select_option("date")
    picker = dialog.get_by_label("最近可用的凭据")
    picker.select_option(run["id"])
    expect(dialog.locator("[name=reference]")).to_have_value(run["id"])
    dialog.locator("[name=note]").fill("引用核验通过的日期修订")
    fits(page)
    picture(page, "picker")
    confirm(page, "提交独立验收")
    expect(page.locator("[data-task-row=T1]")).to_contain_text("待验收")


def test_budget_approval_creates_one_linked_successor(fdg_url, logged_page, tmp_path):
    from tests.test_delivery_work import items
    from tests.test_optimization import act, ok

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as client:
        old = act(client, start(client, max_replays=1), "search")
        assert old["state"] == "review"
        (item,) = items(client, "budget")
        page = logged_page(width=390)
        view(page, fdg_url, "/work/item/" + item["id"])
        form = page.locator("[data-rebuild]")
        expect(form.locator("[name=max_rounds]")).to_have_value("3")
        form.locator("[name=max_replays]").fill("125")
        form.locator("[name=note]").fill("核对原始回放容量")
        command(page, "预览新快照")
        expect(page.locator("[data-preview]")).to_contain_text("125 条")
        fits(page)
        picture(page, "budget")
        command(page, "提交独立核准")
        expect(page.locator(".dl-root")).to_contain_text("待核准")
        reviewer = logged_page("approver", width=390)
        view(reviewer, fdg_url, "/work/item/" + item["id"])
        expect(reviewer.locator(".dl-root")).to_contain_text("申请 125 条")
        command(reviewer, "批准并冻结")
        reviewer.get_by_role("dialog").locator("[name=note]").fill(
            "已复核试验范围与额度"
        )
        confirm(reviewer, "批准并冻结")
        expect(reviewer.locator("[data-work-list]")).to_contain_text("没有待办")
        page.reload()
        expect(page.locator(".dl-root")).to_contain_text("已交接")
        page.get_by_role("link", name="后继任务", exact=True).click()
        expect(page.locator("[data-opt^='go:optimization/opt_']")).to_contain_text(
            "前序快照"
        )
        assert len(ok(client.get("/api/optimization"))["runs"]) == 2


@pytest.mark.parametrize("width", [390, 1440])
def test_recovered_approval_returns_to_original_plan(fdg_url, logged_page, tmp_path, width):
    from tests.test_delivery_experiments import plan, shift_source

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde:
        run = plan(fde)
    shift_source(app, 1)
    page = logged_page(width=width)
    view(page, fdg_url, "/work/" + run["id"])
    command(page, "核对失效审批")
    rows = page.locator("[data-work-list]")
    expect(rows).to_contain_text("审批依据变化")
    shift_source(app, -1)
    command(page, "核对失效审批")
    expect(rows).not_to_contain_text("审批依据变化")
    expect(rows).to_contain_text("补齐证据")
    page.locator("[data-view]").select_option("done")
    expect(rows).to_contain_text("审批依据已恢复")
    rows.get_by_role("link", name="审批依据已恢复", exact=False).click()
    expect(page.locator(".dl-root")).to_contain_text("已交接")
    expect(page.locator(".dl-timeline")).to_contain_text("撤下审批提醒 · 系统")
    expect(page.locator("[data-rebuild]")).to_have_count(0)
    expect(page.get_by_role("link", name="后继任务")).to_have_count(0)
    fits(page)
    if os.environ.get("FDG_DELIVERY_UI"):
        expect(page.locator(".toast")).not_to_be_visible()
        picture(page, "approval-return")
    page.get_by_role("link", name="原始快照", exact=True).click()
    expect(page.locator(".opt-kicker").first).to_contain_text(run["id"])
    expect(page.locator(".opt-root")).to_contain_text("待审批")


def test_imported_observations_and_ineligible_approval(fdg_url, logged_page, tmp_path):
    import json
    from tests.test_delivery_experiments import launch, plan

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as c, client_for(app, "approver") as ap:
        expired = plan(c)
        run = launch(c, ap, observation_source="imported")
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE opt_runs SET data=json_set(data,'$.approval_deadline','2001-01-01') WHERE id=?",
                (expired["id"],),
            )
    page = logged_page(width=390)
    page.goto(fdg_url + "/#experiments/" + expired["id"])
    expect(page.locator(".opt-root")).to_contain_text("审批已过期")
    expect(page.locator("[data-opt=approve]")).to_have_count(0)
    page.get_by_role("button", name="核对与重建").click()
    command(page, "核对失效审批")
    expect(page.locator("[data-work-list]")).to_contain_text("审批已过期")
    page.goto(fdg_url + "/#experiments/" + run["id"])
    form = page.locator("[data-feed]")
    expect(form.locator("[name=count]")).to_have_count(0)
    field = form.locator("[name=items]")
    field.fill("bad-json")
    form.get_by_role("button").click()
    expect(page.locator("[data-opt-error]")).to_contain_text("JSON 数组")
    field.fill(
        json.dumps([{"request_id": "test", "user_id": "unit", "status": "PENDING"}])
    )
    form.get_by_role("button").click()
    expect(page.locator("[data-batch]")).to_contain_text("逐笔导入")
    expect(page.locator("[data-observation-source]")).to_contain_text("隔离复算")
    expect(form.locator("[name=items]")).to_have_value("")


def test_trial_proposal_requires_independent_disposition(
    fdg_url, logged_page, tmp_path
):
    from tests.test_experiment_return_closure import past_observations
    from tests.test_optimization import act

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as c:
        r = act(c, past_observations(app, c, source="generated"), "finish")
    page = logged_page("approver", width=390)
    page.goto(fdg_url + "/#experiments/" + r["id"])
    page.get_by_role("button", name="提案处置与外部回执").click()
    command(page, "采纳提案")
    page.get_by_role("dialog").locator("[name=note]").fill("仅作演练")
    confirm(page, "采纳提案")
    expect(page.locator(".dl-root")).to_contain_text("仅采纳为演练方案")
    fits(page)
    picture(page, "trial")
    page.goto(fdg_url + "/#experiments/" + r["id"])
    current = page.locator(".opt-between").filter(has=page.locator(".opt-kicker")).first
    expect(current).to_contain_text("提案仅供演练")
    expect(current).not_to_contain_text("待复核提案")
    expect(page.locator(".opt-log").filter(has_text="运行记录")).to_contain_text(
        "待复核提案"
    )
    executor = logged_page()
    view(executor, fdg_url, "/proposal/" + r["id"])
    expect(executor.locator(".dl-root")).to_contain_text("仅采纳为演练方案")
    expect(executor.get_by_role("button", name="登记外部生效回执")).to_have_count(0)


def test_tenant_rule_requires_separate_confirmation(
    fdg_url, logged_page, tmp_path, monkeypatch
):
    from fdg import site_browser
    from fdg.core import dump
    from tests.test_delivery_site import draft, rule, status_fields
    from tests.test_site_scan import config, observation

    sites = tmp_path / "sites.json"
    sites.write_text(dump([config()]), encoding="utf-8")
    monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(sites))
    raw = observation()
    status_fields(raw)
    monkeypatch.setattr(site_browser, "scan", lambda *args: raw)
    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as c:
        site = draft((app, c, sites, raw), "ui-site-test")
    values = rule(site, "B")
    page = logged_page(width=390)
    view(page, fdg_url, "/mappings")
    expect(page.locator(".dl-root")).to_contain_text("范围未知")
    page.get_by_role("link", name="新增业务口径").click()
    form = page.locator("[data-mapping]")
    for key in ("primary", "result", "time"):
        form.locator("[name=" + key + "]").select_option(values[key])
    form.locator("[name=name]").fill("工单跟进")
    form.locator("[name=reference]").fill("授权确认单")
    for i, code in enumerate(("DONE", "CANCELLED")):
        form.locator("[data-code]").nth(i).locator("[name=code]").fill(code)
        case = form.locator("[data-example]").nth(i)
        case.locator("[name=id]").fill("用例" + str(i))
        case.locator("[name=code]").fill(code)
        case.locator("[name=elapsed_hours]").fill("12")
    fits(page)
    command(page, "确认口径并复验")
    expect(page.locator(".dl-root")).to_contain_text("映射 v1")
    expect(page.locator(".dl-root")).to_contain_text("2 / 2 通过")
    form.locator("[data-code]").nth(1).locator("[name=value]").select_option("pending")
    command(page, "确认口径并复验")
    expect(page.locator(".dl-root")).to_contain_text("映射 v2")
    expect(page.locator(".dl-root")).to_contain_text("预期 失败 · 实际 待定")
    fits(page)
    picture(page, "mapping")
    view(page, fdg_url, "/work")
    expect(page.locator("[data-work-list]")).to_contain_text("状态字典与用例不符")


def test_voice_contract_reuses_version_and_actual_denominator(
    fdg_url, logged_page, tmp_path
):
    from tests.test_optimization import ok
    from tests.test_voice_contract import DEMO

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as c:
        doc = ok(c.post(DEMO, json={}))
    page = logged_page(width=390)
    pid = doc["project_id"] + "/" + str(doc["version"])
    if os.environ.get("FDG_TEST_FRONTEND") == "next":
        page.goto(fdg_url + "/#voice/" + pid + "/assessments")
        menu = page.get_by_role("navigation", name="语音项目视图")
        review = menu.get_by_role("link", name="项目复验待办")
        expect(review).to_have_attribute("href", "#delivery/work/" + doc["project_id"])
        review.click()
        expect(page.get_by_role("heading", name="来源关联待办")).to_be_visible()
        page.goto(fdg_url + "/#voice/" + pid)
        menu.get_by_role("link", name="交付合同与任务").click()
    else:
        view(page, fdg_url, "/new/" + pid)
    form = page.locator("[data-editor]")
    expect(form.locator("[name=number]")).to_have_value(doc["contract_no"])
    expect(form.locator("[name=end]")).to_have_value(doc["end_date"])
    form.locator("[name=customer]").fill("演练客户")
    form.locator("[name=signatory]").fill("演练代表")
    command(page, "保存并生成任务")
    metrics = page.locator("#dl-measures")
    expect(metrics).to_contain_text("演练项目")
    expect(metrics.locator(".dl-fact")).to_have_count(5)
    expect(metrics).to_contain_text("3 / 5 可判")
    fits(page)
    picture(page, "voice")
    view(page, fdg_url, "/new/" + pid)
    expect(page.locator(".dl-root")).to_contain_text("该合同已登记")
    expect(page.locator("[data-editor]")).to_have_count(0)
