"""Reconcile a real 409 from another desk against the original reservation."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_model_handoff import DEST, MODE, ledger
from tests.browser.test_model_settlement_handoff import API, reserve


def other_desk(logged_page, fdg_url, tmp_path, width):
    page = logged_page(width=width)
    rid = reserve(page, fdg_url)
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "models/ledger", "预留与结算")
    admin.get_by_label("实际用量").fill("1")
    with admin.expect_response("**/models/settle") as settled:
        button(admin, "结算").click()
    expect(admin.locator("tbody")).to_contain_text("已结算")
    assert settled.value.status == 200 and ledger(tmp_path)[0]["actual"] == 1
    return page, rid


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("interrupted", [False, True])
def test_model_conflict_reconciles_without_reposting(
    logged_page, fdg_url, tmp_path, width, interrupted
):
    page, rid = other_desk(logged_page, fdg_url, tmp_path, width)
    exact = fdg_url + API + "?reservation=" + rid
    writes, reads = [], []

    def track(response):
        if response.url == exact:
            reads.append(response.status)
        if response.url.endswith("/models/settle"):
            writes.append(response.request.post_data_json)

    def delayed_read(route):
        # Leave interception in place during the immediate follow-up session check.
        if len(reads) >= 2:
            route.continue_()
            return
        if not reads:
            route.fulfill(status=503, json={"detail": "合成回查中断"})
            return
        response = route.fetch()
        (row,) = response.json()["ledger"]
        assert row["id"] == rid and row["actual"] == 1
        stale = dict(
            row, status="reserved", actual=None, completed_at=None, can_settle=True
        )
        # Keep the reader binding, but let Playwright set the new JSON length.
        route.fulfill(
            status=200,
            headers={"x-fdg-view": response.headers["x-fdg-view"]},
            json={"ledger": [stale]},
        )

    page.on("response", track)
    if interrupted:
        page.route(exact, delayed_read)

    # Both writes reach the server. Only interrupted or stale reads are simulated.
    with page.expect_response("**/models/settle") as sent:
        button(page, "结算").click()
    assert sent.value.status == 409
    alert = page.locator("[data-cap-errors]")
    if interrupted:
        for expected_reads in ([503], [503, 200]):
            expect(alert).to_contain_text("无法核对")
            expect(page.locator("tbody .badge")).to_have_text("待核对")
            expect(page.get_by_label("实际用量")).to_be_disabled()
            expect(button(page, "结算")).to_have_count(0)
            assert reads == expected_reads
            button(page, "核对结算结果").click()

    expect(alert).to_contain_text("其他用量")
    expect(alert).to_be_in_viewport()
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0)
    expect(page.locator("tbody .badge")).to_have_text("用量不同")
    expect(page.locator("tbody td").nth(4)).to_have_text("1")
    expect(page.locator("tbody")).to_contain_text("本次填写 2")
    expect(button(page, "结算")).to_have_count(0)
    expect(button(page, "核对结算结果")).to_have_count(0)
    assert reads == ([503, 200, 200] if interrupted else [200])
    link = page.get_by_role("link", name="查看这笔台账", exact=True)
    expect(link).to_have_attribute("href", "#models/ledger/entry/" + rid)
    fits(page)
    if not interrupted:
        DEST.mkdir(parents=True, exist_ok=True)
        page.screenshot(
            path=DEST / f"model-conflict-{MODE}-{width}.png",
            full_page=True,
            animations="disabled",
        )
    link.press("Enter")
    for reload_page in (False, True):
        if reload_page:
            page.reload()
        expect(page.locator("tbody")).to_contain_text(rid)
        expect(page.locator("tbody .badge")).to_have_text("已结算")
        expect(page.locator("tbody td").nth(4)).to_have_text("1")
        expect(button(page, "结算")).to_have_count(0)
    assert writes == [{"reservation": rid, "actual": "2"}]
    assert ledger(tmp_path)[0]["actual"] == 1
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT actor FROM events WHERE tenant='jc' AND resource=? AND action='model.settle'",
                (rid,),
            )
        ] == ["admin"]


@pytest.mark.parametrize("code", [403, 422])
def test_model_rejected_input_does_not_claim_settlement(
    logged_page, fdg_url, tmp_path, code
):
    page = logged_page()
    rid = reserve(page, fdg_url)
    reads = []

    def track(request):
        if request.url == fdg_url + API + "?reservation=" + rid:
            reads.append(request.method)

    page.on("request", track)
    page.route(
        "**/models/settle",
        lambda route: route.fulfill(status=code, json={"detail": "合成拒绝"}),
        times=1,
    )
    with page.expect_response("**/models/settle") as response:
        button(page, "结算").click()
    assert response.value.status == code
    expect(page.locator("[data-cap-errors]")).to_contain_text("合成拒绝")
    expect(page.locator("tbody .badge")).to_have_text("待结算")
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0)
    expect(button(page, "核对结算结果")).to_have_count(0)
    expect(page.get_by_label("实际用量")).to_have_value("2")
    assert reads == [] and ledger(tmp_path)[0]["actual"] is None


@pytest.mark.parametrize("width", [390, 1440])
def test_model_pending_acknowledgement_and_both_reads_are_visible(
    logged_page, fdg_url, tmp_path, width
):
    page, rid = other_desk(logged_page, fdg_url, tmp_path, width)
    row = page.locator("tbody tr").filter(has_text=rid)
    exact = fdg_url + API + "?reservation=" + rid
    reader = fdg_url + "/api/session"
    held = []
    sent = []

    def defer(route):
        sent.append(route.request.method)
        held.append(route)

    def state():
        fits(page)
        expect(row.get_by_label("实际用量")).to_be_disabled()
        expect(row.get_by_role("button")).to_be_disabled()
        expect(row.locator("[data-actual]")).to_have_text("—")
        expect(page.get_by_text("结算完成", exact=False)).to_have_count(0)
        return row.locator(".badge").inner_text(), row.get_by_role(
            "button"
        ).inner_text()

    page.route("**/models/settle", defer)
    page.route(exact, defer)
    page.route(reader, defer)
    with page.expect_request("**/models/settle"):
        button(page, "结算").click()
    posting = state()
    assert held[0].request.post_data_json == {"reservation": rid, "actual": "2"}
    with page.expect_request(exact):
        held[0].fulfill(status=200, json={"status": "settled", "duplicate": False})
    reading = state()
    with page.expect_request(reader):
        held[1].continue_()
    checking = state()
    held[2].continue_()
    expect(page.locator("[data-cap-errors]")).to_contain_text("其他用量")
    expect(row.locator(".badge")).to_have_text("用量不同")
    expect(row.locator("[data-actual]")).to_have_text("1")
    expect(row).to_contain_text("本次填写 2")
    assert sent == ["POST", "GET", "GET"]
    assert ledger(tmp_path)[0]["actual"] == 1
    assert (posting, reading, checking) == (
        ("提交中", "正在提交…"),
        ("核对中", "正在核对凭证…"),
        ("核对中", "正在核对权限…"),
    )
    expect(row.get_by_role("status")).to_contain_text("用量不同")
    link = row.get_by_role("link", name="查看这笔台账")
    assert link.bounding_box()["height"] >= 44
    fits(page)
