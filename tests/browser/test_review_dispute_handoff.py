"""The reminder queue can empty before a disputed business question is resolved."""

import importlib
import json
from types import SimpleNamespace

import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, seal
from tests.browser.test_review_draft_handoff import dispatch, record

mock = importlib.import_module("manual.intent-audit.probe_feishu_depth")


@pytest.mark.parametrize("width", [390, 1440])
def test_surface_loss_and_independent_answer_leave_dispute_open_after_collection(
    logged_page, fdg_url, tmp_path, width
):
    fde, first, campaign = dispatch(logged_page, fdg_url, width)
    path = tmp_path / "browser.sqlite3"
    item = campaign["items"][0]
    assert item["sample"] == "MC-01" and item["revision"] == 1
    with connect(path) as db:
        original = db.execute(
            "SELECT count(*) FROM gold WHERE tenant='jc' AND sample_id='MC-01'"
        ).fetchone()[0]

    def read(url):
        response = fde.request.get(fdg_url + url, headers={"X-Tenant": "jc"})
        return httpx.Response(response.status, content=response.body())

    bridge = SimpleNamespace(get=read)
    snapshots = []

    def reconcile(pending, submitted, conflicts):
        cards, state = mock.prepare(bridge, mock.CHANNEL, mock.MEMBERS)
        assert state == "ready" and len(cards) == pending
        (now,) = mock.current(bridge)
        assert now["id"] == campaign["id"] and now["received"] == submitted
        assert now["effective_packets"] == 2 and now["shortfall"] == 0
        board = read("/api/dashboard").json()["review_work"]
        assert board["focus"] == campaign["id"]
        assert (board["pending"], board["submitted"], board["conflicts"]) == (
            pending,
            submitted,
            conflicts,
        )
        snapshots.append(
            dict(
                pending=pending,
                submitted=submitted,
                conflicts=conflicts,
                cards=len(cards),
            )
        )
        return cards

    cards = reconcile(2, 0, 0)
    fill(first, "周六")
    reason = "甲独立核查，保持时刻。"
    first.locator("[data-reason]").fill(reason)
    first.locator("[data-next]").click()
    first.locator("[data-inspect-surface]").click()
    first.locator('[data-bound="field0"]').fill("周日")
    commits = []

    def lose(route):
        reply = route.fetch()
        assert reply.ok
        commits.append(reply.json()["receipt"]["receipt"])
        route.abort("failed")

    first.route("**/surface/actions", lose)
    first.route(
        "**/receipt-check",
        lambda route: route.fulfill(status=503, json={"detail": "合成核对中断"}),
        times=1,
    )
    button = first.locator("[data-seal-surface]")
    button.click()
    expect(first.locator(".rev-error")).to_contain_text("核对封存结果")
    expect(first.locator(".rev-receipt")).to_have_count(0)
    remaining = reconcile(1, 1, 0)
    assert (
        remaining[0]["receive_id"]
        == mock.MEMBERS[(*mock.CHANNEL, campaign["packets"][1]["expert"])]
    )
    (retired,) = [c for c in cards if c not in remaining]

    def unexpected(request):
        pytest.fail("The sealed packet must never reach even the simulated transport")

    assert (
        mock.mock_attempt(
            bridge, mock.CHANNEL, mock.MEMBERS, retired, httpx.MockTransport(unexpected)
        )
        == "inactive"
    )
    with first.expect_response("**/receipt-check") as verified:
        button.click()
    assert verified.value.json()["submission"] == "matched" and len(commits) == 1
    expect(first.locator(".rev-receipt code")).to_have_text(commits[0])
    second = logged_page(campaign["packets"][1]["expert"], width=width)
    blind = claim(second)
    for hidden in (reason, commits[0], "周日"):
        assert hidden not in json.dumps(blind, ensure_ascii=False)
    fill(second, "周六")
    seal(second)
    second_code = second.locator(".rev-receipt code").inner_text()
    assert second_code != commits[0]
    fde.reload()
    expect(fde.locator(".rev-checks")).to_contain_text("2 / 2")
    expect(fde.locator(".rev-checks")).to_contain_text("待仲裁")
    expect(fde.locator(".rev-area")).not_to_contain_text(reason)
    assert not reconcile(0, 2, 1)
    arbiter = logged_page("arbiter", width=width)
    with arbiter.expect_response("**/reviews/items/*") as disputed:
        arbiter.locator("[data-open]").click()
    detail = disputed.value.json()
    assert (
        detail["id"] == item["id"]
        and detail["state"] == "disputed"
        and "answers" not in detail
    )
    assert reason not in json.dumps(detail, ensure_ascii=False)
    expect(arbiter.locator("[data-confirm]")).to_be_visible()
    expect(arbiter.locator(".rev-result")).to_have_count(0)
    with connect(path) as db:
        rows = db.execute(
            """SELECT p.expert,p.revision,p.receipt,x.answer,p.updated_at FROM rev_packets p
             JOIN rev_slots x ON x.tenant=p.tenant AND x.packet=p.id WHERE p.tenant='jc' AND p.campaign=?
             AND x.item=? AND p.status='submitted' ORDER BY p.rowid""",
            (campaign["id"], item["id"]),
        ).fetchall()
        assert [r[2] for r in rows] == [commits[0], second_code]
        assert [json.loads(r[3])["expected"]["日期"] for r in rows] == ["周日", "周六"]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='reviews.submit'"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE tenant='jc' AND sample_id='MC-01'"
            ).fetchone()[0]
            == original
        )
    record(
        fde,
        "dispute",
        width,
        dict(
            tenant="jc",
            campaign=campaign["id"],
            item=item["id"],
            sample=item["sample"],
            revision=item["revision"],
            progress=snapshots,
            answers=[
                dict(
                    expert=r[0],
                    revision=r[1],
                    date=json.loads(r[3])["expected"]["日期"],
                    at=r[4],
                )
                for r in rows
            ],
            surface_writes=len(commits),
            state=detail["state"],
            new_gold=0,
            old_card="inactive",
        ),
    )
