"""Submission recovery must outlive the invitation, never its editing permission."""

import importlib
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch

mock = importlib.import_module("manual.intent-audit.probe_feishu_depth")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def record(page, width, stage, **facts):
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    base = OUT / f"round27-invite-{MODE}-{stage}-{width}"
    page.screenshot(
        path=base.with_suffix(".png"), animations="disabled", full_page=True
    )
    base.with_suffix(".json").write_text(
        json.dumps(
            dict(tenant="jc", width=width, **facts), ensure_ascii=False, indent=2
        )
    )


def deadline(db_path, campaign, seconds):
    stamp = datetime.now(UTC) + timedelta(seconds=seconds)
    with connect(db_path, write=True) as db:
        assert (
            db.execute(
                "UPDATE rev_campaigns SET expires_at=? WHERE tenant='jc' AND id=?",
                (stamp.isoformat(), campaign["id"]),
            ).rowcount
            == 1
        )


def prepare(logged_page, fdg_url, tmp_path, width):
    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    path = tmp_path / "browser.sqlite3"
    deadline(path, campaign, 120)

    def read(url):
        response = fde.request.get(fdg_url + url, headers={"X-Tenant": "jc"})
        return httpx.Response(response.status, content=response.body())

    bridge = SimpleNamespace(get=read)
    cards, state = mock.prepare(bridge, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and len(cards) == 2
    expert = logged_page(campaign["packets"][0]["expert"], width=width)
    expert.clock.install()
    expert.reload()
    return fde, expert, campaign, path, bridge, cards


def expired(bridge, cards, campaign, received):
    assert mock.prepare(bridge, mock.CHANNEL, mock.MEMBERS) == ([], "ready")

    def unexpected(request):
        pytest.fail("An expired invitation reached the mock receiver")

    for card in cards:
        assert (
            mock.mock_attempt(
                bridge,
                mock.CHANNEL,
                mock.MEMBERS,
                card,
                httpx.MockTransport(unexpected),
            )
            == "inactive"
        )
    (current,) = mock.current(bridge)
    assert current["id"] == campaign["id"] and current["received"] == received
    assert [p["status"] for p in current["packets"]] == [
        "submitted" if received else "expired",
        "expired",
    ]
    assert all("token" not in p for p in current["packets"])
    board = bridge.get("/api/dashboard").json()["review_work"]
    assert board["pending"] == board["shortfall"] == 0
    assert board["submitted"] == received


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("surface", [False, True])
def test_deadline_after_committed_seal_keeps_only_receipt_recovery(
    logged_page, fdg_url, tmp_path, width, surface
):
    fde, page, campaign, path, bridge, cards = prepare(
        logged_page, fdg_url, tmp_path, width
    )
    claim(page)
    fill(page, "周六")
    page.locator("[data-next]").click()
    if surface:
        page.locator("[data-inspect-surface]").click()
        page.locator('[data-bound="field0"]').fill("周日")
    receipts, checks = [], []

    def lost(route):
        result = route.fetch()
        assert result.ok
        data = result.json()
        receipts.append((data["receipt"] if surface else data)["receipt"])
        route.fulfill(status=503, json={"detail": "合成写后中断"})

    def lookup(route):
        checks.append(route.request.post_data_json)
        if len(checks) <= 2:
            route.fulfill(status=503, json={"detail": "合成核对中断"})
        else:
            route.continue_()

    page.route("**/surface/actions" if surface else "**/submit", lost)
    page.route("**/receipt-check", lookup)
    page.locator("[data-seal-surface]" if surface else "[data-final]").click()
    expect(page.locator(".rev-error")).to_contain_text("核对封存结果")
    assert len(receipts) == len(checks) == 1
    deadline(path, campaign, -1)
    page.clock.fast_forward(125000)
    expect(
        page.locator("[data-answer],[data-bound],[data-edit],.rev-result,.rev-quote")
    ).to_have_count(0)
    expired(bridge, cards, campaign, 1)
    retry = page.get_by_role("button", name="核对封存结果", exact=True)
    expect(retry).to_be_visible(timeout=1600)
    with page.expect_response("**/receipt-check") as offline:
        retry.click()
    assert offline.value.status == 503
    expect(page.locator(".rev-receipt")).to_have_count(0)
    expect(page.locator(".rev-error")).to_contain_text("核对封存结果")
    with page.expect_response("**/receipt-check") as checked:
        retry.click()
    assert checked.value.json()["submission"] == "matched"
    assert checks == checks[:1] * 3 and len(receipts) == 1
    expect(page.locator(".rev-receipt code")).to_have_text(receipts[0])
    expect(page.get_by_text("答卷已封存", exact=True)).to_be_visible()
    page.reload()
    expect(page.locator(".rev-receipt code")).to_have_text(receipts[0])
    page.locator("[data-back]").click()
    expect(page.get_by_role("button", name="查看回执")).to_be_visible()
    page.locator("[data-open]").click()
    expect(page.locator(".rev-receipt code")).to_have_text(receipts[0])
    fde.reload()
    expect(fde.locator(".rev-checks")).to_contain_text("1 / 2")
    with connect(path) as db:
        (row,) = db.execute(
            """SELECT p.receipt,x.answer FROM rev_packets p JOIN rev_slots x
            ON x.tenant=p.tenant AND x.packet=p.id WHERE p.tenant='jc' AND p.campaign=? AND p.status='submitted'""",
            (campaign["id"],),
        ).fetchall()
        assert row[0] == receipts[0] and json.loads(row[1])["expected"]["日期"] == (
            "周日" if surface else "周六"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='reviews.submit'"
            ).fetchone()[0]
            == 1
        )
    record(
        page,
        width,
        "surface" if surface else "plain",
        campaign=campaign["id"],
        expert=campaign["packets"][0]["expert"],
        receipt=receipts[0],
        receipt_checks=len(checks),
        sealed=len(receipts),
        before=len(cards),
        after=0,
        real_messages=0,
        refreshed=True,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_expired_old_link_can_return_without_claim_or_resubmission(
    logged_page, fdg_url, tmp_path, width
):
    _, page, campaign, path, bridge, cards = prepare(
        logged_page, fdg_url, tmp_path, width
    )
    claim(page)
    fill(page, "周六")
    expect(page.locator("[data-status]")).to_have_text("草稿已保存")
    writes = []
    page.on(
        "request",
        lambda req: (
            writes.append(req.method)
            if "/invite/" in req.url and req.method != "GET"
            else None
        ),
    )
    deadline(path, campaign, -1)
    page.clock.fast_forward(125000)
    expect(page.get_by_text("此答卷已停止访问", exact=True)).to_be_visible()
    expired(bridge, cards, campaign, 0)
    with page.expect_response("**/reviews/locate") as result:
        page.reload()
    assert result.value.status == 404
    expect(page.get_by_text("暂时无法打开此页", exact=True)).to_be_visible()
    expect(
        page.locator("[data-answer],[data-claim],.rev-quote,.rev-receipt")
    ).to_have_count(0)
    back = page.get_by_role("button", name="返回我的问卷")
    expect(back).to_be_visible(timeout=1600)
    back.click()
    expect(page.get_by_role("button", name="已截止")).to_be_disabled()
    expect(page.locator(".rev-task")).not_to_contain_text("请及时完成")
    assert not writes
    record(
        page,
        width,
        "expired",
        campaign=campaign["id"],
        before=len(cards),
        after=0,
        real_messages=0,
        writes=writes,
        locator_status=result.value.status,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_expired_reminder_is_not_an_actionable_task(
    logged_page, fdg_url, tmp_path, width
):
    fde, page, campaign, path, bridge, cards = prepare(
        logged_page, fdg_url, tmp_path, width
    )
    with fde.expect_response("**/campaigns/*/actions") as reminder:
        fde.locator("[data-remind]").click()
    assert reminder.value.json()["count"] == 2
    page.reload()
    task = page.locator(".rev-task")
    expect(task).to_contain_text("请及时完成")
    expect(page.get_by_role("button", name="领取问卷")).to_be_enabled()
    deadline(path, campaign, -1)
    expired(bridge, cards, campaign, 0)
    page.reload()
    expect(page.get_by_role("button", name="已截止")).to_be_disabled()
    expect(task).not_to_contain_text("请及时完成", timeout=1500)
    record(
        page,
        width,
        "reminded",
        campaign=campaign["id"],
        before=len(cards),
        after=0,
        real_messages=0,
        reminded=2,
        refreshed=True,
    )


@pytest.mark.parametrize("other_device", [False, True])
def test_expired_unwritten_seal_never_claims_another_devices_receipt(
    logged_page, fdg_url, tmp_path, other_device
):
    width = 390
    _, page, campaign, path, bridge, cards = prepare(
        logged_page, fdg_url, tmp_path, width
    )
    attempts = []

    def timeout(request):
        attempts.append(json.loads(request.content)["uuid"])
        raise httpx.ReadTimeout("mock accepted then timed out", request=request)

    assert (
        mock.mock_attempt(
            bridge, mock.CHANNEL, mock.MEMBERS, cards[0], httpx.MockTransport(timeout)
        )
        == "unknown"
    )
    assert attempts == [cards[0]["uuid"]]
    claim(page)
    fill(page, "周六")
    page.locator("[data-next]").click()
    page.locator("[data-inspect-surface]").click()
    page.locator('[data-bound="field0"]').fill("周日")
    requests = []

    def no_write(route):
        requests.append(route.request.post_data_json)
        route.fulfill(status=503, json={"detail": "合成写前中断"})

    page.route("**/surface/actions", no_write)
    page.route(
        "**/receipt-check",
        lambda route: route.fulfill(status=503, json={"detail": "合成读中断"}),
        times=1,
    )
    page.locator("[data-seal-surface]").click()
    expect(page.locator(".rev-error")).to_contain_text("核对封存结果")
    code = None
    if other_device:
        peer = logged_page(campaign["packets"][0]["expert"])
        peer.locator("[data-open]").click()
        expect(peer.locator("[data-answer='0']")).to_have_value("周六")
        peer.locator("[data-next]").click()
        peer.locator("[data-final]").click()
        code = peer.locator(".rev-receipt code").inner_text()
    # Keep the status poll offline across expiry, so the receipt endpoint
    # itself must reject a missing write or identify a competing device.
    status_reads = []

    def offline(route):
        status_reads.append(503)
        route.fulfill(status=503, json={"detail": "模拟到期时离线"})

    page.route("**/invite/*/status", offline)
    deadline(path, campaign, -1)
    with page.expect_response("**/invite/*/status") as response:
        page.clock.fast_forward(125000)
    assert response.value.status == 503 and status_reads
    expired(bridge, cards, campaign, int(other_device))
    with page.expect_response("**/receipt-check") as result:
        page.get_by_role("button", name="核对封存结果", exact=True).click()
    assert result.value.request.post_data_json == requests[0] and len(requests) == 1
    if other_device:
        assert result.value.json()["submission"] == "other"
        expect(page.locator(".rev-receipt code")).to_have_text(code)
        expect(page.locator("body")).to_contain_text("本页答案未被采用")
    else:
        assert result.value.status == 404
        expect(page.get_by_text("此答卷已停止访问", exact=True)).to_be_visible()
        expect(page.locator(".rev-receipt")).to_have_count(0)
    expect(
        page.locator("[data-bound],[data-edit],[data-final],[data-claim],.rev-quote")
    ).to_have_count(0)
    expect(page.get_by_text("答卷已封存", exact=True)).to_have_count(0)
    with connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM events WHERE action='reviews.submit'"
        ).fetchone()[0] == int(other_device)
    record(
        page,
        width,
        "other" if other_device else "missing",
        campaign=campaign["id"],
        receipt=code,
        adopted=False,
        lookup=result.value.status,
        attempts=len(requests),
        mock_timeouts=len(attempts),
        real_messages=0,
    )
