"""Two independent operators use real delivery APIs on each exported workbench."""

import os
import re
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
    expect(page.get_by_role("link", name="＋ 新建指标契约")).to_be_visible()
    # Explicit compatibility route for older drafts with customer signatures.
    view(page, fdg_url, "/legacy")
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


def test_contract_search_covers_later_pages_and_resets_the_cursor(
    fdg_url, logged_page, tmp_path
):
    from tests.test_delivery_contracts import act, same_time_editions

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde:
        current = act(fde, post(fde, URL, definition=definition()), "activate")
        same_time_editions(app, current, 28)
    page = logged_page(width=390)
    view(page, fdg_url, "/contracts")
    rows = page.locator("[data-contracts] article")
    pager = page.get_by_role("navigation", name="契约分页")
    expect(rows).to_have_count(24)
    expect(pager).to_contain_text("第 1 页")
    pager.get_by_role("button", name="下一页").click()
    expect(rows).to_have_count(4)
    expect(rows.last).to_contain_text("PERF-00001")
    fits(page)
    pager.get_by_role("button", name="上一页").click()
    expect(rows).to_have_count(24)
    search = page.get_by_role("searchbox", name="搜索契约")
    search.fill("perf-00001")
    expect(rows).to_have_count(1)
    expect(rows.first).to_contain_text("PERF-00001")
    expect(pager).not_to_be_visible()
    state = page.get_by_role("combobox", name="契约状态")
    state.select_option("draft")
    expect(page.locator("[data-contracts]")).to_contain_text("没有匹配的契约")
    search.clear()
    state.select_option("mine")
    expect(rows).to_have_count(24)
    expect(pager.get_by_role("button", name="上一页")).to_be_disabled()
    fits(page)

    # A slow aggregate must neither block the first page nor present its
    # 24 editions as a complete tenant count.
    pending = []
    page.route("**/api/delivery?section=overview", lambda route: pending.append(route))
    view(page, fdg_url, "")
    counts = page.locator("[data-dl-counts]")
    expect(counts).to_contain_text("正在核对全部契约")
    expect(rows).to_have_count(24)
    expect(counts.locator("strong").first).to_have_text("…")
    pager.get_by_role("button", name="下一页").click()
    expect(rows).to_have_count(4)
    assert len(pending) == 1
    pending.pop().continue_()
    expect(counts.locator("strong").first).to_have_text("28")
    expect(rows).to_have_count(4)
    fits(page)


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
        menu.get_by_role("link", name="指标契约与任务").click()
    else:
        view(page, fdg_url, "/new/" + pid)
    form = page.locator("[data-editor]")
    expect(form.locator("[name=number]")).to_have_value(doc["contract_no"])
    expect(form.locator("[name=end]")).to_have_value(doc["end_date"])
    expect(form.locator("[name=customer],[name=signatory]")).to_have_count(0)
    expect(form).to_contain_text("北极星")
    command(page, "保存并生成任务")
    metrics = page.locator("#dl-measures")
    expect(metrics).to_contain_text("演练项目")
    expect(metrics.locator("[data-kpi]")).to_have_count(5)
    expect(metrics).to_contain_text("3 / 5 可判")
    fits(page)
    picture(page, "voice")
    view(page, fdg_url, "/new/" + pid)
    expect(page.locator(".dl-root")).to_contain_text("该指标契约已登记")
    expect(page.locator("[data-editor]")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_delivery_dsl_preview_form_roundtrip_and_checklist(fdg_url, logged_page, width):
    import json
    from tests.test_delivery_contracts import blueprint

    page = logged_page(width=width)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    view(page, fdg_url, "/new")
    command(page, "编辑 DSL")
    source = page.locator("#dl-source")
    use = page.get_by_role("button", name="应用到表单")
    expect(use).to_be_disabled()
    command(page, "填入示例")
    expect(source).to_have_value(re.compile("DEMO-042"))
    assert json.loads(source.input_value()) == blueprint()
    command(page, "校验并预览")
    picker = page.locator("[name=previewTask]")
    picker.select_option("T3")
    sample = page.locator("[data-surface]")
    expect(sample).to_contain_text("改期成功率 ≥ 80%")
    expect(sample.locator("[data-confirm]")).to_have_count(2)
    expect(sample.locator("[data-confirm]").first).to_be_disabled()
    assert source.evaluate("node => node.scrollTop > 0")
    fits(page)
    picture(page, "dsl")
    expect(picker.locator("option")).to_have_count(5)
    picker.select_option("T5")
    expect(sample).to_contain_text("护栏 · 未授权改期率 ≤ 0%")
    expect(sample.locator("[name=signer],[name=received]")).to_have_count(0)
    source.fill("{")
    expect(use).to_be_disabled()
    expect(sample).to_have_count(0)
    command(page, "校验并预览")
    expect(page.locator("[data-dl-error]")).to_contain_text("JSON 格式有误")
    doc = blueprint()
    tasks = doc["definition"]["tasks"]
    tasks[0]["modules"].insert(
        1, {"type": "checklist", "items": ["核对 <日期>", "时段已确认"]}
    )
    page.locator("[data-file]").set_input_files(
        {
            "name": "delivery.json",
            "mimeType": "application/json",
            "buffer": json.dumps(doc, ensure_ascii=False).encode(),
        }
    )
    expect(source).to_have_value(re.compile("时段已确认"))
    command(page, "校验并预览")
    expect(use).to_be_enabled()
    expect(sample).to_contain_text("核对 <日期>")
    expect(sample.locator("日期")).to_have_count(0)
    use.click()
    first = page.locator("[data-task=T1]")
    first.locator("summary").click()
    expect(first.locator("[data-list]")).to_have_value("核对 <日期>\n时段已确认")
    first.locator("[data-list]").fill("核对 <日期>\n时段与回执一致")
    command(page, "编辑 DSL")
    saved = json.loads(source.input_value())["definition"]
    assert saved["tasks"][0]["modules"][1]["items"] == ["核对 <日期>", "时段与回执一致"]
    command(page, "取消编辑")
    command(page, "保存草稿")
    row = page.locator("[data-task-row=T1]")
    expect(row).to_be_visible()
    with page.expect_download() as download:
        command(page, "导出 DSL")
    exported = json.loads(download.value.path().read_text(encoding="utf-8"))
    assert exported == {"format": "fdg.delivery/v1", "definition": saved}
    command(page, "启用本版")
    confirm(page, "确认启用")
    row.get_by_role("button", name="提交凭据").click()
    box = page.get_by_role("dialog")
    box.locator("[name=reference]").fill("DSL-01")
    box.locator("[name=note]").fill("按原始凭据核对")
    box.get_by_role("button", name="提交独立验收").click()
    expect(box).to_be_visible()
    box.get_by_label("核对 <日期>").check()
    box.get_by_label("时段与回执一致").check()
    confirm(page, "提交独立验收")
    expect(row).to_contain_text("执行人已核对")
    reviewer = logged_page("approver", width=width)
    reviewer.goto(page.url)
    review = reviewer.locator("[data-task-row=T1]")
    expect(review.get_by_text("时段与回执一致", exact=True)).to_be_visible()
    review.get_by_role("button", name="验收通过").click()
    reviewer.get_by_role("dialog").locator("[name=note]").fill("已核实")
    confirm(reviewer, "验收通过")
    expect(review).to_contain_text("已验收")
    fits(reviewer)
    assert not errors


@pytest.mark.parametrize("width", [390, 1440])
def test_fde_runs_frozen_checks_and_pairs_then_hands_off(
    fdg_url, logged_page, tmp_path, width
):
    from tests.test_delivery_contracts import accept, act, blueprint, submit

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde, client_for(app, "approver") as ap:
        draft = post(fde, URL, definition=blueprint()["definition"])
        current = act(fde, draft, "activate")
        for i in (1, 2):
            current = accept(ap, submit(fde, current, i), i)
    page = logged_page(width=width, height=1150)
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    reads = []

    def observe(request):
        if request.method == "GET" and "/api/delivery" in request.url:
            reads.append(request.url.split("/api/delivery", 1)[1])

    page.on("request", observe)
    path = "/contract/" + current["id"] + "/1"
    view(page, fdg_url, path)
    page.get_by_role("link", name="开始评测").click()
    command(page, "预览判定")
    assert reads == [f"/contracts/{current['id']}/1/workspace"] * 2
    page.remove_listener("request", observe)
    panel = page.get_by_role("region", name="评测结果")
    expect(panel).to_contain_text("第 2 轮的「保存状态」")
    expect(panel).to_contain_text("第 4 轮恢复")
    expect(panel).to_contain_text("1 / 3")
    fits(page)
    picture(page, "baseline")
    command(page, "失败 2")
    expect(panel.locator("li:visible")).to_have_count(2)
    audit = panel.locator("[data-audit]")
    audit.locator("summary").click()
    expect(audit).to_contain_text("通过率 1 ÷ 3 = 33.33%")
    expect(audit).to_contain_text("覆盖率 3 ÷ 3 = 100%")
    field = audit.get_by_role("combobox", name="跟踪字段")
    field.select_option(label="日期")
    observed = audit.locator(".dl-trail b")
    expect(observed).to_have_text(["周六", "周六", "周日"])
    expect(audit).to_contain_text("精确匹配")
    field.select_option(label="时刻")
    expect(observed).to_have_text(["09:00"] * 3)
    expect(panel.locator("li:visible")).to_have_count(2)
    fits(page)
    command(page, "保存评测报告")
    command(page, "用此报告提交")
    box = page.get_by_role("dialog")
    expect(box.locator("[name=reference]")).to_have_value(re.compile("^eval_"))
    baseline_id = box.locator("[name=reference]").input_value()
    expect(box.locator("[name=reference]")).not_to_be_editable()
    box.locator("[name=note]").fill("已核对，说明由执行人填写")
    for check in box.get_by_role("checkbox").all():
        check.check()
    confirm(page, "提交独立验收")
    expect(page.locator("[data-task-row=T3]")).to_contain_text("待验收")
    reviewer = logged_page("approver", width=width)
    view(reviewer, fdg_url, path)
    expect(reviewer.get_by_role("link", name="开始评测")).to_have_count(0)
    expect(reviewer.locator("[data-task-row=T3]")).to_contain_text(
        "系统复核 · 检查点通过 1/3"
    )
    command(reviewer, "验收通过")
    reviewer.get_by_role("dialog").locator("[name=note]").fill("已复核基线偏差")
    confirm(reviewer, "验收通过")
    expect(reviewer.locator("[data-task-row=T3]")).to_contain_text("已验收")
    page.reload()
    page.get_by_role("link", name="版本对照", exact=True).click()
    command(page, "运行示例对照")
    expect(panel).to_contain_text("修复 1 笔 · 退化 1 笔")
    expect(panel).to_contain_text("共同可判 3 / 4")
    expect(panel.get_by_role("button", name="用此报告提交")).to_have_count(0)
    fits(page)
    picture(page, "comparison")
    command(page, "退化 1")
    expect(panel.locator("li:visible")).to_have_text(re.compile("R-03"))
    command(page, "缺证 1")
    expect(panel.locator("li:visible")).to_have_text(re.compile("R-04"))
    command(page, "用补证样例复跑 v3")
    expect(panel).to_contain_text("新增可比 1 笔")
    expect(panel).to_contain_text("4 / 4")
    command(page, "修复 1")
    expect(panel.locator("li:visible")).to_contain_text("R-01")
    command(page, "与上轮 v2 比")
    expect(panel).to_contain_text("共同可判 3 / 4")
    expect(panel.locator("li:visible")).to_have_count(4)
    command(page, "修复 1")
    expect(panel.locator("li:visible")).to_contain_text("R-03")
    command(page, "新增可比 1")
    expect(panel.locator("li:visible")).to_contain_text("R-04")
    expect(panel.locator("li:visible")).to_contain_text("上轮缺证")
    command(page, "与原版 v1 比")
    expect(panel).to_contain_text("共同可判 4 / 4")
    expect(panel.locator("li:visible")).to_have_count(4)
    fits(page)
    command(page, "用此报告提交")
    expect(box.locator("[name=reference]")).to_have_value(re.compile("^dbg_"))
    comparison_id = box.locator("[name=reference]").input_value()
    confirm(page, "提交独立验收")
    expect(page.locator("[data-task-row=T4]")).to_contain_text("待验收")
    expect(page.locator("[data-task-row=T5]")).to_contain_text("等待前置任务 T4")
    reviewer.reload()
    expect(reviewer.locator("[data-task-row=T4]")).to_contain_text(
        "系统复核 · 共同可判 4/4"
    )
    expect(reviewer.locator("[data-task-row=T4]")).to_contain_text(
        "较上轮 · 共同可判 3/4 · 正确 2 → 3 · 修复 1 · 退化 0 · 新增可比 1"
    )
    expect(reviewer.locator("[data-task-row=T4]")).not_to_contain_text("周六")
    command(reviewer, "验收通过")
    expect(reviewer.get_by_role("dialog")).to_contain_text("较上轮 · 共同可判 3/4")
    reviewer.get_by_role("dialog").locator("[name=note]").fill("已核对退化和缺证")
    confirm(reviewer, "验收通过")
    expect(reviewer.locator("[data-task-row=T4]")).to_contain_text("已验收")
    page.reload()
    t5 = page.locator("[data-task-row=T5]")
    expect(t5).to_contain_text("全期指标未全部达标")
    expect(t5.get_by_role("button", name="提交凭据")).to_have_count(0)
    command(page, "核对全期指标")
    expect(page.locator("#dl-measures")).to_be_focused()
    page.get_by_role("link", name="按回执评测").click()
    save = page.get_by_role("button", name="登记本批结果")
    out = page.locator("[data-output]")
    expect(save).to_be_disabled()
    command(page, "覆盖不足")
    expect(page.locator("[data-request-rows] tr")).to_have_count(12)
    command(page, "预览判定")
    expect(out).to_contain_text("83.33%")
    expect(out).to_contain_text("覆盖率不足")
    expect(out).to_contain_text("还需 1 笔可判")
    expect(out.locator('[data-kpi="success"]')).to_contain_text("80%")
    command(page, "查找缺证请求" if width == 390 else "缺证 2")
    expect(page.locator("[data-request-rows] tr")).to_have_count(2)
    field = page.get_by_label("第 11 笔业务编号")
    field.press("End")
    field.press_sequentially("-A")
    expect(field).to_be_focused()
    expect(field).to_have_value("R-11-A")
    expect(save).to_be_disabled()
    command(page, "护栏越线")
    expect(save).to_be_disabled()
    expect(page.locator("[name=reference]")).to_have_value("DEMO-042-护栏反例")
    command(page, "预览判定")
    expect(out).to_contain_text("未授权改期率」未达标")
    expect(out.locator('[data-kpi="success"]')).to_contain_text("81.82%")
    expect(out.locator('[data-kpi="unauthorized"]')).to_contain_text("8.33%")
    expect(out).to_contain_text("最多 0 笔计入 · 超出 1 笔")
    command(page, "不利结果 2")
    expect(page.locator("[data-request-rows] input").first).to_have_value("R-09")
    fits(page)
    picture(page, "guard")
    save.click()
    expect(t5).to_contain_text("未授权改期率」未达标")
    expect(t5.get_by_role("button", name="提交凭据")).to_have_count(0)
    page.get_by_role("link", name="按回执评测").click()
    command(page, "独立复测样例")
    expect(page.locator("[name=reference]")).to_have_value("DEMO-042-复测")
    command(page, "预览判定")
    expect(out).to_contain_text("2 / 2 项达标")
    page.locator("[data-request-rows] select").first.select_option("null")
    expect(save).to_be_disabled()
    page.locator("[data-request-rows] select").first.select_option("true")
    command(page, "预览判定")
    expect(out).to_contain_text("2 / 2 项达标")
    save.click()
    expect(t5.get_by_role("button", name="提交凭据")).to_be_visible()
    expect(page.get_by_text("登记客户签收")).to_have_count(0)
    expect(page.locator("[data-task-row]")).to_have_count(5)
    expect(page.locator("#dl-measures")).to_contain_text("91.67%")
    t5.get_by_role("button", name="提交凭据").click()
    # A literal reference may contain Markdown punctuation. It must round trip.
    review_id = "INDEPENDENT_01[Q2]`A`"
    box.locator("[name=reference]").fill(review_id)
    box.locator("[name=note]").fill("已复核独立样本和业务回执")
    for check in box.get_by_role("checkbox").all():
        check.check()
    confirm(page, "提交独立验收")
    expect(t5).to_contain_text("待验收")
    reviewer.reload()
    expect(reviewer.get_by_role("link", name="按回执评测")).to_have_count(0)
    command(reviewer, "验收通过")
    reviewer.get_by_role("dialog").locator("[name=note]").fill("已核对北极星和护栏")
    confirm(reviewer, "验收通过")
    expect(reviewer.locator("[data-task-row=T5]")).to_contain_text("已验收")
    page.reload()
    expect(page.locator(".dl-stats")).to_contain_text("100%")
    expect(page.locator(".dl-root")).to_contain_text("演练已完成")
    with page.expect_download() as download:
        command(page, "导出进度")
    exported = download.value.path().read_text(encoding="utf-8")
    assert (
        "北极星" in exported and "未授权改期率" in exported and "R-09" not in exported
    )
    assert "签收" not in exported and "客户" not in exported
    for identifier in (baseline_id, comparison_id):
        assert exported.count(f"`{identifier}`") == 2  # task and history
    assert exported.count(f"`` {review_id} ``") == 2
    assert "核算业务回执 · `DEMO-042-护栏反例` · 未达标" in exported
    assert "核算业务回执 · `DEMO-042-复测` · 达标" in exported
    assert "覆盖 91.667%" in exported and "已核对 已核对" not in exported
    fits(page)
    assert not errors


def test_io_field_history_keeps_the_hidden_turn_unknown(fdg_url, logged_page, tmp_path):
    from tests.test_delivery_contracts import accept, act, blueprint, submit

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde, client_for(app, "approver") as ap:
        spec = blueprint()["definition"]
        spec["tasks"][2]["modules"][2]["mode"] = "io"
        current = act(fde, post(fde, URL, definition=spec), "activate")
        for i in (1, 2):
            current = accept(ap, submit(fde, current, i), i)
    page = logged_page(width=390)
    view(page, fdg_url, "/contract/" + current["id"] + "/1")
    page.get_by_role("link", name="开始评测").click()
    command(page, "预览判定")
    panel = page.get_by_role("region", name="评测结果")
    expect(panel).to_contain_text("第 3 轮的「对外回复」")
    command(page, "缺证 1")
    hidden = panel.locator("li:visible")
    expect(hidden).to_contain_text("第 2 轮")
    expect(hidden).not_to_contain_text("周六")
    panel.locator("[data-audit] summary").click()
    expect(panel).to_contain_text("通过率 1 ÷ 2 = 50%")
    expect(panel).to_contain_text("覆盖率 2 ÷ 3 = 66.67%")
    panel.get_by_role("combobox", name="跟踪字段").select_option(label="日期")
    expect(panel.locator(".dl-trail b")).to_have_text(["未知", "周六", "周日"])
    fits(page)


def test_comparison_rechecks_the_selected_local_batch(fdg_url, logged_page, tmp_path):
    from copy import deepcopy

    from tests.test_debug_workspace import batch, ok
    from tests.test_delivery_contracts import act, blueprint

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde:
        body = deepcopy(batch(fde))
        body["records"][0].update({"标准": "完成", "新版": "完成"})
        baseline = ok(fde.post("/api/debug/runs", json=body))
        original = baseline["id"]
        # Identical scores, but the other report replaced False with 0.
        other = deepcopy(body)
        other["records"][0]["原版"] = 0
        swapped = ok(fde.post("/api/debug/runs", json=other))
        changed = swapped["id"]
        assert original != changed and swapped["summary"] == baseline["summary"]
        spec = blueprint()["definition"]
        first = spec["tasks"][0]
        module = spec["tasks"][3]["modules"][1]
        module.update(source="local", baseline_run=original)
        first.update(evidence="debug", modules=[module, *first["modules"][-2:]])
        current = act(fde, post(fde, URL, definition=spec), "activate")

    page = logged_page(width=390)
    view(page, fdg_url, "/contract/" + current["id"] + "/1")
    page.locator("[data-task-row=T1]").get_by_role("link", name="版本对照").click()
    follow = page.get_by_role("link", name="按约定基线复跑")
    expect(follow).to_have_attribute("href", re.compile("parent=" + original))
    picker = page.get_by_role("combobox", name="已有报告", exact=True)
    expect(picker).to_contain_text(original[-8:])
    expect(picker).to_contain_text(changed[-8:])
    panel = page.get_by_role("region", name="评测结果")
    ready = panel.get_by_role("button", name="用此报告提交")
    picker.select_option(original)
    command(page, "查看报告")
    expect(ready).to_be_visible()
    picker.select_option(changed)
    expect(ready).to_have_count(0)
    command(page, "查看报告")
    expect(panel).to_contain_text("变更了任务约定的基线或样本")
    expect(ready).to_have_count(0)
    fits(page)
    picker.select_option(original)
    command(page, "查看报告")
    ready.click()
    expect(page.get_by_role("dialog").locator("[name=reference]")).to_have_value(
        original
    )
    confirm(page, "提交独立验收")
    expect(page.locator("[data-task-row=T1]")).to_contain_text("待验收")


def test_metric_form_generates_review_and_displays_exact_boundaries(
    fdg_url, logged_page
):
    from tests.test_delivery_contracts import blueprint

    page = logged_page(width=390)
    view(page, fdg_url, "")
    page.get_by_role("link", name="＋ 新建指标契约").click()
    form = page.locator("[data-editor]")
    expect(form.get_by_role("region", name="北极星指标")).to_be_visible()
    expect(
        form.locator("[name=customer],[name=signatory],[name=document]")
    ).to_have_count(0)
    expect(form).not_to_contain_text("签收")
    command(page, "＋ 添加护栏")
    expect(form.get_by_role("region", name="护栏指标 1")).to_be_visible()
    command(page, "移除护栏")
    data = blueprint()["definition"]
    for field in ("project", "start", "end"):
        form.locator(f"[name={field}]").fill(data[field])
    for field in ("metric", "scope", "numerator", "source"):
        form.locator(f"[data-goal] [name={field}]").fill(data["north_star"][field])
    form.locator("[name=collection]").select_option("totals")
    fits(page)
    command(page, "预览生成的任务")
    expect(form.locator("[data-task]")).to_have_count(5)
    command(page, "保存草稿")
    command(page, "启用本版")
    confirm(page, "确认启用")
    expect(page.locator("[data-task-row]")).to_have_count(5)
    box = page.get_by_role("dialog")
    command(page, "登记统计")
    estimate = box.locator("[data-estimate]")
    box.locator("[name=total]").fill("1000000")
    box.locator("[name=known]").fill("899999")
    box.locator("[name=numerator]").fill("800000")
    expect(estimate).to_contain_text("89.9999%")
    expect(estimate).to_contain_text("覆盖率不足")
    for key, value in (("total", "12"), ("known", "10"), ("numerator", "11")):
        box.locator(f"[name={key}]").fill(value)
    expect(estimate).to_contain_text("请核对数量")
    box.locator("[name=numerator]").fill("8")
    expect(estimate).to_contain_text("8/10 = 80%")
    expect(estimate).to_contain_text("10/12 = 83.33%")
    expect(estimate).to_contain_text("覆盖率不足")
    box.locator("[name=reference]").fill("去重前台账")
    confirm(page, "登记并核对")
    expect(page.locator("#dl-measures")).to_contain_text("覆盖率不足")
    command(page, "登记统计")
    box.locator("[name=total]").fill("11")
    expect(estimate).to_contain_text("10/11 = 90.91%")
    expect(estimate).to_contain_text("预计满足本条")
    box.locator("[name=reference]").fill("已核实重复入账")
    confirm(page, "登记并核对")
    expect(page.locator("#dl-measures")).to_contain_text("90.91%")
    fits(page)


def test_metric_receipt_import_resets_old_preview_and_locates_duplicates(
    fdg_url, logged_page, tmp_path
):
    import json
    from tests.test_delivery_contracts import act, blueprint, outcomes

    app = create_app(tmp_path / "browser.sqlite3", testing=True, workers=False)
    with client_for(app) as fde:
        c = act(fde, post(fde, URL, definition=blueprint()["definition"]), "activate")
        batch = outcomes(fde)

    page = logged_page(width=390)
    view(page, fdg_url, "/outcomes/" + c["id"] + "/1")
    save = page.get_by_role("button", name="登记本批结果")
    with page.expect_download() as dl:
        command(page, "下载模板")
    template = json.loads(dl.value.path().read_text(encoding="utf-8"))
    assert template["rows"] == [
        dict(id="", observed=dict(success=None, unauthorized=None))
    ]
    command(page, "独立复测样例")
    expect(page.locator("[name=reference]")).to_have_value(batch["reference"])
    command(page, "预览判定")
    expect(save).to_be_enabled()

    def upload(data):
        with page.expect_file_chooser() as chooser:
            command(page, "导入 JSON")
        chooser.value.set_files(
            dict(
                name="outcomes.json",
                mimeType="application/json",
                buffer=json.dumps(data).encode(),
            )
        )

    batch["reference"] = "SYNTH-13"
    batch["rows"].append(dict(id=" R-01 ", observed={"success": True}))
    upload(batch)
    expect(page.locator("[data-dl-error]")).to_contain_text("导入失败，第 13 笔")
    expect(page.locator("[name=reference]")).to_have_value("DEMO-042-复测")
    expect(save).to_be_disabled()
    expect(page.locator("[data-output]")).not_to_contain_text("2 / 2 项达标")
    expect(page.get_by_role("button", name="独立复测样例")).to_have_attribute(
        "aria-pressed", "false"
    )

    batch["rows"][-1]["observed"]["unauthorized"] = False
    upload(batch)
    expect(page.locator("[name=reference]")).to_have_value("SYNTH-13")
    expect(page.locator("[data-steps]")).to_contain_text("1 / 2 页")
    command(page, "预览判定")
    last = page.get_by_label("第 13 笔业务编号")
    expect(last).to_be_focused()
    assert "第 13 笔与第 1 笔" in last.evaluate("el => el.validationMessage")
    expect(save).to_be_disabled()
    last.fill("R-13")
    command(page, "预览判定")
    out = page.locator("[data-output]")
    expect(out).to_contain_text("2 / 2 项达标")
    expect(out).to_contain_text("10 / 12 可判")
    expect(out).to_contain_text("共 13 笔")
    command(page, "上一页")
    expect(page.locator("[data-request-rows] tr")).to_have_count(12)
    expect(save).to_be_enabled()
    command(page, "缺证 1")
    expect(page.locator("[data-request-rows] input")).to_have_value("R-12")
    save.click()
    expect(page.locator("#dl-measures")).to_contain_text("共 13 笔")
    expect(page.locator("#dl-measures")).to_contain_text("SYNTH-13")
    fits(page)
