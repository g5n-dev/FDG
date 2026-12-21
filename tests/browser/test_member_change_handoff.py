"""A stale roster must not cancel work assigned after a human handoff."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch, seal

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def confirm(page, label):
    page.get_by_role("button", name=label, exact=True).click()


def snapshot(page, width, stage, details):
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    stem = OUT / f"round20-member-{MODE}-{stage}-{width}"
    page.screenshot(
        path=stem.with_suffix(".png"), full_page=True, animations="disabled"
    )
    stem.with_suffix(".json").write_text(
        json.dumps(details, ensure_ascii=False, indent=2)
    )


def board(page, url):
    r = page.request.get(url + "/api/dashboard", headers={"X-Tenant": "jc"})
    assert r.ok
    return r.json()["review_work"]


@pytest.mark.parametrize("width", [390, 1440])
def test_old_member_dialog_cannot_cancel_a_rejoined_experts_new_sheet(
    logged_page, fdg_url, tmp_path, width
):
    stale = logged_page("admin", width=width)
    admin = logged_page("admin", width=width)
    remove = "[data-remove='expert1']"
    stale.locator(remove).click()
    admin.locator(remove).click()
    confirm(admin, "确认移除")
    expect(admin.locator(remove)).to_have_count(0)
    admin.locator("#newMember").click()
    admin.get_by_label("账号来源").select_option("existing")
    admin.get_by_label("登录名").fill("expert1")
    admin.get_by_label("当前租户角色").select_option("expert")
    confirm(admin, "添加")
    expect(admin.locator(remove)).to_be_visible()

    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    assert sorted(p["expert"] for p in campaign["packets"]) == ["expert1", "expert2"]
    expert = logged_page("expert1", width=width)
    claim(expert)
    fill(expert, "周日")
    expect(expert.locator("[data-status]")).to_have_text("草稿已保存")
    initial = board(fde, fdg_url)
    assert initial["pending"] == 2 and initial["shortfall"] == 0
    with stale.expect_response("**/api/members/expert1") as attempt:
        confirm(stale, "确认移除")
    after = board(fde, fdg_url)
    assert (attempt.value.status, after["pending"], after["shortfall"]) == (412, 2, 0)
    assert attempt.value.request.headers["if-match"]
    expect(stale.get_by_role("dialog")).to_contain_text("成员授权已变化")
    expect(stale.get_by_role("dialog")).to_contain_text("expert1")
    expect(stale.get_by_role("dialog")).to_contain_text("智能客服运营")
    confirm(stale, "核对最新成员")
    expect(stale.get_by_role("dialog")).to_have_count(0)
    expect(stale.locator(remove)).to_be_visible()
    seal(expert)
    receipt = expert.locator(".rev-receipt code").inner_text()
    expert.reload()
    expect(expert.locator(".rev-receipt code")).to_have_text(receipt)
    fde.reload()
    expect(fde.locator(".rev-stats")).to_contain_text("1 / 2")
    final = board(fde, fdg_url)
    assert final["pending"] == final["submitted"] == 1 and final["shortfall"] == 0
    assert initial["focus"] == final["focus"] == campaign["id"]
    with connect(tmp_path / "browser.sqlite3") as db:
        actions = [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource='expert1' AND action LIKE 'member.%' ORDER BY id"
            )
        ]
        assert actions == ["member.revoke", "member.assign"]
        result = db.execute(
            """SELECT p.status,p.receipt,i.sample,i.revision,x.answer
            FROM rev_packets p JOIN rev_slots x ON p.tenant=x.tenant AND p.id=x.packet
            JOIN rev_items i ON x.tenant=i.tenant AND x.item=i.id
            WHERE p.tenant='jc' AND p.campaign=? AND p.expert='expert1'""",
            (campaign["id"],),
        ).fetchone()
        assert tuple(result[:4]) == ("submitted", receipt, "MC-01", 1)
        assert json.loads(result[4])["expected"]["日期"] == "周日"
    snapshot(
        fde,
        width,
        "rejoined",
        dict(
            tenant="jc",
            campaign=campaign["id"],
            sample="MC-01",
            revision=1,
            status=attempt.value.status,
            initial=initial,
            after=after,
            final=final,
            events=actions,
            receipt_matches=True,
            answer="周日",
        ),
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_scope_receipt_loss_then_new_grant_requires_read_only_check(
    logged_page, fdg_url, width
):
    admin = logged_page("admin", width=width)
    peer = logged_page("admin", width=width)
    scope = "[data-fde-scope='fde']"
    changes, reads = [], []

    def interrupt(route):
        response = route.fetch()
        changes.append(response.status)
        route.fulfill(status=503, json={"detail": "模拟回执中断"})

    admin.route("**/api/members/fde/fde-scope", interrupt)
    admin.locator(scope).click()
    confirm(admin, "确认调整")
    dialog = admin.get_by_role("dialog")
    expect(dialog).to_contain_text("核对最新成员")
    assert changes == [200]
    peer.reload()
    expect(peer.locator(scope)).to_have_text("授予完整 FDE")
    peer.locator(scope).click()
    confirm(peer, "确认调整")
    expect(peer.locator(scope)).to_have_text("设为仅汇总")

    def check_read(route):
        if not reads:
            reads.append(503)
            route.fulfill(status=503, json={"detail": "模拟暂时无法回读"})
        else:
            reads.append(200)
            route.continue_()

    admin.route("**/api/workspace", check_read)
    confirm(admin, "核对最新成员")
    expect(dialog).to_contain_text("暂时无法")
    expect(dialog.get_by_role("button", name="确认调整")).to_have_count(0)
    fits(admin)
    confirm(admin, "核对最新成员")
    expect(dialog).to_have_count(0)
    expect(admin.locator(scope)).to_have_text("设为仅汇总")
    admin.reload()
    expect(admin.locator(scope)).to_have_text("设为仅汇总")
    assert changes == [200] and reads[:2] == [503, 200]
    snapshot(
        admin,
        width,
        "recheck",
        dict(tenant="jc", member="fde", writes=changes, reads=reads, role="fde"),
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_partial_workspace_read_cannot_retire_the_recovery_dialog(logged_page, width):
    admin = logged_page("admin", width=width)
    scope = admin.locator("[data-fde-scope='fde']")
    writes, reads, errors = [], [], []
    admin.on("pageerror", lambda exc: errors.append(str(exc)))

    def lose_receipt(route):
        writes.append(route.fetch().status)
        route.fulfill(status=503, json={"detail": "模拟回执中断"})

    admin.route("**/api/members/fde/fde-scope", lose_receipt)
    scope.click()
    confirm(admin, "确认调整")
    dialog = admin.get_by_role("dialog")
    expect(dialog).to_contain_text("核对最新成员")

    def partial(route):
        response = route.fetch()
        assert response.status == 200
        body = response.json()
        missing = ["targets", "roles", None][len(reads)]
        if missing:
            del body[missing]
        reads.append(missing)
        route.fulfill(response=response, json=body)

    admin.route("**/api/workspace", partial)
    for missing in ["targets", "roles"]:
        with admin.expect_response("**/api/workspace") as check:
            confirm(admin, "核对最新成员")
        assert check.value.status == 200 and reads[-1] == missing
        expect(dialog).to_contain_text("暂时无法核对成员")
        expect(dialog.get_by_role("button", name="核对最新成员")).to_be_enabled()
        expect(dialog.get_by_role("button", name="确认调整")).to_have_count(0)
    confirm(admin, "核对最新成员")
    expect(dialog).to_have_count(0)
    expect(scope).to_have_text("授予完整 FDE")
    assert not errors and writes == [200] and reads == ["targets", "roles", None]
    snapshot(admin, width, "partial", dict(writes=writes, omitted=reads, errors=errors))
