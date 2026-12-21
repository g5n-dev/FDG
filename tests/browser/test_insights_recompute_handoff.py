"""Recompute a specific historic projection without persisting a new run."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.environ.get("FDG_TEST_FRONTEND", "native")


def capture(page, step, width):
    fits(page)
    page.locator("[data-recompute]").evaluate(
        "el => el.scrollIntoView({block: 'center'})"
    )
    OUT.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=OUT / f"round18-insight-{MODE}-{step}-{width}.png", animations="disabled"
    )


def details(page):
    if MODE == "next":
        page.locator("button[aria-expanded]").filter(has_text="MC-01").first.click()
    else:
        button(page, "明细").first.click()


@pytest.mark.parametrize("width", [390, 1440])
def test_insights_reopens_the_selected_gold_and_recomputes_without_counting(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    dbpath = tmp_path / "browser.sqlite3"
    with connect(dbpath, write=True) as db:
        assert (
            db.execute("""INSERT INTO gold SELECT 'R18-gold-2',tenant,sample_id,2,
            json_set(expectation,'$.日期','周一'),evidence,source,created_at
            FROM gold WHERE tenant='jc' AND sample_id='MC-01' AND revision=1""").rowcount
            == 1
        )
    go(page, fdg_url, "insights", "评测与分析")
    old = page.get_by_role("row").filter(has_text="MC-01").filter(has_text="v1")
    old.get_by_role("link", name="打开评测").click()
    expect(page.locator("select[name=gold]")).to_have_value("1", timeout=1900)
    page.locator("select[name=mode]").select_option("io")
    page.locator("input[value=日期]").uncheck()
    with page.expect_response("**/api/samples/MC-01/evaluate") as result:
        button(page, "运行评测").click()
    request = result.value.request.post_data_json
    saved = result.value.json()
    assert (
        request["gold_version"] == 1
        and request["mode"] == "io"
        and request["fields"] == ["时刻"]
    )
    assert saved["report"]["partial"] and saved["report"]["known"] == 2
    go(page, fdg_url, "insights", "评测与分析")
    details(page)
    action = button(page, "按原条件复算")
    expect(action).to_be_enabled(timeout=1800)
    output = page.locator("[data-recompute]")
    path = fdg_url + "/api/samples/MC-01/evaluations/" + saved["id"] + "/recompute"
    page.route(
        path,
        lambda route: route.fulfill(status=503, json={"detail": "合成中断"}),
        times=1,
    )
    with page.expect_response(path) as interrupted:
        action.click()
    assert interrupted.value.status == 503
    expect(output.get_by_role("alert")).to_be_visible()
    with page.expect_response(path) as retried:
        action.click()
    check = retried.value.json()
    assert check == {
        "source_id": saved["id"],
        "draft": True,
        "report": saved["report"],
        "same": True,
    }
    expect(output).to_contain_text("与原报告一致")
    expect(output).to_contain_text("未保存")
    capture(page, "same", width)
    with connect(dbpath, write=True) as db:
        db.execute(
            """INSERT INTO series VALUES('jc','rubric:时刻','rubric','owner',1,'{"field":"时刻","method":"exact"}','2026-01-01')"""
        )
    with page.expect_response(path) as changed:
        action.click()
    assert changed.value.status == 409
    expect(output).not_to_contain_text("与原报告一致")
    expect(output).to_contain_text("判定规则")
    capture(page, "changed", width)
    page.reload()
    expect(page.get_by_text("1 次运行", exact=False).first).to_be_visible()
    with connect(dbpath) as db:
        rows = [
            tuple(r)
            for r in db.execute(
                "SELECT tenant,id,sample_id,revision,gold_version FROM evaluations"
            )
        ]
        assert rows == [("jc", saved["id"], "MC-01", 1, 1)]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='evaluation.run'"
            ).fetchone()[0]
            == 1
        )
    summary = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(t["evaluations"] for t in summary["portfolio"] if t["id"] == "jc") == 1
    (OUT / f"round18-insight-{MODE}-flow-{width}.json").write_text(
        json.dumps(
            {
                "report": rows[0],
                "fields": request["fields"],
                "mode": request["mode"],
                "known": check["report"]["known"],
                "total": check["report"]["total"],
                "responses": [503, 200, 409],
                "saved": 1,
                "audits": 1,
                "dashboard": 1,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_zero_known_does_not_suggest_a_clean_run_after_comparator_failure(
    logged_page, fdg_url, width, monkeypatch
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#samples/MC-01/eval")

    def broken(*args):
        raise RuntimeError("synthetic")

    with monkeypatch.context() as scope:
        scope.setattr("fdg.trajectory.matches", broken)
        with page.expect_response("**/api/samples/MC-01/evaluate") as result:
            button(page, "运行评测").click()
        saved = result.value.json()
        assert saved["report"]["errors"] == 3 and saved["report"]["pass_rate"] is None
    report = page.locator("#result")
    expect(report).to_contain_text("不可计算")
    expect(report).not_to_contain_text("未发现偏差", timeout=1400)
    go(page, fdg_url, "insights", "评测与分析")
    details(page)
    action = button(page, "按原条件复算")
    expect(action).to_be_visible(timeout=1800)
    with page.expect_response("**/recompute") as response:
        action.click()
    check = response.value.json()
    assert check["source_id"] == saved["id"] and not check["same"]
    assert check["report"]["errors"] == 0 and check["report"]["known"] == 3
    output = page.locator("[data-recompute]")
    expect(output).to_contain_text("与原报告不同")
    expect(output).to_contain_text("未保存")
    capture(page, "recovered", width)


@pytest.mark.parametrize("width", [390, 1440])
def test_missing_gold_deep_link_never_falls_back_to_current_version(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#samples/MC-01/eval/771")
    expect(page.locator(".wb-view")).to_contain_text(
        "指定的金标版本不可用", timeout=1900
    )
    expect(button(page, "运行评测")).to_have_count(0)
    page.get_by_role("link", name="返回评测与分析").click()
    expect(page.get_by_role("heading", name="评测与分析", exact=True)).to_be_visible()
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_access_loss_during_recomputation_clears_original_and_refreshes_visible_counts(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#samples/MC-01/eval")
    with page.expect_response("**/api/samples/MC-01/evaluate") as initial:
        button(page, "运行评测").click()
    run = initial.value.json()
    assert run["report"]["mode"] == "full"
    go(page, fdg_url, "insights", "评测与分析")
    details(page)
    expect(page.get_by_text(run["id"], exact=False).first).to_be_visible()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert db.execute("UPDATE tenants SET mode='io' WHERE id='jc'").rowcount == 1
    with page.expect_response("**/recompute") as denied:
        button(page, "按原条件复算").click()
    assert denied.value.status == 403
    expect(page.get_by_text(run["id"], exact=False)).to_have_count(0, timeout=1900)
    expect(page.get_by_text("1 次运行", exact=False)).to_have_count(0)
    expect(button(page, "按原条件复算")).to_have_count(0)
    assert (
        page.request.get(fdg_url + "/api/insights", headers={"X-Tenant": "jc"}).json()[
            "runs"
        ]
        == []
    )
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    page.reload()
    details(page)
    with page.expect_response("**/recompute") as restored:
        button(page, "按原条件复算").click()
    assert restored.value.json()["same"]
    assert restored.value.json()["source_id"] == run["id"]
    expect(page.locator("[data-recompute]")).to_contain_text("与原报告一致")
    fits(page)
