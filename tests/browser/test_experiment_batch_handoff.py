"""A later batch must not stand in for a missing or lost submission."""

import json
import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_opt_browser import fits, open_run, request
from tests.next.test_optimization_evidence import EVIDENCE
from tests.support import client_for
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import act

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("recorded", [True, False])
def test_lost_feed_identifies_own_batch_after_another_tab_writes(
    logged_page, fdg_url, tmp_path, width, recorded
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        initial = past_observations(app, c, source="generated")
        rid = initial["id"]
        page = logged_page(width=width)
        open_run(page, fdg_url, rid)
        path = "**/api/optimization/" + rid
        writes = []

        def interrupted(route):
            writes.append(route.request.post_data_json)
            previous = initial
            if recorded:
                res = route.fetch()
                assert res.ok
                previous = res.json()
            act(c, previous, "feed", count=7 if recorded else 4)
            route.abort("failed")

        page.route(path + "/feed", interrupted)
        page.locator("[data-feed] [name=count]").fill("4")
        page.locator("[data-feed] button").click()
        latest = page.locator("[data-batch]")
        expect(latest).to_contain_text("新增 7 条" if recorded else "新增 4 条")
        notice = page.locator("[data-feed-receipt]")
        expected = "本次观测 · v5 · 新增 4 条" if recorded else "未查到本次观测回执"
        expect(notice).to_contain_text(expected, timeout=1500)
        page.reload()
        expect(notice).to_contain_text(expected)
        expect(latest).to_contain_text("新增 7 条" if recorded else "新增 4 条")
        assert len(writes) == 1
        confirmed = request(
            page, fdg_url, "/" + rid + "?feed_operation=" + writes[0]["feed_operation"]
        ).json()
        own = confirmed["feed_receipt"]
        assert bool(own) == recorded
        if recorded:
            assert own["new"] == 4 and own["version"] + 1 == confirmed["version"]
        total = 71 if recorded else 64
        assert sum(row["total"] for row in confirmed["metrics"].values()) == total
        with app.state.connect() as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM opt_exposures WHERE tenant='jc' AND run_id=?",
                    (rid,),
                ).fetchone()[0]
                == total
            )
            audits = db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='optimization.feed' AND resource=?",
                (rid,),
            ).fetchone()[0]
            assert audits == 2 + int(recorded)
        fits(page)
        notice.scroll_into_view_if_needed()
        dest = (
            EVIDENCE / f"round26-opt-{MODE}-{'saved' if recorded else 'other'}-{width}"
        )
        dest.parent.mkdir(parents=True, exist_ok=True)
        page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
        dest.with_suffix(".json").write_text(
            json.dumps(
                dict(
                    tenant="jc",
                    actor="fde",
                    task=rid,
                    original_version=initial["version"],
                    current_version=confirmed["version"],
                    own=own,
                    latest=confirmed["last_batch"],
                    observations=total,
                    audits=audits,
                    page_posts=len(writes),
                    refreshed=True,
                ),
                ensure_ascii=False,
                indent=2,
            )
        )


def test_incomplete_batch_lookup_requires_read_only_recovery(
    logged_page, fdg_url, tmp_path
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=390)
    open_run(page, fdg_url, run["id"])
    path = "**/api/optimization/" + run["id"]
    writes, reads = [], []

    def lost(route):
        result = route.fetch()
        assert result.ok
        writes.append(result.json()["version"])
        route.abort("failed")

    def missing(route):
        result = route.fetch()
        assert result.ok
        data = result.json()
        reads.append(data.pop("feed_receipt"))
        route.fulfill(response=result, json=data)

    page.route(path + "/feed", lost)
    page.route(path + "?feed_operation=*", missing, times=1)
    page.locator("[data-feed] [name=count]").fill("4")
    page.locator("[data-feed] button").click()
    notice = page.locator("[data-feed-receipt]")
    expect(notice).to_contain_text("暂时无法核实本次观测")
    assert len(reads) == 1 and reads[0]["new"] == 4
    expect(page.locator("[data-feed], [data-opt=finish]")).to_have_count(0)
    expect(page.locator("[data-opt=stop]")).to_be_visible()
    notice.get_by_role("button").click()
    expect(notice).to_contain_text("本次观测 · v5 · 新增 4 条")
    expect(page.locator("[data-feed]")).to_be_visible()
    assert writes == [run["version"] + 1]
