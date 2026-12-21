"""Dispatch acknowledgement must stay bound to the original visible campaign."""

import os

import pytest
from playwright.sync_api import expect

from fdg.core import connect


@pytest.mark.parametrize("width", [390, 1440])
def test_campaign_disappears_before_reread_without_claiming_another_invitation(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    url = fdg_url + "/api/reviews/campaigns"
    page.goto(fdg_url + "/#reviews/MC-02")
    page.locator("[data-preview]").click()
    page.locator("[data-send]").click()
    expect(page.locator(".rev-campaign")).to_have_count(1)
    expect(page.get_by_text("站内邀请已生成。", exact=True)).to_be_visible()
    page.goto(fdg_url + "/#reviews/MC-01")
    page.locator("[data-preview]").click()
    received = []

    def after_commit(route):
        if route.request.method != "POST":
            route.continue_()
            return
        actual = route.fetch()
        assert actual.ok
        received.append(actual.json()["id"])
        with connect(tmp_path / "browser.sqlite3", write=True) as db:
            assert (
                db.execute("""UPDATE samples SET meta=json_set(meta,'$.holdout',1)
                WHERE tenant='jc' AND id='MC-01'""").rowcount
                == 1
            )
        route.fulfill(response=actual)

    page.route(url, after_commit)
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url == url
    ) as reread:
        page.locator("[data-send]").click()
    (unrelated,) = reread.value.json()["items"]
    assert len(received) == 1 and received[0] != unrelated["id"]
    expect(page.get_by_role("alert").filter(has_text="核对")).to_be_visible(
        timeout=2500
    )
    assert not page.get_by_text("站内邀请已生成。", exact=True).is_visible()
    expect(page.locator(".rev-campaign[aria-pressed=true]")).to_have_count(0)
    expect(page.locator("[data-link]")).to_have_count(0)
    expect(page.locator("[data-send]")).to_have_count(0)
    expect(page.locator("input[name=sample]:checked")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    frontend = os.environ.get("FDG_TEST_FRONTEND", "native")
    page.screenshot(
        path=f"artifacts/intent-depth/round9-review-{frontend}-hidden-{width}.png",
        full_page=True,
        animations="disabled",
    )
    page.reload()
    expect(page.locator("input[name=sample]:checked")).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM rev_campaigns").fetchone()[0] == 2


def test_acknowledged_dispatch_rechecks_status_without_another_write(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    url = fdg_url + "/api/reviews/campaigns"
    page.goto(fdg_url + "/#reviews/MC-01")
    page.locator("[data-preview]").click()
    intercepted = []

    def interrupt(route):
        intercepted.append(route.request.method)
        if len(intercepted) == 2 and route.request.method == "GET":
            route.fulfill(status=503, json={"detail": "合成回查中断"})
        else:
            route.continue_()

    page.route(url, interrupt)
    page.locator("[data-send]").click()
    expect(page.locator(".rev-preview .rev-error")).to_contain_text("合成回查中断")
    expect(page.locator("[data-send]")).to_have_text("核对邀请结果", timeout=1200)
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url == url
    ) as read:
        page.locator("[data-send]").click()
    assert intercepted == ["POST", "GET", "GET"]
    (campaign,) = read.value.json()["items"]
    assert [i["sample"] for i in campaign["items"]] == ["MC-01"]
    expect(page.locator(".rev-campaign[aria-pressed=true]")).to_have_count(1)
    expect(page.locator("[data-link]")).to_have_count(2)


def test_review_readback_does_not_accept_a_sibling_campaign_id(logged_page, fdg_url):
    page = logged_page()
    url = fdg_url + "/api/reviews/campaigns"
    page.goto(fdg_url + "/#reviews/MC-02")
    page.locator("[data-preview]").click()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url == url
    ) as old:
        page.locator("[data-send]").click()
    expect(page.locator(".rev-campaign")).to_have_count(1)
    unrelated = old.value.json()["id"]
    page.goto(fdg_url + "/#reviews/MC-01")
    page.locator("[data-preview]").click()

    def wrong_receipt(route):
        if route.request.method == "POST":
            result = route.fetch()
            assert result.ok and result.json()["id"] != unrelated
            route.fulfill(status=200, json={"id": unrelated})
        else:
            route.continue_()

    page.route(url, wrong_receipt)
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url == url
    ) as replay:
        page.locator("[data-send]").click()
    assert len(replay.value.json()["items"]) == 2
    expect(page.get_by_role("alert").filter(has_text="核对")).to_be_visible(
        timeout=2000
    )
    expect(page.locator("[data-link]")).to_have_count(0)
    expect(page.locator("[data-send]")).to_have_count(0)
