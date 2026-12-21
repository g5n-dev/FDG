"""Rescue an unaffected question when another manager refills one withdrawn slot."""

import json
from types import SimpleNamespace

import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_dashboard_review_handoff import DEST, MODE
from tests.browser.test_review_browser import launch, claim, fill, seal, fits
from tests.test_dashboard_review_closure import add_manager
from tests.test_feishu_slot_closure import cards, mock


@pytest.mark.parametrize("width", [390, 1440])
def test_two_managers_split_a_withdrawn_sheet(logged_page, fdg_url, tmp_path, width):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    DEST.mkdir(parents=True, exist_ok=True)
    stem = f"round30-review-{MODE}-{width}"
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews/select/new")
    page.locator("[data-clear]").click()
    for sid in ["MC-01", "MC-02"]:
        page.locator(".rev-case").filter(has_text=sid).locator("[name=sample]").check()
    for box in page.locator("[name=expert]").all()[2:]:
        box.uncheck()
    page.locator("#rev-title").fill("同版改派甲")
    original = launch(page)
    pair = next(i for i, p in enumerate(original["packets"]) if p["count"] == 2)
    page.locator(f'[data-withdraw="{pair}"]').click()
    with page.expect_response("**/reviews/campaigns"):
        page.locator(".rev-modal [data-confirm]").click()
    page.locator(f'[data-move="{pair}"]').click()
    page.locator(".rev-modal select").select_option("expert4")
    other = logged_page("second-fde", width=width)
    other.goto(fdg_url + "/#reviews/MC-02")
    other.locator("[name=expert]").first.wait_for()
    for box in other.locator("[name=expert]").all():
        box.set_checked(box.get_attribute("value") == "2")
    newer = launch(other)
    assert [p["expert"] for p in newer["packets"]] == ["expert3"]
    with page.expect_response("**/actions") as conflict:
        page.locator(".rev-modal [data-confirm]").click()
    assert conflict.value.status == 409
    page.get_by_role("button", name="核对最新指派").click()
    expect(page.locator(".rev-checks")).to_contain_text("同版已另发")
    expect(page.get_by_text("仍缺 1 份独立指派")).to_be_visible()
    expect(page.locator(".rev-campaign")).to_have_count(1)
    expect(page.get_by_text("指派状态已更新。", exact=True)).to_be_hidden()
    fits(page)
    page.screenshot(path=DEST / (stem + "-gap.png"), full_page=True)
    page.get_by_role("button", name="仅改派有效题").click()
    expect(page.locator(".rev-modal")).to_contain_text("仅改派 MC-01 v1")
    page.locator(".rev-modal select").select_option("expert4")
    with page.expect_response("**/actions") as moved:
        page.locator(".rev-modal [data-confirm]").click()
    assert moved.value.status == 200
    assert moved.value.request.post_data_json["retained_items"] == [
        original["items"][0]["id"]
    ]

    def manager(tab):
        def read(route):
            r = tab.request.get(fdg_url + route, headers={"X-Tenant": "jc"})
            return httpx.Response(r.status, content=r.body())

        return SimpleNamespace(get=read)

    first, second = manager(page), manager(other)
    planned, state = cards(first)
    (alternate,), state2 = cards(second)
    assert state == state2 == "ready" and len(planned) == 2
    target = next(c for c in planned if c["receive_id"] == "ou_fixture_4")
    assert alternate["receive_id"] == "ou_fixture_3" and alternate not in planned
    sent = []

    def accept(request):
        sent.append(json.loads(request.content)["uuid"])
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "om_local"}})

    def attempt():
        return mock.mock_attempt(
            first, mock.CHANNEL, mock.MEMBERS, target, httpx.MockTransport(accept)
        )

    assert attempt() == "accepted" and mock.current(first)[0]["received"] == 0
    expert = logged_page("expert4", width=width)
    expert.goto(fdg_url + "/#tasks")
    doc = claim(expert)
    assert len(doc["questions"]) == 1 and doc["questions"][0]["draft"] == {}
    fill(expert, "周日")
    seal(expert)
    receipt = expert.locator(".rev-receipt code").inner_text()
    expert.reload()
    expect(expert.locator(".rev-receipt code")).to_have_text(receipt)
    assert attempt() == "inactive" and sent == [target["uuid"]]
    page.reload()
    expect(page.locator(".rev-checks")).to_contain_text("1 / 2")
    expect(page.locator(".rev-checks")).to_contain_text("同版已另发")
    assert mock.current(first)[0]["shortfall"] == 0 and cards(second) == (
        [alternate],
        "ready",
    )
    queue = first.get("/api/dashboard").json()["review_work"]
    assert (queue["shortfall"], queue["pending"], queue["submitted"]) == (0, 1, 1)
    with connect(path) as db:
        slots = db.execute("""SELECT i.sample,i.revision,p.status,c.creator FROM rev_packets p
        JOIN rev_slots x ON p.tenant=x.tenant AND p.id=x.packet
        JOIN rev_items i ON x.tenant=i.tenant AND x.item=i.id
        JOIN rev_campaigns c ON i.tenant=c.tenant AND i.campaign=c.id
        WHERE p.tenant='jc' AND p.status IN ('invited','started','submitted')
        ORDER BY i.sample,p.status""").fetchall()
    assert [tuple(row) for row in slots] == [
        ("MC-01", 1, "invited", "fde"),
        ("MC-01", 1, "submitted", "fde"),
        ("MC-02", 1, "invited", "second-fde"),
    ]
    fits(page)
    page.screenshot(path=DEST / (stem + "-received.png"), full_page=True)
    (DEST / (stem + ".json")).write_text(
        json.dumps(
            dict(
                mode=MODE,
                width=width,
                conflict=409,
                receipt_reloaded=bool(receipt),
                slots=[list(row) for row in slots],
                mock_accepts=len(sent),
                shortfall=queue["shortfall"],
                pending=queue["pending"],
                submitted=queue["submitted"],
            )
        )
    )
