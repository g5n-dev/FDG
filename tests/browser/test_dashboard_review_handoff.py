"""One real dispatch, two managers, an intervening withdrawal and a changed question."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch, seal
from tests.test_dashboard_review_closure import add_manager

DEST = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def capture(page, width, tag):
    DEST.mkdir(exist_ok=True, parents=True)
    fits(page)
    page.screenshot(
        path=DEST / f"round13-dashboard-{MODE}-{tag}-{width}.png",
        full_page=True,
        animations="disabled",
    )


def card(page):
    return page.locator("a").filter(has_text="待收专家判断").first


def dispatch(page, base, sid, title):
    page.goto(base + "/#reviews/" + sid)
    page.locator("#rev-title").fill(title)
    result = launch(page)
    assert result["title"] == title and result["required"] == 2
    return result


@pytest.mark.parametrize("width", [390, 1440])
def test_dashboard_opens_pending_campaign_and_recovers_changed_questions(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    first = dispatch(page, fdg_url, "MC-01", "原问卷仍待收")
    closed = dispatch(page, fdg_url, "LC-07", "新问卷已撤回")
    assert closed["id"] != first["id"]
    page.locator("[data-revoke-all]").click()
    page.get_by_role("button", name="确认撤回", exact=True).click()
    expect(page.locator("[data-withdraw]")).to_have_count(0)
    page.goto(fdg_url + "/#dashboard")
    expect(card(page).locator("strong")).to_have_text("2")
    card(page).click()
    selected = page.locator("[data-campaign][aria-pressed=true]")
    expect(selected).to_contain_text(first["title"], timeout=2000)
    expect(page.locator("[data-remind]")).to_be_visible()
    page.reload()
    expect(selected).to_contain_text(first["title"])
    page.locator("[data-campaign]").filter(has_text=closed["title"]).click()
    expect(selected).to_contain_text(closed["title"])
    page.reload()
    expect(selected).to_contain_text(closed["title"], timeout=2000)
    page.go_back()
    expect(selected).to_contain_text(first["title"])
    page.go_back()
    expect(card(page).locator("strong")).to_have_text("2")
    colleague = logged_page("second-fde", width=width)
    expect(card(colleague).locator("strong")).to_have_text("0")
    expect(
        colleague.locator("tr").filter(has_text="智能客服运营").locator("td").nth(2)
    ).to_have_text("2")
    card(colleague).click()
    expect(colleague.locator("[data-preview]")).to_be_visible()
    expect(colleague.locator("[data-campaign]")).to_have_count(0)
    colleague.goto(fdg_url + "/#reviews/progress/" + first["id"])
    expect(colleague.locator(".rev-error")).to_contain_text("无法核对原活动")
    expect(
        colleague.locator("[data-remind],[data-link],[data-campaign]")
    ).to_have_count(0)
    expect(colleague.locator("[data-preview]")).to_be_disabled()
    expert = logged_page(first["packets"][0]["expert"], width=width)
    expert.goto(fdg_url + "/#tasks")
    claim(expert)
    fill(expert, "周日")
    seal(expert)
    page.reload()
    expect(card(page).locator("strong")).to_have_text("1")
    expect(card(page)).to_contain_text("已交 1 份")
    expect(page.locator(".wb-view")).to_contain_text("封存专家答卷", timeout=2000)
    capture(page, width, "pending")
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE id='MC-01' AND tenant='jc'"
            ).rowcount
            == 1
        )
    page.reload()
    expect(card(page).locator("strong")).to_have_text("0")
    expect(card(page)).to_contain_text("缺 1 份")
    capture(page, width, "gap")
    page.get_by_role("link", name="核对指派缺口", exact=False).click()
    expect(selected).to_contain_text(first["title"])
    expect(page.locator("[data-remind]")).to_have_count(0)
    expect(page.locator(".rev-progress-layout")).to_contain_text("仍缺 1 份独立指派")
    capture(page, width, "review")
    page.locator("[data-revoke-all]").click()
    page.get_by_role("button", name="确认撤回", exact=True).click()
    expect(page.locator("[data-withdraw]")).to_have_count(0)
    page.go_back()
    expect(card(page).locator("strong")).to_have_text("0")
    expect(card(page)).not_to_contain_text("缺 1 份")
    expect(card(page)).to_contain_text("已交 1 份")
    page.get_by_role("link", name="发起问卷评测").first.click()
    expect(page.locator("[data-preview]")).to_be_visible()
    with connect(path) as db:
        assert [
            tuple(x)
            for x in db.execute("""SELECT status,count(*),count(receipt)
                   FROM rev_packets WHERE tenant='jc' GROUP BY status ORDER BY status""")
        ] == [("revoked", 3, 0), ("submitted", 1, 1)]


@pytest.mark.parametrize("width", [390, 1440])
def test_dashboard_two_submissions_still_require_missing_evidence(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    campaign = dispatch(page, fdg_url, "LC-07", "材料缺失需查清")
    for packet in campaign["packets"]:
        expert = logged_page(packet["expert"], width=width)
        expert.goto(fdg_url + "/#tasks")
        claim(expert)
        expert.locator("[data-outcome]").select_option("missing")
        expert.locator("[data-reason]").fill("需补充前文业务记录。")
        seal(expert)
    page.goto(fdg_url + "/#dashboard")
    expect(card(page).locator("strong")).to_have_text("0")
    expect(card(page)).to_contain_text("已交 2 份")
    link = page.get_by_role("link", name="核对缺证样本", exact=False)
    expect(link).to_contain_text("1 条样本需补充材料")
    capture(page, width, "missing")
    link.click()
    expect(page.locator("[data-campaign][aria-pressed=true]")).to_contain_text(
        campaign["title"]
    )
    expect(page.locator(".rev-progress-layout tbody")).to_contain_text("待补证")
    expect(page.locator("[data-remind]")).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT state FROM rev_items WHERE tenant='jc' AND campaign=?",
                (campaign["id"],),
            ).fetchone()[0]
            == "needs_evidence"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE tenant='jc' AND source=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 0
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_blocked_review_has_its_own_route_while_other_receipts_are_pending(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    sealed = dispatch(page, fdg_url, "MC-01", "同名问卷")
    for packet in sealed["packets"]:
        expert = logged_page(packet["expert"], width=width)
        expert.goto(fdg_url + "/#tasks")
        claim(expert)
        fill(expert, "周日")
        seal(expert)
    pending = dispatch(page, fdg_url, "LC-07", "同名问卷")
    page.goto(fdg_url + "/#dashboard")
    link = page.get_by_role("link", name="查看受阻问卷", exact=True)
    expect(card(page).locator("strong")).to_have_text("2")
    expect(link).to_have_count(0)
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "DELETE FROM memberships WHERE tenant='jc' AND user_id='owner' AND role='owner'"
            ).rowcount
            == 1
        )
    page.reload()
    expect(card(page)).to_have_attribute("href", "#reviews/progress/" + pending["id"])
    expect(card(page)).to_contain_text("已交 2 份")
    expect(link).to_have_attribute("href", "#reviews/progress/" + sealed["id"])
    expect(page.locator(".rev-owner-note")).to_contain_text("1 题复核受阻")
    assert page.locator(".rev-owner-note").evaluate(
        """el => el.getBoundingClientRect().top -
           el.previousElementSibling.getBoundingClientRect().bottom >= 12"""
    ), "受阻提醒与指标卡应分开显示"
    link.focus()
    expect(link).to_be_focused()
    assert link.evaluate(
        "el => el.clientHeight >= 44 && getComputedStyle(el).outlineStyle !== 'none'"
    )
    fits(page)
    link.press("Enter")
    selected = page.locator("[data-campaign][aria-pressed=true]")
    for _ in range(2):
        expect(selected).to_contain_text("MC-01")
        expect(selected).to_contain_text("复核受阻")
        expect(page.locator(".rev-checks tbody")).to_contain_text("复核受阻")
        expect(page.locator(".rev-owner-note")).to_contain_text(
            "恢复原金标负责人的授权"
        )
        expect(page.locator("[data-assign],[data-remind]")).to_have_count(0)
        fits(page)
        if _ == 0:
            page.reload()
    with connect(path, write=True) as db:
        db.execute("INSERT INTO memberships VALUES('jc','owner','owner')")
    page.locator("[data-refresh]").click()
    expect(selected).not_to_contain_text("复核受阻")
    expect(page.locator(".rev-owner-note")).to_have_count(0)
    expect(page.locator(".rev-checks tbody")).to_contain_text("待复核")
    page.go_back()
    expect(card(page).locator("strong")).to_have_text("2")
    expect(link).to_have_count(0)
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT state FROM rev_items WHERE campaign=? AND tenant='jc'",
                (sealed["id"],),
            ).fetchone()[0]
            == "ready"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE tenant='jc' AND source=?",
                (sealed["id"],),
            ).fetchone()[0]
            == 0
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_historical_conflict_stays_visible_after_owner_access_returns(
    logged_page, fdg_url, tmp_path, width
):
    manager = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    campaign = dispatch(manager, fdg_url, "MC-01", "同题独立复核")
    for packet in campaign["packets"]:
        expert = logged_page(packet["expert"], width=width)
        expert.goto(fdg_url + "/#tasks")
        claim(expert)
        fill(expert, "周日")
        seal(expert)
    with connect(path, write=True) as db:
        # Historical question assignment, before enforcement of member_history.
        db.execute(
            """INSERT INTO rev_packets(tenant,id,campaign,expert,token,status,updated_at)
            VALUES ('jc','old-slot',?,'owner','old-ticket','replaced','2025-01-01')""",
            (campaign["id"],),
        )
        db.execute(
            """INSERT INTO rev_slots SELECT tenant,'old-slot',id,1,0,NULL FROM rev_items
            WHERE tenant='jc' AND campaign=?""",
            (campaign["id"],),
        )
        db.execute("DELETE FROM memberships WHERE tenant='jc' AND user_id='owner'")
    manager.reload()
    expect(manager.locator(".rev-checks tbody")).to_contain_text("复核受阻")
    with connect(path, write=True) as db:
        db.execute("INSERT INTO memberships VALUES('jc','owner','owner')")
    manager.reload()
    selected = manager.locator("[data-campaign][aria-pressed=true]")
    expect(selected).to_contain_text("同题独立复核")
    expect(manager.locator(".rev-checks tbody")).to_contain_text("MC-01")
    warning = manager.locator(".rev-owner-note")
    expect(warning).to_contain_text("独立性冲突", timeout=1800)
    expect(warning).to_contain_text("MC-01 · v1")
    expect(warning).not_to_contain_text("恢复原金标负责人的授权")
    expect(manager.locator("[data-remind],[data-assign]")).to_have_count(0)
    fits(manager)
    manager.goto(fdg_url + "/#dashboard")
    link = manager.get_by_role("link", name="查看受阻问卷", exact=True)
    expect(link).to_have_attribute("href", "#reviews/progress/" + campaign["id"])
    link.press("Enter")
    expect(warning).to_contain_text("独立性冲突")
    fits(manager)
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE tenant='jc' AND status='submitted'"
            ).fetchone()[0]
            == 2
        )
        assert db.execute(
            "SELECT state, gold_id FROM rev_items WHERE tenant='jc' AND campaign=?",
            (campaign["id"],),
        ).fetchone()[:] == ("ready", None)


@pytest.mark.parametrize("width", [390, 1440])
def test_late_campaign_refresh_cannot_erase_newer_blocked_owner(
    logged_page, fdg_url, tmp_path, width
):
    manager = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    campaign = dispatch(manager, fdg_url, "MC-01", "复核授权交接")
    for packet in campaign["packets"]:
        expert = logged_page(packet["expert"], width=width)
        expert.goto(fdg_url + "/#tasks")
        claim(expert)
        fill(expert, "周日")
        seal(expert)
    manager.reload()
    checks = manager.locator(".rev-checks tbody")
    expect(manager.locator("[data-campaign][aria-pressed=true]")).to_contain_text(
        campaign["title"]
    )
    expect(checks).to_contain_text("待复核")
    endpoint = "**/api/reviews/campaigns"
    held = []

    def delay(route):
        if held:
            route.continue_()
            return
        first = route.fetch()
        assert first.ok and not first.json()["items"][0]["items"][0]["awaiting_owner"]
        held.append((route, first))
        manager.evaluate("window.__held = true")

    manager.route(endpoint, delay)
    with manager.expect_request(endpoint):
        manager.locator("[data-refresh]").click()
    manager.wait_for_function("() => !!window.__held", timeout=2500)
    assert len(held) == 1
    with connect(path, write=True) as db:
        assert db.execute("UPDATE users SET active=0 WHERE id='owner'").rowcount == 1
    with manager.expect_response(endpoint) as fresh:
        manager.locator("[data-tab=progress]").click()
    assert fresh.value.json()["items"][0]["items"][0]["awaiting_owner"]
    expect(checks).to_contain_text("复核受阻")
    route, old = held[0]
    with manager.expect_response(endpoint) as delivered:
        route.fulfill(response=old)
    assert delivered.value.status == 200 and delivered.value.finished() is None
    assert not delivered.value.json()["items"][0]["items"][0]["awaiting_owner"]
    manager.evaluate(
        "() => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)))"
    )
    expect(checks).to_contain_text("复核受阻", timeout=1200)
    warning = manager.locator(".rev-owner-note")
    expect(warning).to_contain_text("MC-01 · v1")
    expect(warning).to_contain_text(campaign["id"])
    expect(warning).to_contain_text("无法恢复")
    expect(warning).not_to_contain_text("owner")
    manager.reload()
    expect(warning).to_contain_text(campaign["id"])
    expect(manager.locator("[data-assign],[data-remind]")).to_have_count(0)
    fits(manager)
    with connect(path, write=True) as db:
        assert db.execute("UPDATE users SET active=1 WHERE id='owner'").rowcount == 1
    manager.locator("[data-refresh]").press("Enter")
    expect(warning).to_have_count(0)
    expect(checks).to_contain_text("待复核")
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE tenant='jc' AND status='submitted' AND campaign=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE tenant='jc' AND source=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 0
        )
