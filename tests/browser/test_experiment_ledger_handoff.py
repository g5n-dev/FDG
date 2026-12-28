"""Verify the browser's experiment totals against persisted synthetic requests."""

import json
import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_opt_browser import fits, open_run, request
from tests.next.test_optimization_evidence import EVIDENCE
from tests.support import client_for
from tests.test_experiment_return_closure import past_observations

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("fault", ["ack", "lost"])
def test_observations_need_a_real_receipt_and_complete_evidence(
    logged_page, fdg_url, tmp_path, width, fault
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=width)
    rid = run["id"]
    open_run(page, fdg_url, rid)
    path = "**/api/optimization/" + rid
    initial = request(page, fdg_url, "/" + rid).json()
    writes = []
    reads = []

    def feed(route):
        body = route.request.post_data_json
        writes.append(body)
        if fault == "ack" and len(writes) == 1:
            batch = dict(
                operation=body["feed_operation"],
                source="generated",
                version=initial["version"] + 1,
                new=body["count"],
                duplicates=0,
                at=initial["updated_at"],
            )
            route.fulfill(
                status=200,
                json=dict(initial, version=batch["version"], last_batch=batch),
            )
        else:
            route.continue_()

    def receipt(route):
        res = route.fetch()
        assert res.ok
        reads.append(res.json()["feed_receipt"])
        route.fulfill(response=res)

    page.route(path + "/feed", feed)
    page.route(path + "?feed_operation=*", receipt)
    notice = page.locator("[data-feed-receipt]")
    page.locator("[data-feed] [name=count]").fill("4")
    page.locator("[data-feed] button").click()
    if fault == "ack":
        expect(notice).to_contain_text("未查到本次观测回执", timeout=2500)
        assert reads == [None] and len(writes) == 1
        assert request(page, fdg_url, "/" + rid).json()["version"] == run["version"]
        expect(page.locator("[data-batch]")).to_contain_text("新增 60 条")
        expect(page.locator("[data-feed] [name=count]")).to_have_value("4")
        page.locator("[data-feed] button").click()
    expect(page.locator("[data-batch]")).to_contain_text("新增 4 条")
    saved = request(page, fdg_url, "/" + rid).json()
    assert sum(x["total"] for x in saved["metrics"].values()) == 64
    assert saved["last_batch"]["operation"] == writes[-1]["feed_operation"]
    assert saved["version"] == run["version"] + 1
    if fault == "lost":
        with app.state.connect(write=True) as db:
            assert (
                db.execute(
                    "DELETE FROM opt_exposures WHERE tenant='jc' AND run_id=? AND request_id=?",
                    (rid, rid + "-0"),
                ).rowcount
                == 1
            )
        with page.expect_response(path + "/finish") as finish:
            page.locator("[data-opt=finish]").click()
        closed = finish.value.json()
        assert closed.get("outcome") == "interrupted", closed.get("outcome")
        assert closed["restore"]["verified"] and "proposal" not in closed
    page.reload()
    root = page.locator(".opt-root")
    if fault == "ack":
        expect(notice).to_contain_text("本次观测 · v5 · 新增 4 条")
        assert len(writes) == 2 and len(reads) >= 3
        assert writes[0]["count"] == writes[1]["count"] == 4
    else:
        expect(root).to_contain_text("63 条观测未计入改善结论")
        expect(root).to_contain_text("观测依据")
        expect(page.locator("[data-feed],[data-opt=finish]")).to_have_count(0)
        assert len(writes) == 1
    latest = request(page, fdg_url, "/" + rid).json()
    with app.state.connect() as db:
        count = db.execute(
            "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?", (rid,)
        ).fetchone()[0]
        audits = db.execute(
            "SELECT count(*) FROM events WHERE tenant='jc' AND resource=? AND action='optimization.feed'",
            (rid,),
        ).fetchone()[0]
    assert count == (63 if fault == "lost" else 64) and audits == 2
    assert latest["state"] == ("restored" if fault == "lost" else "running")
    assert "proposal" not in latest
    fits(page)
    root.get_by_text("实验观测", exact=True).scroll_into_view_if_needed()
    dest = EVIDENCE / f"round33-ledger-{MODE}-{fault}-{width}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                role="fde",
                renderer=MODE,
                width=width,
                fault=fault,
                run=rid,
                original=run["version"],
                version=latest["version"],
                submitted=len(writes),
                batch=saved["last_batch"],
                readbacks=len(reads),
                rows=count,
                audits=audits,
                before_loss=64,
                excluded=latest.get("excluded_observations", 0),
                state=latest["state"],
                proposal=False,
                refreshed=True,
            ),
            ensure_ascii=False,
            indent=2,
        )
    )
