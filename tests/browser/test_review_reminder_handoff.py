"""Verify the same invitation from both the FDE and assigned expert views."""

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, launch, seal


@pytest.mark.parametrize("width", [390, 1440])
def test_obsolete_form_cannot_be_copied_or_reminded_but_can_be_withdrawn(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews/MC-01")
    page.locator("[data-preview]").click()
    with page.expect_response(
        lambda r: r.url.endswith("/reviews/campaigns") and r.request.method == "GET"
    ) as reread:
        page.locator("[data-send]").click()
    (campaign,) = reread.value.json()["items"]
    expert = logged_page(campaign["packets"][0]["expert"], width=width)
    expert.goto(fdg_url + "/#tasks")
    expect(expert.get_by_role("button", name="领取问卷", exact=True)).to_be_visible()
    # The send confirmation belongs to this view. A reload would discard it
    # before the copy notice has a chance to exercise the pinned route.
    progress = fdg_url + "/#reviews/progress/" + campaign["id"]
    confirmation = page.get_by_text("站内邀请已生成。", exact=True)
    expect(page).to_have_url(progress)
    expect(confirmation).to_be_visible()
    expect(page.locator("[data-link]")).to_have_count(2)
    # Drive the mock with the same logged-in page and the same campaign.
    probe = importlib.import_module("manual.intent-audit.probe_feishu_depth")

    def read(path):
        result = page.request.get(fdg_url + path, headers={"X-Tenant": "jc"})
        return httpx.Response(result.status, content=result.body())

    fde = SimpleNamespace(get=read)
    cards, state = probe.prepare(fde, probe.CHANNEL, probe.MEMBERS)
    assert state == "ready" and len(cards) == 2
    assert probe.current(fde)[0]["id"] == campaign["id"]
    requests = []

    def endpoint(request):
        requests.append(json.loads(request.content)["uuid"])
        raise httpx.ReadTimeout("mock accepted but did not reply", request=request)

    def attempt():
        return probe.mock_attempt(
            fde, probe.CHANNEL, probe.MEMBERS, cards[0], httpx.MockTransport(endpoint)
        )

    assert attempt() == "unknown" and requests == [cards[0]["uuid"]]
    page.evaluate("""() => {
        window.copied = [];
        Object.defineProperty(navigator, 'clipboard', {
            configurable: true, value: { writeText: async value => window.copied.push(value) }
        });
    }""")
    # The link list renders after the campaign reread; on the loaded free
    # runner the first link can stay unclickable past the 5s default (PR run
    # 50833849913, [390] click timed out). Widen only this click budget.
    page.locator("[data-link]").first.click(timeout=30000)
    expected = fdg_url + "/#invite/" + campaign["packets"][0]["token"]
    page.wait_for_function(
        "expected => window.copied.length===1 && window.copied[0]===expected",
        arg=expected,
    )
    # Showing the copy notice must not turn the pinned progress URL into a
    # route change. The FDE still has the same invitation open when it expires.
    expect(
        page.get_by_text("已复制专属链接。仅本人可领取。", exact=True)
    ).to_be_visible()
    expect(page).to_have_url(progress)
    expect(confirmation).to_be_visible()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    # The FDE still has a now-obsolete invitation open. Do not copy it first.
    page.locator("[data-link]").first.click()
    expect(page.locator("[data-link]")).to_have_count(0, timeout=2000)
    expired = page.get_by_text("邀请已失效，请核对最新指派。", exact=True)
    expect(expired).to_be_visible()
    assert page.evaluate("window.copied") == [expected]
    assert attempt() == "inactive" and requests == [cards[0]["uuid"]]
    assert probe.prepare(fde, probe.CHANNEL, probe.MEMBERS) == ([], "ready")
    expect(page.get_by_text("复制专属链接", exact=True)).to_have_count(0)
    page.locator("[data-refresh]").click()
    expect(page.locator("[data-link]")).to_have_count(0, timeout=2000)
    expect(page.locator("[data-remind]")).to_have_count(0)
    expect(page.locator("[data-move]")).to_have_count(0)
    expect(page.locator("[data-withdraw]")).to_have_count(2)
    expect(page.locator("body")).to_contain_text("题面已变化")
    expect(page.locator("body")).to_contain_text("仍缺 2 份独立指派")
    expert.reload()
    expect(expert.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    expect(expired).to_have_count(0, timeout=7500)
    page.screenshot(
        path=Path("artifacts/intent-depth")
        / f"round12-feishu-{mode}-stale-{width}.png",
        full_page=True,
    )
    page.locator("[data-withdraw]").first.click()
    page.get_by_role("button", name="确认撤回", exact=True).click()
    expect(page.locator("[data-withdraw]")).to_have_count(1)
    expect(page.locator("[data-move]")).to_have_count(0, timeout=1000)
    expect(page.locator("[data-preview]")).to_have_count(0)
    page.locator("[data-revoke-all]").click()
    page.get_by_role("button", name="确认撤回", exact=True).click()
    expect(page.locator("[data-withdraw]")).to_have_count(0)
    expect(
        page.locator(".rev-delivery").get_by_text("已撤回", exact=True)
    ).to_have_count(2)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE status='revoked' AND reminder_at IS NULL AND receipt IS NULL"
            ).fetchone()[0]
            == 2
        )

    # Reissue the corrected revision to the same unexposed experts. The old
    # transport retry must not follow them into their new assignments.
    page.reload()
    expect(page.locator(".rev-campaign[aria-pressed=true]")).to_contain_text("已撤回")
    expect(page.locator("[data-preview]")).to_be_visible()
    expect(page.locator("[data-reissue]")).to_contain_text("MC-01")
    assert page.url.endswith("#reviews/progress/" + campaign["id"])
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    page.screenshot(
        path=Path("artifacts/intent-depth") / f"round19-reissue-{mode}-{width}.png",
        full_page=True,
    )
    updated = launch(page)
    assert updated["kind"] == campaign["kind"] and len(updated["items"]) == 1
    assert updated["id"] != campaign["id"]
    assert updated["items"][0]["revision"] == campaign["items"][0]["revision"] + 1
    assert updated["items"][0]["sample"] == campaign["items"][0]["sample"] == "MC-01"
    replacement, state = probe.prepare(fde, probe.CHANNEL, probe.MEMBERS)
    assert state == "ready" and len(replacement) == 2
    assert {c["receive_id"] for c in replacement} == {c["receive_id"] for c in cards}
    assert {c["uuid"] for c in replacement}.isdisjoint(c["uuid"] for c in cards)
    assert attempt() == "inactive" and requests == [cards[0]["uuid"]]
    expert.reload()
    claim(expert)
    fill(expert, "周日")
    seal(expert)
    expert.goto(fdg_url + "/#tasks")
    expert.reload()
    expect(expert.get_by_role("button", name="查看回执", exact=True)).to_be_visible()
    with page.expect_response(
        lambda r: r.url.endswith("/reviews/campaigns") and r.request.method == "GET"
    ) as result:
        page.locator("[data-refresh]").click()
    latest, original = result.value.json()["items"]
    assert latest["id"] == updated["id"] and latest["received"] == 1
    assert original["id"] == campaign["id"] and original["received"] == 0
    expect(page.locator(".rev-stats")).to_contain_text("1 / 2")
    pending, state = probe.prepare(fde, probe.CHANNEL, probe.MEMBERS)
    assert state == "ready" and len(pending) == 1 and pending[0] in replacement
    assert (
        pending[0]["receive_id"]
        != probe.MEMBERS[(*probe.CHANNEL, campaign["packets"][0]["expert"])]
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT campaign,status,receipt FROM rev_packets WHERE receipt IS NOT NULL"
        ).fetchall()
        assert (
            len(rows) == 1
            and rows[0][0] == updated["id"]
            and rows[0][1] == "submitted"
            and rows[0][2]
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_individual_withdrawals_recheck_revision_before_rating_reissue(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews/MC-01")
    original = launch(page, rating=True)
    path = tmp_path / "browser.sqlite3"

    def revise():
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
                ).rowcount
                == 1
            )

    revise()
    page.locator("[data-refresh]").click()
    expect(page.get_by_text("题面已变化", exact=True).first).to_be_visible()
    for remaining in reversed(range(len(original["packets"]))):
        expect(page.locator("[data-preview]")).to_have_count(0)
        page.locator("[data-withdraw]").first.click()
        page.get_by_role("button", name="确认撤回", exact=True).click()
        expect(page.locator("[data-withdraw]")).to_have_count(remaining)
    offer = page.locator("[data-reissue]")
    expect(offer).to_contain_text("MC-01 · v1 → v2")
    expect(offer).to_contain_text("匿名盲评")
    revise()
    with page.expect_response("**/reviews/preview") as preview:
        offer.locator("[data-preview]").click()
    assert preview.value.json()["items"][0]["revision"] == 3
    expect(page.locator(".rev-error[role=alert]")).to_contain_text("版本已变化")
    expect(page.locator("[data-send]")).to_have_count(0)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth")
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM rev_campaigns").fetchone()[0] == 1
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    page.screenshot(
        path=Path("artifacts/intent-depth") / f"round19-version-{mode}-{width}.png",
        full_page=True,
    )
    page.locator("[data-refresh]").click()
    expect(offer).to_contain_text("MC-01 · v1 → v3")
    updated = launch(page)
    assert updated["kind"] == original["kind"] == "rating"
    queue = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()["review_work"]
    assert queue["focus"] == updated["id"] and queue["pending"] == updated["required"]
    assert queue["shortfall"] == 0
    page.locator("[data-campaign]").filter(has_text=original["title"]).last.click()
    expect(page.locator(".rev-checks")).to_contain_text("已撤回")
    expect(page.locator("[data-preview]")).to_have_count(0)
    expect(page.locator(".rev-area")).not_to_contain_text("仍缺")
    page.get_by_role("button", name="查看新版活动").click()
    expect(page.locator(".rev-checks")).to_contain_text("v3")
    (item,) = updated["items"]
    assert item["sample"] == "MC-01" and item["revision"] == 3
    page.reload()
    expect(page.locator(".rev-campaign[aria-pressed=true]")).to_contain_text(
        updated["title"]
    )
    assert page.url.endswith("#reviews/progress/" + updated["id"])
