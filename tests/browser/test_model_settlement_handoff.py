"""Settlement is final only when the exact ledger row and usage agree."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_model_handoff import DEST, MODE, ledger
from tests.browser.test_model_reentry_handoff import prepare
from tests.test_model_recovery_closure import API


def reserve(page, fdg_url):
    go(page, fdg_url, "models", "当前资源")
    with page.expect_response("**/models/reserve") as reserved:
        prepare(page, "reserve", "local-rules", "").click()
    rid = reserved.value.json()["reservation"]
    expect(page.locator(".cap-ledger tbody")).to_contain_text(rid)
    page.get_by_label("实际用量").fill("2")
    # Keep interception active after a one-shot acknowledgement. The exact
    # ledger row must still be read from the server unless a test overrides it.
    page.route(fdg_url + API + "?reservation=" + rid, lambda route: route.fallback())
    return rid


def capture(page, width, stage, **facts):
    DEST.mkdir(exist_ok=True, parents=True)
    path = DEST / f"round30-model-{MODE}-{stage}-{width}"
    fits(page)
    page.screenshot(
        path=path.with_suffix(".png"), full_page=True, animations="disabled"
    )
    path.with_suffix(".json").write_text(json.dumps(facts, indent=2))


@pytest.mark.parametrize("width", [390, 1440])
def test_model_settlement_success_requires_matching_persisted_usage(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    rid = reserve(page, fdg_url)
    # A stale generic acknowledgement for another desk must prove nothing.
    page.route(
        "**/models/settle",
        lambda route: route.fulfill(json={"status": "settled", "duplicate": False}),
        times=1,
    )
    lookup = fdg_url + API + "?reservation=" + rid
    with page.expect_response(lookup) as readback, page.expect_response(
        "**/models/settle"
    ) as sent:
        button(page, "结算").click()
    assert sent.value.ok and sent.value.request.post_data_json["reservation"] == rid
    assert readback.value.ok and readback.value.request.method == "GET"
    row = readback.value.json()["ledger"][0]
    assert row["id"] == rid and row["actual"] is None
    expect(page.locator(".cap-ledger tbody")).to_contain_text("待结算")
    assert ledger(tmp_path)[0]["actual"] is None
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0, timeout=600)
    expect(page.locator("[data-cap-errors]")).to_contain_text("仍未结算")
    expect(page.get_by_label("实际用量")).to_have_value("2")
    capture(page, width, "unwritten", reservation=rid, ack=200, persisted=False)
    button(page, "结算").click()
    expect(page.locator(".cap-ledger tbody")).to_contain_text("已结算")
    assert ledger(tmp_path)[0]["actual"] == 2


@pytest.mark.parametrize("width", [390, 1440])
def test_model_settlement_lost_acknowledgement_recovers_read_only(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    rid = reserve(page, fdg_url)
    writes, reads = [], []

    def lose_ack(route):
        writes.append(route.request.post_data_json)
        assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "合成回执中断"})

    def verify(route):
        response = route.fetch()
        row = response.json()["ledger"][0]
        assert response.ok and row["id"] == rid and row["actual"] == 2
        reads.append(route.request.method)
        if len(reads) == 1:
            route.fulfill(status=503, json={"detail": "合成回查中断"})
        elif len(reads) == 2:
            route.fulfill(response=response, json={"ledger": [dict(row, id="other")]})
        else:
            route.fulfill(response=response)

    page.route("**/models/settle", lose_ack)
    page.route(fdg_url + API + "?reservation=" + rid, verify)
    with page.expect_response("**/models/settle") as sent:
        button(page, "结算").click()
    assert sent.value.status == 503 and ledger(tmp_path)[0]["actual"] == 2
    check = button(page, "核对结算结果")
    expect(check).to_be_visible(timeout=2500)
    expect(page.get_by_label("实际用量")).to_be_disabled()
    expect(button(page, "结算")).to_have_count(0)
    check.click()
    expect(check).to_be_enabled()
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0, timeout=600)
    expect(page.locator("[data-cap-errors]")).to_contain_text("无法核对")
    expect(page.locator(".cap-ledger tbody")).to_contain_text("待核对")
    expect(page.get_by_text("请按实际用量结算", exact=False)).to_have_count(
        0, timeout=300
    )
    capture(page, width, "unknown", reservation=rid, writes=len(writes), reads=reads)
    check.click()
    expect(page.locator(".cap-ledger tbody")).to_contain_text("已结算")
    page.reload()
    expect(page.locator(".cap-ledger tbody")).to_contain_text(rid)
    expect(page.locator(".cap-ledger tbody")).to_contain_text("已结算")
    assert writes == [{"reservation": rid, "actual": "2"}] and reads == ["GET"] * 3
    with connect(tmp_path / "browser.sqlite3") as db:
        events = [
            tuple(row)
            for row in db.execute(
                "SELECT actor, action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ]
    assert events == [("fde", "model.reserve"), ("fde", "model.settle")]
    go(page, fdg_url, "models", "当前资源")
    expect(page.locator(".cap-plan")).to_contain_text("已预留 0")
    expect(page.locator(".cap-plan")).to_contain_text("已使用 2")
    capture(
        page,
        width,
        "recovered",
        reservation=rid,
        writes=len(writes),
        reads=reads,
        events=events,
        held=0,
        spent=2,
        tenant="jc",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_model_settlement_rechecks_current_authority_after_write(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    rid = reserve(page, fdg_url)
    writes = []

    def change_role(role):
        with connect(tmp_path / "browser.sqlite3", write=True) as db:
            assert (
                db.execute(
                    "UPDATE memberships SET role=? WHERE tenant='jc' AND user_id='fde'",
                    (role,),
                ).rowcount
                == 1
            )

    def withdraw(route):
        writes.append(route.request.post_data_json)
        receipt = route.fetch()
        assert receipt.ok
        change_role("fde_summary")
        route.fulfill(response=receipt)

    page.route("**/models/settle", withdraw)
    with page.expect_response(
        fdg_url + API + "?reservation=" + rid, timeout=3000
    ) as read:
        button(page, "结算").click()
    assert read.value.status == 401 and rid not in read.value.text()
    expect(page.get_by_label("账号", exact=True)).to_be_visible()
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0, timeout=600)
    change_role("fde")
    restored = logged_page(width=width)
    go(restored, fdg_url, "models/ledger/entry/" + rid, "预留与结算")
    expect(restored.locator("tbody")).to_contain_text("已结算")
    assert len(writes) == 1 and ledger(tmp_path)[0]["actual"] == 2
    capture(
        restored, width, "restored", reservation=rid, denied=401, writes=len(writes)
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_model_settlement_another_desk_recorded_different_usage(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    rid = reserve(page, fdg_url)
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "models/ledger", "预留与结算")
    admin.get_by_label("实际用量").fill("1")
    with admin.expect_response("**/models/settle") as settled:
        button(admin, "结算").click()
    expect(admin.locator("tbody")).to_contain_text("已结算")
    assert settled.value.ok and ledger(tmp_path)[0]["actual"] == 1

    # A delayed acknowledgement is for the right ID but for a different amount.
    ack = settled.value.json()
    page.route("**/models/settle", lambda route: route.fulfill(json=ack), times=1)
    with page.expect_response("**/models/settle") as sent:
        button(page, "结算").click()
    assert sent.value.request.post_data_json["actual"] == "2"
    expect(page.locator("[data-cap-errors]")).to_contain_text("其他用量")
    expect(page.get_by_text("结算完成", exact=False)).to_have_count(0, timeout=600)
    expect(button(page, "结算")).to_have_count(0)
    expect(page.get_by_text("请按实际用量结算", exact=False)).to_have_count(
        0, timeout=300
    )
    capture(page, width, "different", reservation=rid, entered=2, recorded=1)
    page.get_by_role("link", name="查看这笔台账", exact=True).click()
    expect(page.locator("tbody")).to_contain_text("已结算")
    expect(page.locator("tbody")).to_contain_text(rid)
    expect(page.locator("tbody td").nth(4)).to_have_text("1")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            row["actor"]
            for row in db.execute(
                "SELECT actor FROM events WHERE tenant='jc' AND resource=? AND action='model.settle'",
                (rid,),
            )
        ] == ["admin"]
