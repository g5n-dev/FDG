"""An issue must return to its own frozen objective, even with a shared sample."""

import os
import json

import pytest
from playwright.sync_api import expect
from fdg.core import connect
from tests.browser.test_opt_browser import fits
from tests.next.test_optimization_evidence import screenshot, create

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def new_issue(page, base, title):
    if MODE == "next":
        page.goto(base + "/#cases/new/MC-01")
    else:
        page.goto(base + "/#samples/MC-01")
        page.locator("#issue").click()
    page.locator("input[name=title]").fill(title)
    page.locator("textarea[name=reason]").fill("第二轮未沿用已确认的日期")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/cases")
    ) as created:
        page.get_by_role("button", name="创建问题单", exact=True).click()
    assert created.value.ok
    expect(page.get_by_role("heading", name=title, exact=True)).to_be_visible()
    return created.value.json()["id"]


@pytest.mark.parametrize("width", [390, 1440])
def test_issue_date_evidence_round_trip_is_not_a_success_reply_task(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    other = new_issue(page, fdg_url, "同一通话的另一件事")
    cid = new_issue(page, fdg_url, "日期与时刻未继承")
    page.get_by_role("link", name="创建调优任务").click()
    target = page.get_by_label("调优目标", exact=True)
    expect(target).to_be_visible()
    if target.input_value():
        submitted = create(page, False)
        pytest.fail(
            f"未选择目标即创建 {submitted['field']}，问题单绑定 {submitted['config'].get('issue')}"
        )
    expect(page.locator("[data-plan] button[type=submit]")).to_be_disabled()
    expect(page.locator("[data-issue]")).to_contain_text(cid)
    expect(page.locator("[data-issue]")).to_contain_text("日期与时刻未继承")
    target.select_option("dialogue.date")
    original = page.locator("input[value='MC-01']")
    original.uncheck()
    expect(page.locator("[data-plan] button[type=submit]")).to_be_disabled()
    original.check()
    fits(page)
    run = create(page, False)
    ref = {"id": cid, "version": 1}
    assert run["config"]["issue"] == ref and run["config"]["sample_ids"] == ["MC-01"]
    assert run["state"] == "handoff" and run["field"] == "dialogue.date"
    assert "gate" not in run and "proposal" not in run
    expect(
        page.locator("[data-objective]").get_by_text("不符合", exact=True)
    ).to_have_count(2)
    assert all(
        x["sample_id"] == "MC-01" and x["gold_version"] == 1
        for x in run["objective_checks"]
    )
    page.reload()
    back = page.get_by_role("link", name="返回原问题单")
    expect(back).to_have_attribute("href", "#cases/" + cid)
    expect(
        page.locator("[data-opt=gate],[data-opt=search],[data-opt=approve]")
    ).to_have_count(0)
    fits(page)
    screenshot(page, f"round11-issue-{MODE}-checks-{width}")
    back.click()
    task = page.locator(f'a[href="#optimization/{run["id"]}"]')
    expect(task).to_be_visible()
    expect(page.locator("body")).to_contain_text("问题单 v1")
    page.reload()
    expect(task).to_be_visible()
    fits(page)
    screenshot(page, f"round11-issue-{MODE}-return-{width}")
    task.click()
    expect(back).to_be_visible()
    page.goto(fdg_url + "/#cases/" + other)
    expect(
        page.get_by_role("heading", name="同一通话的另一件事", exact=True)
    ).to_be_visible()
    expect(task).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3") as db:
        row = db.execute(
            "SELECT data FROM opt_runs WHERE tenant='jc' AND id=?", (run["id"],)
        ).fetchone()
        assert json.loads(row[0])["config"]["issue"] == ref
        assert (
            db.execute(
                "SELECT count(*) FROM cases WHERE state='new' AND version=1"
            ).fetchone()[0]
            == 2
        )
        assert not db.execute("SELECT 1 FROM opt_gates").fetchone()


@pytest.mark.parametrize("width,stale", [(390, True), (1440, False)])
def test_finished_observations_return_only_verified_local_evidence(
    logged_page, fdg_url, tmp_path, width, stale
):
    from fdg.main import create_app
    from tests.support import client_for
    from tests.test_experiment_return_closure import past_observations

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c)
    page = logged_page(width=width)
    page.goto(fdg_url + "/#experiments/" + run["id"])
    finish = page.locator("[data-opt=finish]")
    expect(finish).to_be_visible()
    if stale:
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
                ).rowcount
                == 1
            )
    with page.expect_response(
        "**/api/optimization/" + run["id"] + "/finish"
    ) as receipt:
        finish.click()
    assert receipt.value.ok
    result = receipt.value.json()
    assert (
        result["restore"]["verified"]
        and not result["target"]["owner_run"]
        and not result["target"]["pct"]
    )
    assert ("proposal" in result) == (not stale)
    main = page.locator(".opt-root")
    for reload in (False, True):
        if reload:
            page.reload()
        expect(main).to_contain_text("候选流量归零")
        expect(main).not_to_contain_text("分流中")
        history = main.locator(".opt-log").filter(has_text="运行记录")
        expect(history).to_contain_text("接收实验请求")
        expect(history).to_contain_text("当时已分流")
        expect(main).not_to_contain_text("Invalid Date")
        if stale:
            expect(main).to_contain_text("未生成改善提案")
            expect(main).not_to_contain_text("当前未采集请求")
            expect(main).to_contain_text("60 条观测未计入改善结论")
            expect(main).not_to_contain_text("本地误报率下降")
        else:
            expect(main).to_contain_text("已生成独立复核提案，未全量发布")
            expect(main).to_contain_text("不能推断实际履约改善")
        fits(page)
    screenshot(page, f"round11-experiment-{MODE}-result-{width}")
