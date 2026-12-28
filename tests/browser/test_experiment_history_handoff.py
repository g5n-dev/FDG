"""Replay synthesized, already-active history; never approve or start a rollout."""

import json
import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_opt_browser import click, fits, open_run, request
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.support import client_for
from tests.test_experiment_history_closure import control_request
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import act

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def record(page, kind, width, evidence):
    prefix = f"round20-history-{MODE}-{kind}-{width}"
    fits(page)
    screenshot(page, prefix)
    (EVIDENCE / (prefix + ".json")).write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2)
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_new_batch_between_observation_pages_reloads_the_same_run(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c)
        one, two = control_request(run, 1), control_request(run, 2)
        first = act(c, run, "feed", items=[one, one])
        page = logged_page(width=width)
        open_run(page, fdg_url, run["id"])
        click(page, "obs:control:0")
        rows = page.locator("[data-observations] tbody tr td:first-child")
        expect(rows).to_have_count(30)
        assert rows.first.inner_text() == "import-1"
        latest = act(c, first, "feed", items=[one, two])
        with page.expect_response("**/observations?*") as outdated:
            click(page, "obs:control:30")
        assert outdated.value.status == 409
        expect(page.locator("[data-opt-error]")).to_contain_text("已读取最新回执")
        expect(rows).to_have_count(0)
        expect(page.locator("[data-batch]")).to_contain_text("新增 1 条")
        expect(page.locator("[data-batch]")).to_contain_text("重复 1 条")
        page.reload()
        expect(page.locator("[data-batch]")).to_contain_text("逐笔导入")
        click(page, "obs:control:0")
        expect(rows).to_have_count(30)
        ids = rows.all_inner_texts()
        click(page, "obs:control:30")
        expect(rows).to_have_count(2)
        ids += rows.all_inner_texts()
        assert len(set(ids)) == 32 and ids[:2] == ["import-2", "import-1"]
        assert set(ids[2:]) == {f"control-{i}" for i in range(30)}
        assert latest["metrics"]["control"]["total"] == len(ids)
        record(
            page,
            "pages",
            width,
            dict(
                tenant="jc",
                run=run["id"],
                versions=[first["version"], latest["version"]],
                stale=outdated.value.status,
                control_rows=ids,
                receipt=latest["last_batch"],
            ),
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_missing_batch_receipt_recovers_without_repeating_the_write(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=width)
    rid = run["id"]
    open_run(page, fdg_url, rid)
    path = "**/api/optimization/" + rid
    writes = []

    def lose(route):
        res = route.fetch()
        assert res.ok
        writes.append(res.json()["version"])
        route.abort("failed")

    page.route(path + "/feed", lose)
    page.route(
        path,
        lambda route: route.fulfill(status=503, json={"detail": "临时不可读"}),
        times=1,
    )
    page.locator("[data-feed] [name=count]").fill("4")
    page.locator("[data-feed] button").click()
    expect(page.locator("[data-opt-error]")).to_contain_text(
        "暂时无法核实最新回执", timeout=2500
    )
    expect(page.locator("[data-feed],[data-opt=finish]")).to_have_count(0)
    page.get_by_role("button", name="重新读取回执").click()
    expect(page.locator("[data-batch]")).to_contain_text("本地生成")
    expect(page.locator("[data-batch]")).to_contain_text("新增 4 条")
    page.reload()
    expect(page.locator("[data-batch]")).to_contain_text("新增 4 条")
    saved = request(page, fdg_url, "/" + rid).json()
    assert writes == [saved["version"]] == [run["version"] + 1]
    assert sum(row["total"] for row in saved["metrics"].values()) == 64
    assert len([x for x in saved["history"] if x["action"] == "feed"]) == 2
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
                (rid,),
            ).fetchone()[0]
            == 64
        )
    record(
        page,
        "lost",
        width,
        dict(
            tenant="jc",
            run=rid,
            writes=writes,
            receipt=saved["last_batch"],
            metrics=saved["metrics"],
        ),
    )
