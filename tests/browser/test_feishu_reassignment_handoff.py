"""An old confirmation must never silently change the new expert's invitation."""

import importlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch, seal

mock = importlib.import_module("manual.intent-audit.probe_feishu_depth")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("action", ["move", "bulk"])
def test_confirmed_recipients_stay_bound_across_devices(
    logged_page, fdg_url, tmp_path, width, action
):
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    stem = f"round16-feishu-{mode}-{action}-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    stale = logged_page(width=width)
    stale.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(stale)
    old = campaign["packets"][0]
    peer = logged_page(width=1440 if width == 390 else 390)
    peer.goto(fdg_url + "/#reviews/progress/" + campaign["id"])

    def read(path):
        result = peer.request.get(fdg_url + path, headers={"X-Tenant": "jc"})
        return httpx.Response(result.status, content=result.body())

    fde = SimpleNamespace(get=read)
    cards, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and len(cards) == 2
    original = next(
        c
        for c in cards
        if c["receive_id"] == mock.MEMBERS[(*mock.CHANNEL, old["expert"])]
    )
    sent = []

    def endpoint(request):
        sent.append(json.loads(request.content)["uuid"])
        raise httpx.ReadTimeout(
            "synthetic timeout after acknowledgement", request=request
        )

    def attempt():
        return mock.mock_attempt(
            fde, mock.CHANNEL, mock.MEMBERS, original, httpx.MockTransport(endpoint)
        )

    assert attempt() == "unknown"
    if action == "move":
        stale.locator('[data-move="0"]').click()
        stale.locator(".rev-modal select").select_option("expert3")
        peer.locator('[data-withdraw="0"]').click()
    else:
        stale.locator("[data-revoke-all]").click()
        peer.locator('[data-move="0"]').click()
        peer.locator(".rev-modal select").select_option("expert3")
    with peer.expect_response("**/reviews/campaigns") as latest:
        peer.locator(".rev-modal [data-confirm]").click()
    (updated,) = latest.value.json()["items"]
    assert updated["packets"][0]["status"] == (
        "revoked" if action == "move" else "replaced"
    )
    assert attempt() == "inactive" and sent == [original["uuid"]]
    with stale.expect_response("**/actions") as conflict:
        stale.locator(".rev-modal [data-confirm]").click()
    assert conflict.value.status == 409, mock.current(fde)[0]["effective_packets"]
    expect(stale.locator(".rev-modal [role=alert]")).to_contain_text("指派已变化")
    assert mock.current(fde) == [updated]
    fits(stale)
    stale.screenshot(path=OUT / (stem + "-conflict.png"))
    stale.get_by_role("button", name="核对最新指派").click()
    expect(stale.locator(".rev-modal")).to_have_count(0)
    if action == "move":
        expect(stale.locator(".rev-delivery").first).to_contain_text("已撤回")
        stale.locator('[data-move="0"]').click()
        stale.locator(".rev-modal select").select_option("expert3")
        with stale.expect_response("**/reviews/campaigns"):
            stale.locator(".rev-modal [data-confirm]").click()
    expect(stale.locator(".rev-delivery").first).to_contain_text("已改派")
    cards, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and len(cards) == 2 and original not in cards
    assert "ou_fixture_3" in {c["receive_id"] for c in cards}
    expert = logged_page("expert3", width=width)
    assert claim(expert)["questions"][0]["draft"] == {}
    fill(expert, "周日")
    seal(expert)
    code = expert.locator(".rev-receipt code").inner_text()
    expert.reload()
    expect(expert.locator(".rev-receipt code")).to_have_text(code)
    stale.goto(fdg_url + "/#reviews/progress/" + campaign["id"])
    stale.reload()
    expect(stale.locator(".rev-checks")).to_contain_text("1 / 2")
    fits(stale)
    stale.screenshot(path=OUT / (stem + "-received.png"), full_page=True)
    (now,) = mock.current(fde)
    assert (
        now["received"] == 1
        and now["effective_packets"] == now["required"] == 2
        and now["shortfall"] == 0
    )
    (remaining,), state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert (
        state == "ready"
        and remaining in cards
        and remaining["receive_id"] != "ou_fixture_3"
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT expert,status,receipt FROM rev_packets WHERE tenant='jc' AND campaign=? ORDER BY rowid",
            (campaign["id"],),
        ).fetchall()
        assert [r[1] for r in rows] == ["replaced", "invited", "submitted"]
        assert rows[2][0] == "expert3" and rows[2][2] == code
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='reviews.reassign' AND resource=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 1
        )
    (OUT / (stem + ".json")).write_text(
        json.dumps(
            dict(
                tenant="jc",
                campaign=campaign["id"],
                expected=now["required"],
                chosen=now["effective_packets"],
                received=now["received"],
                states=[r[1] for r in rows],
                stale_status=conflict.value.status,
                mock_calls=len(sent),
                real_messages=0,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("phase", ["before", "after"])
def test_lost_reassignment_response_requires_a_read_before_another_write(
    logged_page, fdg_url, tmp_path, phase
):
    page = logged_page(width=390 if phase == "after" else 1440)
    page.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(page)
    calls = []

    def intercept(route):
        calls.append(route.request.post_data_json)
        if phase == "after":
            assert route.fetch().json() == {"count": 1}
        route.abort("failed")

    def confirm():
        page.locator('[data-move="0"]').click()
        page.locator(".rev-modal select").select_option("expert3")
        page.locator(".rev-modal [data-confirm]").click()

    page.route("**/actions", intercept, times=1)
    confirm()
    expect(page.locator(".rev-modal [role=alert]")).to_contain_text("指派结果还未核实")
    expect(page.locator(".rev-modal [data-confirm]")).to_have_count(0)
    assert len(calls) == 1
    page.route(
        "**/reviews/campaigns",
        lambda route: route.fulfill(status=503, json={"detail": "合成回读失败"}),
        times=1,
    )
    check = page.get_by_role("button", name="核对最新指派")
    check.click()
    expect(page.locator(".rev-modal [role=alert]")).to_contain_text("合成回读失败")
    check.click()
    expect(page.locator(".rev-modal")).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute(
            "SELECT count(*) FROM events WHERE tenant='jc' AND action='reviews.reassign' AND resource=?",
            (campaign["id"],),
        ).fetchone()[0] == int(phase == "after")
    if phase == "before":
        expect(page.locator(".rev-delivery").first).to_contain_text("待领取")
        confirm()
    expect(page.locator(".rev-delivery").first).to_contain_text("已改派")
    page.reload()
    expect(page.locator(".rev-delivery")).to_have_count(3)
    expect(page.locator("[data-link]")).to_have_count(2)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='reviews.reassign' AND resource=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_expert_inbox_reconciles_handoff_on_return(
    logged_page, fdg_url, tmp_path, width
):
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    stem = f"round42-expert-{mode}-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    owner = logged_page()
    owner.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(owner)
    previous = logged_page(campaign["packets"][0]["expert"], width=width)
    claim(previous)
    previous.goto(fdg_url + "/#tasks")
    expect(previous.locator("[data-open]")).to_have_text("继续作答")
    replacement = logged_page("expert3", width=width)
    expect(replacement.locator(".rev-empty")).to_be_visible()

    def read(path):
        result = owner.request.get(fdg_url + path, headers={"X-Tenant": "jc"})
        return httpx.Response(result.status, content=result.body())

    fde = SimpleNamespace(get=read)
    cards, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and len(cards) == 2
    owner.locator('[data-move="0"]').click()
    owner.locator(".rev-modal select").select_option("expert3")
    with owner.expect_response("**/reviews/campaigns") as change:
        owner.locator(".rev-modal [data-confirm]").click()
    (current,) = change.value.json()["items"]
    assert current["packets"][0]["status"] == "replaced"
    fresh, state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and len(fresh) == 2
    assert len([c for c in fresh if c not in cards]) == 1
    incoming = next(c for c in fresh if c not in cards)
    outgoing = next(c for c in cards if c not in fresh)
    assert incoming["receive_id"] == "ou_fixture_3"
    sent = []

    def accept(request):
        sent.append(json.loads(request.content)["uuid"])
        return httpx.Response(200, json={"code": 0, "data": {"message_id": "mock-42"}})

    def attempt(card):
        return mock.mock_attempt(
            fde, mock.CHANNEL, mock.MEMBERS, card, httpx.MockTransport(accept)
        )

    assert attempt(outgoing) == "inactive"
    assert attempt(incoming) == "accepted"
    assert mock.current(fde)[0]["received"] == 0

    previous.route(
        "**/reviews/tasks",
        lambda route: route.fulfill(status=503, json={"detail": "合成回读失败"}),
        times=1,
    )
    previous.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    replacement.evaluate("window.dispatchEvent(new Event('focus'))")
    try:
        expect(previous.locator("[data-open]")).to_have_count(0, timeout=1500)
        expect(previous.locator(".rev-task-list [role=alert]")).to_contain_text(
            "暂时无法核对任务"
        )
        expect(replacement.locator("[data-open]")).to_have_text("领取问卷")
        expect(replacement.locator(".rev-task-head")).to_contain_text("待作答 1 份")
    finally:
        for page, tag in [(previous, "previous"), (replacement, "replacement")]:
            fits(page)
            page.screenshot(path=OUT / f"{stem}-{tag}.png")
    retry = previous.get_by_role("button", name="重新读取任务")
    retry.focus()
    expect(retry).to_be_focused()
    assert retry.bounding_box()["height"] >= 44
    with previous.expect_response("**/reviews/tasks") as reread:
        retry.press("Enter")
    assert reread.value.json() == {"items": []}
    expect(previous.locator(".rev-empty")).to_be_visible()
    expect(previous.locator(".rev-task-head")).to_contain_text("待作答 0 份")
    assert claim(replacement)["questions"][0]["draft"] == {}
    fill(replacement, "周日")
    seal(replacement)
    receipt = replacement.locator(".rev-receipt code").inner_text()
    replacement.locator("[data-back]").click()
    expect(replacement.locator("[data-open]")).to_have_text("查看回执")
    expect(replacement.locator(".rev-task-head")).to_contain_text("待作答 0 份")
    replacement.screenshot(path=OUT / f"{stem}-sealed.png")
    replacement.reload()
    replacement.locator("[data-open]").click()
    expect(replacement.locator(".rev-receipt code")).to_have_text(receipt)
    (now,) = mock.current(fde)
    assert now["received"] == 1 and now["effective_packets"] == now["required"] == 2
    (waiting,), state = mock.prepare(fde, mock.CHANNEL, mock.MEMBERS)
    assert state == "ready" and waiting in cards and waiting in fresh
    assert attempt(incoming) == "inactive" and sent == [incoming["uuid"]]
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT expert,status,receipt FROM rev_packets WHERE tenant='jc' AND campaign=? ORDER BY rowid",
            (campaign["id"],),
        ).fetchall()
        assert [r[1] for r in rows] == ["replaced", "invited", "submitted"]
        assert rows[2][0] == "expert3" and rows[2][2] == receipt
    (OUT / f"{stem}.json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "campaign": campaign["id"],
                "received": now["received"],
                "required": now["required"],
                "states": [r[1] for r in rows],
                "reminder_counts": [len(cards), len(fresh), 1],
                "mock_calls": len(sent),
                "real_messages": 0,
            },
            indent=2,
        )
    )


