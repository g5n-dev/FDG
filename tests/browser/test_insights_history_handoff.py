"""A dated case receipt, mode filtering and deep report navigation in both clients."""

import json
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_issue_optimization import new_issue
from tests.browser.test_case_verification_handoff import move, run
from tests.browser.test_insights_recompute_handoff import details, MODE, OUT
from tests.test_insights_history_closure import add_history


@pytest.mark.parametrize("width", [390, 1440])
def test_report_beyond_latest_batch_returns_to_exact_case(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")
    other = new_issue(page, fdg_url, "同样本另一诉求")
    cid = new_issue(page, fdg_url, "追溯预约历史")
    move(page, cid, "转为诊断中", "核实预约日期")
    move(page, cid, "转为待验证", "核对原始约定")
    page.get_by_role("link", name="运行复验").click()
    original = run(page)
    assert original.request.post_data_json["issue"] == {"id": cid, "version": 3}
    report = original.json()
    eid = report["id"]
    assert report["report"]["mode"] == "full"
    page.get_by_role("link", name="返回原问题单").click()
    expect(page.locator("[data-verification]")).to_contain_text(eid)
    with connect(path, write=True) as db:
        add_history(db, eid, 200)
    go(page, fdg_url, "insights", "评测与分析")
    page.get_by_label("选择评测范围").select_option("full")
    expect(page.locator(".wb-view")).to_contain_text("1 次运行", timeout=2200)
    status = page.locator("[data-report-range]")
    expect(status).to_contain_text("匹配 1 条")
    page.get_by_label("选择评测范围").select_option("")
    expect(status).to_contain_text("匹配 201 条")
    with page.expect_response("**/api/insights?*before=*") as prev:
        page.get_by_role("link", name="更早一批").click()
    assert [r["id"] for r in prev.value.json()["runs"]] == [eid]
    page.reload()
    expect(status).to_contain_text("本批 1 条")
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    target = OUT / f"round23-history-{MODE}-{width}"
    page.screenshot(path=target.with_suffix(".png"), animations="disabled")
    if MODE == "native":
        expect(button(page, "明细")).to_be_in_viewport(ratio=1, timeout=1000)
    page.get_by_role("link", name="更新一批").click()
    expect(status).to_contain_text("本批 200 条")
    search = page.get_by_role("textbox", name="报告编号", exact=True)
    search.fill(eid + "-missing")
    button(page, "查找报告").click()
    expect(status).to_contain_text("匹配 0 条")
    expect(page.get_by_role("link", name="返回原问题单")).to_have_count(0)
    search.fill(eid)
    button(page, "查找报告").click()
    back = page.get_by_role("link", name="返回原问题单")
    expect(back).to_have_attribute("href", "#cases/" + cid)
    back.click()
    expect(page.get_by_role("heading", name="追溯预约历史", exact=True)).to_be_visible()
    move(page, cid, "验证并关闭", "核对确认预约结果")
    with page.expect_response("**/api/insights?report_id=" + eid) as hit:
        page.locator("[data-closure]").locator("..").get_by_role(
            "link", name="核对历史报告"
        ).click()
    data = hit.value.json()
    assert data["case_id"] == cid != other and data["total"] == 1
    assert data["runs"][0]["report"] == report["report"]
    page.reload()
    expect(search).to_have_value(eid)
    details(page)
    action = button(page, "按原条件复算")
    with page.expect_response("**/evaluations/" + eid + "/recompute") as checked:
        action.click()
    assert checked.value.json() == {
        "source_id": eid,
        "same": True,
        "draft": True,
        "report": report["report"],
    }
    expect(page.locator("[data-recompute]")).to_contain_text("与原报告一致")
    fits(page)
    page.locator("[data-recompute]").scroll_into_view_if_needed()
    page.screenshot(
        path=OUT / f"round23-history-{MODE}-check-{width}.png", animations="disabled"
    )
    if MODE == "native":
        page.keyboard.press("Escape")
    back.click()
    expect(page.locator("[data-closure]")).to_contain_text(eid)
    page.reload()
    expect(page.locator("[data-closure]")).to_contain_text(eid)
    with connect(path) as db:
        assert (
            db.execute("SELECT count(*) FROM evaluations WHERE tenant='jc'").fetchone()[
                0
            ]
            == 201
        )
        state = dict(db.execute("SELECT id,version FROM cases WHERE tenant='jc'"))
        assert state[cid] == 4 and state[other] == 1
        audit = db.execute(
            "SELECT count(*) FROM events WHERE action='evaluation.run' AND tenant='jc'"
        ).fetchone()[0]
        assert audit == 1
    target.with_suffix(".json").write_text(
        json.dumps(
            dict(
                case=cid,
                version=state[cid],
                other=other,
                unrelated_version=state[other],
                report=eid,
                sample=data["runs"][0]["sample_id"],
                revision=data["runs"][0]["revision"],
                gold=data["runs"][0]["gold_version"],
                created_at=data["runs"][0]["created_at"],
                mode="full",
                matched=data["total"],
                total=201,
                synthetic_io=200,
                run_events=audit,
                recompute=checked.value.json()["same"],
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_expired_report_anchor_returns_to_scoped_latest_without_fallback(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "insights", "评测与分析")
    page.get_by_role("row").filter(has_text="MC-01").get_by_role(
        "link", name="打开评测"
    ).click()
    with page.expect_response("**/api/samples/MC-01/evaluate") as saved:
        button(page, "运行评测").click()
    eid = saved.value.json()["id"]
    assert saved.value.json()["report"]["mode"] == "full"
    link = fdg_url + "/#insights/?before=" + eid
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    with page.expect_response("**/api/insights?before=" + eid) as denied:
        page.goto(link)
    assert denied.value.status == 404
    expect(page.locator(".wb-view")).to_contain_text("翻页位置已不可用")
    expect(page.locator(".wb-view")).not_to_contain_text(eid)
    page.get_by_role("link", name="查看最新报告").click()
    expect(page.locator("[data-report-range]")).to_contain_text("匹配 0 条")
    with connect(path, write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    page.reload()
    expect(page.locator("[data-report-range]")).to_contain_text("匹配 1 条")
    details(page)
    expect(page.locator("body")).to_contain_text(eid)
    fits(page)


def report_fixture(logged_page, fdg_url, tmp_path, width, monkeypatch):
    from fdg import workbench

    uid = workbench.uid
    stable = {"BC_": "BC_report_41_date", "eval_": "eval_41_date_recheck"}
    monkeypatch.setattr(workbench, "uid", lambda tag: stable.get(tag) or uid(tag))
    path = tmp_path / "browser.sqlite3"
    page = logged_page(width=width)
    with connect(path, write=True) as db:
        assert (
            db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),
                  meta=replace(meta,'周六','周日') WHERE tenant='jc' AND id='MC-01'""").rowcount
            == 1
        )
    cid = new_issue(page, fdg_url, "改期后重新核对预约")
    move(page, cid, "转为诊断中", "核实预约日期")
    move(page, cid, "转为待验证", "再次核对目标轮")
    page.get_by_role("link", name="运行复验").click()
    reply = run(page)
    assert reply.request.post_data_json["issue"] == {"id": cid, "version": 3}
    saved = reply.json()
    assert saved["report"]["mode"] == "full"
    assert saved["report"]["rules"]["日期"]["revision"] == 0
    with connect(path, write=True) as db:
        db.execute("""INSERT INTO series VALUES('jc','rubric:日期','rubric','owner',1,
               '{"field":"日期","method":"normalize","rationale":"统一预约日期的全半角写法"}',
               '2026-12-19T16:00:00+00:00')""")
    return page, cid, saved


@pytest.mark.parametrize("width", [390, 1440])
def test_report_scope_keeps_pending_number_and_rechecks_exact_case(
    logged_page, fdg_url, tmp_path, monkeypatch, width
):
    from urllib.parse import parse_qs, urlsplit

    page, cid, saved = report_fixture(
        logged_page, fdg_url, tmp_path, width, monkeypatch
    )
    eid = saved["id"]
    go(page, fdg_url, "insights/?report_id=" + eid, "评测与分析")
    search = page.get_by_role("textbox", name="报告编号", exact=True)
    scope = page.get_by_label("选择评测范围")
    back = page.get_by_role("link", name="返回原问题单")
    count = page.locator("[data-report-range]")
    expect(back).to_have_attribute("href", "#cases/" + cid)
    search.fill(eid + "_missing")
    with page.expect_response("**/api/insights?*") as filtered:
        scope.select_option("full")
    assert parse_qs(urlsplit(filtered.value.url).query) == {
        "report_id": [eid + "_missing"],
        "mode": ["full"],
    }
    expect(count).to_contain_text("匹配 0 条")
    expect(back).to_have_count(0)
    expect(search).to_have_value(eid + "_missing")
    search.fill(eid)
    scope.select_option("io")
    expect(count).to_contain_text("匹配 0 条")
    expect(scope).to_have_value("io")
    expect(search).to_have_value(eid)
    expect(back).to_have_count(0)
    scope.select_option("full")
    expect(back).to_have_attribute("href", "#cases/" + cid)
    search.fill("another")
    expect(back).not_to_be_visible()
    expect(count).not_to_be_visible()
    search.fill(eid)
    expect(back).to_be_visible()
    with page.expect_response("**/api/insights?*") as same:
        search.press("Enter")
    assert same.value.json()["case_id"] == cid
    page.reload()
    expect(search).to_have_value(eid)
    expect(back).to_have_attribute("href", "#cases/" + cid)
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_report_rule_roundtrip_preserves_original_basis(
    logged_page, fdg_url, tmp_path, width, monkeypatch
):
    import os
    from pathlib import Path

    page, cid, saved = report_fixture(
        logged_page, fdg_url, tmp_path, width, monkeypatch
    )
    eid = saved["id"]
    target = Path(os.environ.get("FDG_INSIGHT_SHOTS", OUT))
    target.mkdir(parents=True, exist_ok=True)
    prefix = target / f"{MODE}-{width}"

    def snap(tag):
        fits(page)
        page.screenshot(
            path=f"{prefix}-{tag}.png", animations="disabled", full_page=True
        )

    query = "insights/?mode=full&report_id=" + eid
    go(page, fdg_url, query, "评测与分析")
    expect(page.locator("[data-report-range]")).to_contain_text("匹配 1 条")
    search = page.get_by_role("textbox", name="报告编号", exact=True)
    scope = page.get_by_label("选择评测范围")
    submit = button(page, "查找报告")
    back = page.get_by_role("link", name="返回原问题单")
    expect(back).to_have_attribute("href", "#cases/" + cid)
    expect(
        page.get_by_text("本次记录已核实，当前进度以最新版本为准。", exact=True)
    ).not_to_be_visible(timeout=6500)
    snap("report")
    search.focus()
    page.keyboard.press("Tab")
    expect(submit).to_be_focused()
    snap("focus")
    size = [item.bounding_box()["height"] for item in [search, scope, submit, back]]
    rules = page.get_by_role("link", name="查看金标规则", exact=True)
    # Also capture the old standalone entry if this renderer lacks the handoff.
    reachable = rules.count()
    if reachable:
        rules.click()
    else:
        go(page, fdg_url, "rubrics", "金标规则")
    expect(page.locator(".wb-view")).to_contain_text("统一预约日期的全半角写法")
    expect(page.locator(".wb-view")).to_contain_text("v1")
    expect(button(page, "发布新版本")).to_have_count(0)
    snap("rules")
    assert reachable == 1
    assert min(size) >= 44, size
    expect(page.locator(".wb-view")).to_contain_text("已有明确不符")
    page.reload()
    resume = page.get_by_role("link", name="返回评测报告", exact=True)
    expect(resume).to_have_attribute("href", "#" + query)
    assert resume.bounding_box()["height"] >= 44
    with page.expect_response("**/api/insights?*") as fresh:
        resume.click()
    result = fresh.value.json()
    assert result["total"] == 1 and result["case_id"] == cid
    (row,) = result["runs"]
    assert (
        row["id"] == eid
        and row["sample_id"] == "MC-01"
        and row["report"] == saved["report"]
    )
    expect(search).to_have_value(eid)
    expect(scope).to_have_value("full")
    details(page)
    with page.expect_response("**/evaluations/" + eid + "/recompute") as changed:
        button(page, "按原条件复算").click()
    assert changed.value.status == 409
    expect(page.locator("[data-recompute]")).to_contain_text("无法按原条件复算")
    expect(page.locator("[data-recompute]")).not_to_contain_text("与原报告一致")
    # Restore the original synthetic snapshot to test the separate success path.
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute("SELECT count(*) FROM evaluations WHERE tenant='jc'").fetchone()[
                0
            ]
            == 1
        )
        assert (
            db.execute(
                "DELETE FROM series WHERE tenant='jc' AND id='rubric:日期' AND kind='rubric' AND revision=1"
            ).rowcount
            == 1
        )
    with page.expect_response("**/evaluations/" + eid + "/recompute") as check:
        button(page, "按原条件复算").click()
    assert check.value.json() == {
        "same": True,
        "source_id": eid,
        "report": saved["report"],
        "draft": True,
    }
    expect(page.locator("[data-recompute]")).to_contain_text("与原报告一致")
    if MODE == "native":
        page.keyboard.press("Escape")
    back.click()
    expect(page.locator("[data-verification]")).to_contain_text(eid)
    page.reload()
    expect(page.locator("[data-verification]")).to_contain_text(eid)
    path = tmp_path / "browser.sqlite3"
    with connect(path) as db:
        assert (
            db.execute("SELECT count(*) FROM evaluations WHERE tenant='jc'").fetchone()[
                0
            ]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='evaluation.run'"
            ).fetchone()[0]
            == 1
        )
        record = db.execute(
            "SELECT version,state FROM cases WHERE tenant='jc' AND id=?", (cid,)
        ).fetchone()
        assert tuple(record) == (3, "verification")
    item = next(
        t
        for t in page.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()["portfolio"]
        if t["id"] == "jc"
    )
    assert item["evaluations"] == item["open"] == 1
    prefix.with_suffix(".json").write_text(
        json.dumps(
            {
                "mode": MODE,
                "width": width,
                "controls": size,
                "tenant": "jc",
                "role": "fde",
                "sample": row["sample_id"],
                "case": cid,
                "version": 3,
                "state": record["state"],
                "report": eid,
                "created_at": row["created_at"],
                "gold": row["gold_version"],
                "revision": row["revision"],
                "basis": row["report"]["rules"]["日期"],
                "rule_on_return": 1,
                "changed_status": changed.value.status,
                "restored_rule": 0,
                "recomputed": check.value.json()["same"],
                "open": item["open"],
                "evaluations": item["evaluations"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def test_report_rejects_mismatched_read_before_showing_case(
    logged_page, fdg_url, tmp_path, monkeypatch
):
    page, cid, saved = report_fixture(logged_page, fdg_url, tmp_path, 390, monkeypatch)
    eid = saved["id"]
    query = "insights/?mode=full&report_id=" + eid
    back = page.get_by_role("link", name="返回原问题单")
    bad = []

    def replace(route):
        response = route.fetch()
        data = response.json()
        assert data["case_id"] == cid and data["runs"][0]["id"] == eid
        data["runs"][0]["id"] = "eval_unrelated"
        data["case_id"] = "BC_other"
        bad.append(response.status)
        route.fulfill(response=response, json=data)

    page.route("**/api/insights?*", replace, times=1)
    page.goto(fdg_url + "/#" + query)
    expect(page.locator(".wb-view")).to_contain_text("报告与查询条件不符", timeout=3000)
    assert bad == [200]
    expect(back).to_have_count(0)
    expect(page.locator("[data-report-range]")).to_have_count(0)
    with page.expect_response("**/api/insights?*") as read:
        button(page, "重试").click()
    assert read.value.ok and read.value.request.method == "GET"
    expect(back).to_have_attribute("href", "#cases/" + cid)
