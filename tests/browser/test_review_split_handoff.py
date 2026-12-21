"""A changed question must not strand a sealed review on the other half of a sheet."""

import json
from types import SimpleNamespace
import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import launch, claim, fill, seal, fits
from tests.browser.test_dashboard_review_handoff import DEST, MODE
from tests.test_review_split_closure import mock, current


@pytest.mark.parametrize("width", [390, 1440])
def test_mixed_sheet_rescue_survives_missing_ack_and_returns_to_original(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews/select/new")
    page.locator("[data-clear]").click()
    for sid in ["MC-01", "MC-02"]:
        page.locator(".rev-case").filter(has_text=sid).locator("[name=sample]").check()
    for box in page.locator("[name=expert]").all()[2:]:
        box.uncheck()
    page.locator("#rev-title").fill("混合问卷交接")
    original = launch(page)
    cid = original["id"]
    pair, single = sorted(original["packets"], key=lambda x: -x["count"])
    assert pair["count"] == 2 and single["count"] == 1

    def read(path):
        r = page.request.get(fdg_url + path, headers={"X-Tenant": "jc"})
        return httpx.Response(r.status, content=r.body())

    manager = SimpleNamespace(get=read)

    def queue():
        return read("/api/dashboard").json()["review_work"]

    def cards():
        items, state = mock.prepare(manager, mock.CHANNEL, mock.MEMBERS)
        assert state == "ready"
        return items

    def answer(name):
        expert = logged_page(name, width=width)
        expert.goto(fdg_url + "/#tasks")
        doc = claim(expert)
        assert len(doc["questions"]) == 1 and doc["questions"][0]["draft"] == {}
        fill(expert, "周日")
        seal(expert)
        code = expert.locator(".rev-receipt code").inner_text()
        expert.reload()
        expect(expert.locator(".rev-receipt code")).to_have_text(code)
        return code

    first = answer(single["expert"])
    (obsolete,) = cards()
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-02'"
            ).rowcount
            == 1
        )
    assert cards() == []
    page.reload()
    page.locator("[data-withdraw]").click()
    with page.expect_response("**/reviews/campaigns") as seen:
        page.locator("[data-confirm]").click()
    assert seen.value.json()["items"][0]["received"] == 1
    assert queue()["shortfall"] == 2 and queue()["pending"] == 0
    move = page.get_by_role("button", name="仅改派有效题")
    expect(move).to_be_visible(timeout=2000)
    move.click()
    expect(page.locator(".rev-modal")).to_contain_text("MC-01")
    page.locator(".rev-modal select").select_option("expert3")
    writes = []

    def lost(route):
        writes.append(route.request.post_data_json)
        assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "模拟提交后中断"})

    page.route("**/actions", lost)
    page.locator(".rev-modal [data-confirm]").click()
    page.get_by_role("button", name="核对最新指派").click()
    expect(page.locator(".rev-modal")).to_have_count(0)
    assert len(writes) == 1 and writes[0]["retained_items"] == [
        original["items"][0]["id"]
    ]
    (fresh,) = cards()
    assert fresh["receive_id"] == "ou_fixture_3" and fresh["uuid"] != obsolete["uuid"]
    assert (
        mock.mock_attempt(
            manager,
            mock.CHANNEL,
            mock.MEMBERS,
            obsolete,
            httpx.MockTransport(lambda req: pytest.fail("旧邀请被投递")),
        )
        == "inactive"
    )
    assert queue()["shortfall"] == queue()["pending"] == 1
    second = answer("expert3")
    assert first != second
    page.reload()
    expect(page.locator(".rev-checks")).to_contain_text("待复核")
    page.get_by_role("button", name="预览这题的新版").click()
    expect(page.locator(".rev-modal")).to_contain_text("MC-02 v2")
    expect(page.locator(".rev-modal")).not_to_contain_text("原活动停止收件")
    with page.expect_response(
        lambda r: r.url.endswith("/reviews/campaigns") and r.request.method == "GET"
    ):
        page.locator("[data-send]").click()
    expect(page.locator("[data-link]")).to_have_count(1)
    latest = current(manager, cid)
    new_id = latest["items"][1]["reissued_to"]
    assert page.url.endswith(new_id) and queue()["focus"] == new_id
    expect(page.get_by_role("button", name="返回原活动")).to_be_visible()
    page.get_by_role("button", name="返回原活动").click()
    expect(page.locator(".rev-checks")).to_contain_text("已转新版")
    page.reload()
    expect(page.locator(".rev-checks")).to_contain_text("已转新版")
    expect(page.locator(".rev-checks")).to_contain_text("2 / 2")
    expect(page.locator(".rev-checks")).to_contain_text("0 / 1")
    assert page.url.endswith(cid) and not latest["revoked_at"]
    assert (
        latest["received"] == 2 and latest["required"] == 3 and not latest["shortfall"]
    )
    assert (
        queue()["shortfall"] == 0
        and queue()["submitted"] == 2
        and queue()["pending"] == 1
    )
    assert len(cards()) == 1 and current(manager, new_id)["received"] == 0
    with connect(path) as db:
        receipts = {
            r[0]
            for r in db.execute(
                "SELECT receipt FROM rev_packets WHERE tenant='jc' AND status='submitted'"
            )
        }
        assert receipts == {first, second}
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reassign'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.reissue_item'"
            ).fetchone()[0]
            == 1
        )
    fits(page)
    dest = DEST / f"round27-split-{MODE}-{width}"
    DEST.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=dest.with_suffix(".png"), full_page=True, animations="disabled"
    )
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                original=cid,
                successor=new_id,
                old_invitation_inactive=True,
                retained="MC-01",
                changed="MC-02",
                revision=2,
                posts=len(writes),
                sealed=len(receipts),
                work=queue(),
                real_messages=0,
                refreshed=True,
            ),
            indent=2,
        )
    )
    page.get_by_role("button", name="查看这题的新版").click()
    expect(page.locator(".rev-checks")).to_contain_text("v2")
    assert page.url.endswith(new_id)