def test_expert_inbox_ignores_late_read_after_reassignment(logged_page, fdg_url):
    owner = logged_page()
    owner.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(owner)
    previous = logged_page(campaign["packets"][0]["expert"], width=390)
    expect(previous.locator("[data-open]")).to_have_text("领取问卷")
    path = "**/reviews/tasks"
    held = []
    previous.route(path, lambda route: held.append(route), times=1)
    with previous.expect_request(path):
        previous.get_by_role("button", name="刷新任务").click()
    expect(previous.locator("[data-open]")).to_have_count(0)
    (route,) = held
    old = route.fetch()
    assert old.ok and old.json()["items"][0]["status"] == "invited"
    owner.locator('[data-move="0"]').click()
    owner.locator(".rev-modal select").select_option("expert3")
    with owner.expect_response("**/actions") as move:
        owner.locator(".rev-modal [data-confirm]").click()
    assert move.value.json() == {"count": 1}
    with previous.expect_response(path) as current:
        previous.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert current.value.json() == {"items": []}
    expect(previous.locator(".rev-empty")).to_be_visible()
    with previous.expect_event(
        "requestfinished", predicate=lambda r: r == route.request
    ):
        route.fulfill(response=old)
    previous.evaluate(
        "() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve)))"
    )
    expect(previous.locator(".rev-empty")).to_be_visible()
    expect(previous.locator("[data-open]")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_expert_inbox_timeout_recovers_after_version_change(
    logged_page, fdg_url, tmp_path, width
):
    from datetime import UTC, datetime, timedelta

    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    stem = f"round42-timeout-{mode}-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    owner = logged_page()
    owner.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(owner)
    expert = logged_page(campaign["packets"][0]["expert"], width=width)
    expect(expert.locator("[data-open]")).to_have_text("领取问卷")
    now = datetime.now(UTC)
    expert.clock.install(time=now)
    expert.clock.pause_at(now + timedelta(seconds=10))
    held = []
    path = "**/reviews/tasks"
    expert.route(path, lambda route: held.append(route), times=1)
    with expert.expect_request(path) as hung:
        expert.evaluate("window.dispatchEvent(new Event('focus'))")
    button = expert.locator("[data-read-tasks]")
    expect(button).to_be_disabled()
    assert hung.value.method == "GET" and len(held) == 1
    assert held[0].fetch().json()["items"][0]["status"] == "invited"
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    expert.clock.fast_forward(14_999)
    expect(button).to_be_disabled()
    expect(expert.locator("[data-open],.rev-empty")).to_have_count(0)
    expert.clock.fast_forward(1)
    try:
        expect(button).to_be_enabled(timeout=1500)
        expect(expert.locator(".rev-task-list [role=alert]")).to_contain_text("超时")
    finally:
        fits(expert)
        expert.screenshot(path=OUT / f"{stem}.png")
    expect(expert.locator("[data-open],.rev-empty")).to_have_count(0)
    expert.clock.resume()
    with expert.expect_response(path) as recovered:
        expert.get_by_role("button", name="重新读取任务").click()
    assert recovered.value.request.method == "GET"
    assert recovered.value.json() == {"items": []}
    expect(expert.locator(".rev-empty")).to_be_visible()
    expect(expert.locator("[data-open]")).to_have_count(0)
    expect(button).to_be_enabled()
    expert.reload()
    expect(expert.locator(".rev-empty")).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT status, receipt FROM rev_packets WHERE tenant='jc' AND campaign=?",
            (campaign["id"],),
        ).fetchall()
        assert len(rows) == 2 and all(r[0] == "invited" and not r[1] for r in rows)
