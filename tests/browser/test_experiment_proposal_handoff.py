"""Follow the same experiment through finish, lost evidence and recovery."""

import json
import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from fdg.opt_store import fetch
from tests.browser.test_opt_browser import fits, open_run, request
from tests.next.test_optimization_evidence import EVIDENCE
from tests.support import client_for
from tests.test_experiment_proposal_closure import (
    rename_observation,
    replace_closed_record,
)
from tests.test_experiment_return_closure import past_observations

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


@pytest.mark.parametrize("width", [390, 1440])
def test_recheck_proposal_after_finish_and_on_refresh(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    rid = run["id"]
    page = logged_page(width=width)
    open_run(page, fdg_url, rid)
    path = "**/api/optimization/" + rid
    page.locator("[data-feed] [name=count]").fill("4")
    with page.expect_response(path + "/feed") as feed:
        page.locator("[data-feed] button").click()
    batch = feed.value.json()["last_batch"]
    expect(page.locator("[data-batch]")).to_contain_text("新增 4 条")
    with page.expect_response(path + "/finish") as finish:
        page.locator("[data-opt=finish]").click()
    closed = finish.value.json()
    assert closed["outcome"] == "improved" and closed["restore"]["verified"]
    root = page.locator(".opt-root")
    expect(root).to_contain_text("已生成独立复核提案")
    rename_observation(app, rid, "control-2", "substitute")
    page.reload()
    expect(root).to_contain_text("观测依据已变化", timeout=2800)
    expect(root).not_to_contain_text("已生成独立复核提案")
    expect(root).not_to_contain_text("本地误报率下降")
    expect(root).not_to_contain_text("立即止流")
    expect(page.locator("[data-open] option:checked")).not_to_contain_text("待复核提案")
    expect(page.locator("[data-feed],[data-batch],[data-opt=finish]")).to_have_count(0)
    stale = request(page, fdg_url, "/" + rid).json()
    assert (
        stale["state"] == "restored"
        and stale["observation_mismatch"]
        and "proposal" not in stale
    )
    assert request(page, fdg_url, "/" + rid + "/observations").status == 409
    fits(page)
    dest = EVIDENCE / f"round34-proposal-{MODE}-{width}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    page.get_by_text("回到优化记录", exact=True).click()
    expect(root).to_contain_text("观测依据已变化")
    rename_observation(app, rid, "substitute", "control-2")
    open_run(page, fdg_url, rid)
    page.reload()
    expect(root).to_contain_text("已生成独立复核提案")
    expect(root).to_contain_text("本次观测 · v5 · 新增 4 条")
    recovered = request(page, fdg_url, "/" + rid).json()
    assert recovered == closed and stale["version"] == closed["version"]
    with app.state.connect() as db:
        events = dict(
            db.execute(
                "SELECT action,count(*) FROM opt_history WHERE tenant='jc' AND run_id=? AND action IN ('feed','finish') GROUP BY action",
                (rid,),
            )
        )
        rows = db.execute(
            "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?", (rid,)
        ).fetchone()[0]
    assert events == {"feed": 2, "finish": 1} and rows == 64
    fits(page)
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                role="fde",
                renderer=MODE,
                width=width,
                run=rid,
                version=closed["version"],
                batch=batch,
                rows=rows,
                events=events,
                original=closed["state"],
                changed=stale["state"],
                recovered=recovered["state"],
                published=recovered["proposal"]["published"],
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_correcting_candidate_with_identical_observations_withdraws_proposal(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    rid = run["id"]
    page = logged_page(width=width)
    open_run(page, fdg_url, rid)
    root = page.locator(".opt-root")
    with page.expect_response("**/api/optimization/" + rid + "/finish") as finish:
        page.locator("[data-opt=finish]").click()
    closed = finish.value.json()
    assert closed["outcome"] == "improved" and closed["restore"]["verified"]
    expect(root).to_contain_text("已生成独立复核提案")
    with app.state.connect() as db:
        original = fetch(db, "jc", rid)
    assert original["observation_snapshot"] and not closed["proposal"]["published"]
    changed = {
        **original,
        "proposal": {**original["proposal"], "candidate_digest": "different"},
    }
    replace_closed_record(app, changed)
    page.reload()
    expect(root).to_contain_text("观测依据已变化", timeout=3000)
    expect(root).not_to_contain_text("已生成独立复核提案")
    expect(root).not_to_contain_text("本地误报率下降")
    expect(page.locator("[data-open] option:checked")).not_to_contain_text("待复核提案")
    assert request(page, fdg_url, "/" + rid + "/observations").status == 409
    fits(page)
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=EVIDENCE / f"round39-candidate-{MODE}-{width}.png", animations="disabled"
    )
    page.get_by_text("回到优化记录", exact=True).click()
    expect(root).to_contain_text("观测依据已变化")
    replace_closed_record(app, original)
    open_run(page, fdg_url, rid)
    page.reload()
    expect(root).to_contain_text("已生成独立复核提案")
    recovered = request(page, fdg_url, "/" + rid).json()
    assert recovered == closed
    assert request(page, fdg_url, "/" + rid + "/observations").status == 200
    fits(page)
