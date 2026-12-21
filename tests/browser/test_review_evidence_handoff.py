"""Reconcile two synthetic rounds across desks, then change the evidence again."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_dashboard_review_handoff import DEST, MODE, card, dispatch
from tests.browser.test_review_browser import claim, fill, fits, launch, seal
from tests.test_review_evidence_closure import change


def snapshot(page, width, stage):
    fits(page)
    DEST.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=DEST / f"round14-review-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_returned_question_resumes_at_the_verified_revision_and_reopens_on_change(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    owner = logged_page("owner", width=width)
    path = tmp_path / "browser.sqlite3"
    experts = set()

    def review_round(title, returned):
        if returned:
            campaign = dispatch(page, fdg_url, "MC-01", title)
        else:
            page.locator("#rev-title").fill(title)
            with page.expect_response(
                lambda r: r.url.endswith("/reviews/preview")
            ) as preview:
                campaign = launch(page)
            assert (
                preview.value.request.post_data_json["evidence_for"]
                == first["items"][0]["id"]
            )
            assert campaign["title"] == title
        for packet in campaign["packets"]:
            assert packet["expert"] not in experts
            experts.add(packet["expert"])
            reviewer = logged_page(packet["expert"], width=width)
            reviewer.goto(fdg_url + "/#tasks")
            claim(reviewer)
            fill(reviewer, "周日")
            seal(reviewer)
        owner.goto(fdg_url + "/#tasks")
        owner.reload()
        owner.locator("[data-open]").first.click()
        expect(owner.locator("[data-comment]")).to_be_visible()
        if returned:
            owner.locator("[data-comment]").fill("合成补证，核对原时段。")
        with owner.expect_response(lambda r: r.url.endswith("/decision")) as response:
            owner.locator("[data-return]" if returned else "[data-confirm]").click()
        assert response.value.json()["state"] == (
            "needs_evidence" if returned else "frozen"
        )
        return campaign

    first = review_round("退回的原题", True)
    page.goto(fdg_url + "/#dashboard")
    page.get_by_role("link", name="核对缺证样本").first.click()
    page.get_by_role("button", name="核对原样本").click()
    expect(page.locator("[data-preview]")).to_be_disabled(timeout=1600)
    expect(page.locator(".rev-area")).to_contain_text("请先补齐")
    expect(page.locator("[data-inspect]").first).to_be_enabled()
    snapshot(page, width, "blocked")
    with connect(path, write=True) as db:
        change(db)
    page.reload()
    expect(page.locator("[data-preview]")).to_be_enabled()
    second = review_round("补充证据复核", False)
    page.goto(fdg_url + "/#dashboard")
    page.get_by_role("link", name="核对缺证样本").first.click()
    selected = page.locator("[data-campaign][aria-pressed=true]")
    expect(selected).to_contain_text(first["title"])
    expect(page.locator("[data-evidence]")).to_contain_text("v2", timeout=1600)
    page.locator("[data-evidence]").click()
    expect(selected).to_contain_text(second["title"])
    expect(page.locator(".rev-area")).to_contain_text("金标已冻结")
    page.go_back()
    expect(selected).to_contain_text(first["title"])
    result_column = page.locator(".rev-progress-layout tbody tr td:last-child").first
    assert result_column.evaluate(
        """cell => cell.getBoundingClientRect().right <= cell.closest('.table-wrap').getBoundingClientRect().right + 1"""
    ), "复核结果在首屏横向范围以外，无法直接看到待补证状态"
    snapshot(page, width, "before")
    with page.expect_response(lambda r: r.url.endswith("/reconcile")) as result:
        page.locator("[data-reconcile]").click()
    assert result.value.json()["item"] == second["items"][0]["id"]
    expect(page.locator(".rev-area")).to_contain_text("补证已核对")
    page.reload()
    expect(page.locator("[data-reconcile]")).to_have_count(0)
    expect(page.locator(".rev-area")).to_contain_text("补证已核对")
    snapshot(page, width, "confirmed")
    page.goto(fdg_url + "/#dashboard")
    expect(card(page)).to_contain_text("已交 4 份")
    expect(page.get_by_role("link", name="核对缺证样本")).to_have_count(0)
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reconcile'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (second["id"],)
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (first["id"],)
            ).fetchone()[0]
            == 0
        )
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    page.reload()
    page.get_by_role("link", name="核对缺证样本").first.click()
    expect(selected).to_contain_text(first["title"])
    expect(page.locator("[data-evidence],[data-reconcile]")).to_have_count(0)
    expect(page.locator(".rev-area")).to_contain_text("待补证")
    snapshot(page, width, "reopened")
    page.get_by_role("button", name="核对原样本").click()
    expect(page.locator("input[name='sample']:checked")).to_have_count(1)
    expect(page.locator("[data-kind=label]")).to_have_attribute("aria-pressed", "true")
    page.go_back()
    expect(selected).to_contain_text(first["title"])
