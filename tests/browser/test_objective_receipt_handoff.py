"""Export must read an authorized, still-current handoff, even from an older tab."""

import json
import os
from pathlib import Path
import pytest
from playwright.sync_api import expect
from fdg.core import connect
from tests.browser.test_issue_optimization import new_issue
from tests.browser.test_opt_browser import fits, click
from tests.next.test_optimization_evidence import create
from tests.test_evaluation_preview_closure import fixture_rule

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def open_date(page, url):
    cid = new_issue(page, url, "回流后日期再核对")
    page.get_by_role("link", name="创建调优任务").click()
    page.get_by_label("调优目标", exact=True).select_option("dialogue.date")
    run = create(page, False)
    expect(page.locator("[data-opt=export]")).to_be_visible()
    assert run["config"]["issue"] == dict(id=cid, version=1)
    return run


@pytest.mark.parametrize("width", [390, 1440])
def test_date_export_rechecks_rule_then_refreezes_from_same_issue(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    old = open_date(page, fdg_url)
    downloads = []
    page.on("download", lambda d: downloads.append(d))
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        fixture_rule(db)
        fixture_rule(db, 2)
    click(page, "export")
    expect(page.locator("[aria-busy=true] .opt-root")).to_have_count(0)
    assert len(downloads) == 0, "规则已切换，旧页仍下载未标注的历史清单"
    block = page.locator("[data-objective]")
    expect(block).to_contain_text("仅供历史核对", timeout=1200)
    expect(block).to_contain_text("日期规则 v0 → v2")
    expect(page.locator("[data-opt=export]")).to_have_count(0)
    page.reload()
    expect(block).to_contain_text("日期规则 v0 → v2")
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    dest = OUT / f"round31-feedback-{MODE}-{width}"
    page.screenshot(
        path=dest.with_suffix(".png"), full_page=True, animations="disabled"
    )
    page.get_by_role("button", name="复用配置", exact=True).click()
    expect(page.locator("[data-issue]")).to_contain_text(old["config"]["issue"]["id"])
    new = create(page, False)
    assert new["id"] != old["id"] and new["config"]["issue"] == old["config"]["issue"]
    assert new["objective_review"]["current"]
    with page.expect_download() as d:
        click(page, "export")
    item = json.loads(d.value.path().read_text())
    assert item["checks"] == new["objective_checks"] and item["task"] == new["id"]
    assert (
        item["objective_digest"] == new["objective_digest"] != old["objective_digest"]
    )
    assert item["objective_review"]["rules"]["日期"] == 2
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM opt_gates").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 0
    fits(page)
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                mode=MODE,
                width=width,
                issue=item["issue"],
                old=old["id"],
                new=new["id"],
                rules=[0, 2],
                historical_downloads=0,
                current_downloads=len(downloads),
                gates=0,
                evaluations=0,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_evidence_download_lost_lookup_then_holdout_cannot_use_cached_data(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    old = open_date(page, fdg_url)
    downloads = []
    page.on("download", lambda d: downloads.append(d))
    url = "**/api/optimization/" + old["id"]
    page.route(
        url,
        lambda route: route.fulfill(status=503, json={"detail": "合成中断"}),
        times=1,
    )
    click(page, "export")
    expect(page.locator("[data-opt-error]")).to_contain_text("无法核实", timeout=1900)
    assert len(downloads) == 0
    click(page, "read-receipt")
    expect(page.locator("[data-opt=export]")).to_be_visible()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    with page.expect_response(url) as response:
        click(page, "export")
    assert response.value.json()["restricted"]
    expect(page.locator("[data-opt=export]")).to_have_count(0)
    expect(page.locator("[data-objective]")).to_have_count(0)
    expect(page.locator("body")).to_contain_text("样本留出范围")
    assert not downloads
    fits(page)
