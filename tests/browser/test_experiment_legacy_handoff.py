"""Read a historical report with the original row restored, without replaying a request."""

import json
import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_opt_browser import fits, open_run, request
from tests.next.test_optimization_evidence import EVIDENCE
from tests.test_experiment_legacy_closure import OPERATION, change_row, old_experiment


@pytest.mark.parametrize("width", [390, 1440])
def test_legacy_policy_drift_suspends_proposal_until_original_is_restored(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    record = old_experiment(app)
    rid = record["id"]
    page = logged_page(width=width)
    mode = os.environ.get("FDG_TEST_FRONTEND", "native")
    assert bool(page.locator('script[src*="/_next/"]').count()) == (mode == "next")
    writes = []
    page.on(
        "request",
        lambda req: (
            writes.append(req.method)
            if "/api/optimization" in req.url and req.method != "GET"
            else None
        ),
    )
    open_run(page, fdg_url, rid)
    root = page.locator(".opt-root")
    expect(root).to_contain_text("已生成独立复核提案")
    detail = "/" + rid
    reader = detail + "?feed_operation=" + OPERATION
    original = request(page, fdg_url, reader).json()
    assert original["feed_receipt"] == record["last_batch"]
    old = change_row(app, record, "policy_digest", record["winner"]["digest"])
    page.reload()
    expect(root).to_contain_text("观测依据已变化", timeout=3000)
    expect(root).not_to_contain_text("已生成独立复核提案")
    expect(root).not_to_contain_text("本地误报率下降")
    expect(page.locator("[data-open] option:checked")).not_to_contain_text("待复核提案")
    expect(page.locator("[data-feed],[data-batch],[data-opt=finish]")).to_have_count(0)
    changed = request(page, fdg_url, detail).json()
    assert (
        changed["restore"] == original["restore"]
        and changed["history"] == original["history"]
    )
    assert request(page, fdg_url, reader).status == 409
    assert request(page, fdg_url, detail + "/observations").status == 409
    fits(page)
    dest = EVIDENCE / f"round36-legacy-{mode}-{width}"
    dest.parent.mkdir(exist_ok=True, parents=True)
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    page.get_by_text("回到优化记录", exact=True).click()
    expect(root).to_contain_text("观测依据已变化")
    change_row(app, record, "policy_digest", old)
    open_run(page, fdg_url, rid)
    page.reload()
    expect(root).to_contain_text("已生成独立复核提案")
    assert request(page, fdg_url, reader).json() == original and not writes
    fits(page)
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
    assert events == {"feed": 1, "finish": 1} and rows == 61
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                renderer=mode,
                width=width,
                tenant="jc",
                role="fde",
                original=original["state"],
                changed=changed["state"],
                recovered=original["state"],
                run=rid,
                version=record["version"],
                rows=rows,
                events=events,
                writes=writes,
                published=original["proposal"]["published"],
                receipt=record["last_batch"],
            ),
            indent=2,
        )
    )
