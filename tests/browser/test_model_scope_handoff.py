"""Model receipts must stay recoverable by the original desk after a scope change."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser import test_model_handoff as screens
from tests.browser.test_account_dual_handoff import no_signals
from tests.browser.test_audit_scope_handoff import change_scope, login_again
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_model_reentry_handoff import prepare
from tests.browser.test_workspace_session_handoff import desk
from tests.test_model_finish_closure import FRAGMENT, reply
from tests.test_model_partial_closure import partial_endpoint as local_endpoint

partial_endpoint = local_endpoint
PROMPT = "合成内容，不可承诺退款。"


def watch_receipt(page, rid):
    # A redirect must not hide even a transient display of the old receipt.
    page.evaluate(
        """rid => {
        window.renderedReceipt = false
        const observer = new MutationObserver(() => {
          if (document.body.textContent.includes(rid)) window.renderedReceipt = true
        })
        observer.observe(document.body, {subtree:true, childList:true, characterData:true})
        window.stopReceiptObserver = () => {
          observer.disconnect()
          return window.renderedReceipt
        }
    }""",
        rid,
    )


def pending_keys(page, operation):
    return page.evaluate(
        """operation => Object.keys(localStorage).filter(
          k => k.startsWith('fdg.model.') && k.endsWith('.'+operation)).length""",
        operation,
    )


@pytest.fixture
def trial(logged_page, fdg_url, monkeypatch, partial_endpoint, width):
    server = partial_endpoint
    monkeypatch.setattr(screens, "EP", server.url)
    server.reply = reply(finish_reason="length")
    admin = logged_page("admin", width=width)
    model = screens.setup(admin, fdg_url)
    admin.goto(fdg_url + "/#workspace")
    fde = logged_page(width=width)
    assert bool(fde.locator('script[src*="/_next/"]').count()) == (
        screens.MODE == "next"
    )
    return admin, fde, server, model


def hold_result(page, url, trigger):
    held = []

    def pause(route):
        if held:
            route.continue_()
            return
        held.append(route)
        page.evaluate("window.receiptHeld = true")

    page.route(url, pause)
    with page.expect_request(url):
        trigger()
    page.wait_for_function("() => window.receiptHeld === true")
    assert len(held) == 1
    route = held[0]
    response = route.fetch()
    assert response.ok
    return route, response


def reconcile(page, admin, base, tmp_path, result, server, width, stage):
    rid, operation = result["reservation"], result["operation_id"]
    assert pending_keys(page, operation) == 1
    with page.expect_response("**/models/receipt") as recovery:
        go(page, base, "models/try", "单次试判")
    assert recovery.value.request.post_data_json == {
        "kind": "inference",
        "operation_id": operation,
    }
    assert recovery.value.json()["reservation"] == rid
    panel = page.locator("[data-model-recovery]")
    expect(panel).to_contain_text(rid)
    expect(panel).to_contain_text("用量争议")
    assert FRAGMENT not in page.locator("body").inner_text()
    expect(page.locator("textarea")).not_to_have_value(PROMPT)
    panel.get_by_role("link", name="查看这笔台账").click()
    expect(page.locator("tbody")).to_contain_text(rid)
    expect(page.locator("tbody")).to_contain_text("管理员核实")
    assert pending_keys(page, operation) == 0
    go(admin, base, "models/ledger/open/0", "预留与结算")
    expect(admin.locator("tbody")).to_contain_text(rid)
    admin.get_by_label("回执用量", exact=True).fill("37")
    with admin.expect_response("**/models/settle") as confirmation:
        button(admin, "确认回执用量").click()
    assert confirmation.value.ok
    assert confirmation.value.request.post_data_json == {
        "reservation": rid,
        "reported": "37",
        "actual": "37",
    }
    expect(admin.locator(".cap-ledger")).to_contain_text("暂无待处理记录")
    page.reload()
    expect(page.locator("tbody")).to_contain_text(rid)
    expect(page.locator("tbody")).to_contain_text("已结算")
    expect(page.locator("tbody")).to_contain_text("回执 37")
    fits(page)
    screens.DEST.mkdir(exist_ok=True, parents=True)
    stem = screens.DEST / f"round37-model-{screens.MODE}-{stage}-{width}"
    page.screenshot(
        path=stem.with_suffix(".png"), full_page=True, animations="disabled"
    )
    go(page, base, "models", "当前资源")
    plan = page.locator(".cap-plan").filter(has_text="合成判定器")
    expect(plan).to_contain_text("可用 963")
    expect(plan).to_contain_text("已使用 37")
    with connect(tmp_path / "browser.sqlite3") as db:
        (row,) = db.execute("""
            SELECT l.tenant,l.actor_id,l.id,l.operation_id,l.model_id,l.status,
                   l.actual,l.created_at,l.completed_at,c.reported,c.received_at,
                   json_extract(m.spec,'$.revision') AS revision
            FROM cap_ledger l JOIN cap_models m ON l.tenant=m.tenant AND l.model_id=m.id
            JOIN cap_usage_conflicts c ON c.tenant=l.tenant AND c.reservation=l.id
        """).fetchall()
        assert tuple(row)[:7] == (
            "jc",
            "fde",
            rid,
            operation,
            result["model_id"],
            "settled",
            37,
        )
        assert row["reported"] == "37" and row["revision"] == "1"
        assert row["created_at"] <= row["received_at"] <= row["completed_at"]
        events = [
            tuple(r)
            for r in db.execute(
                "SELECT tenant,actor,action FROM events WHERE resource=? ORDER BY id",
                (rid,),
            )
        ]
    assert events == [
        ("jc", "fde", "model.reserve"),
        ("jc", "fde", "model.reconcile"),
        ("jc", "admin", "model.settle"),
    ]
    assert server.calls == server.once
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "renderer": screens.MODE,
                "width": width,
                "stage": stage,
                "ledger": dict(row),
                "events": events,
                "local_calls": len(server.calls),
                "available": 963,
                "stale_render": False,
                "restored_by_operation": True,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_delayed_partial_reply_after_scope_change_keeps_only_original_operation(
    trial, fdg_url, tmp_path, width
):
    admin, fde, server, model = trial
    go(fde, fdg_url, "models/try", "单次试判")
    submit = prepare(fde, "infer", model, PROMPT)
    checks = []
    fde.on(
        "response",
        lambda r: checks.append(r.status) if r.url.endswith("/api/session") else None,
    )
    route, original = hold_result(fde, "**/models/infer", submit.click)
    result = original.json()
    assert result["status"] == "unconfirmed" and result["reported"] == 37
    assert "output" not in result and server.calls == server.once
    rid = result["reservation"]
    watch_receipt(fde, rid)
    change_scope(admin, True)
    with fde.expect_response("**/models/infer") as response:
        route.fulfill(response=original)
    assert response.value.json() == result
    login = fde.get_by_label("账号", exact=True)
    expect(login.or_(fde.get_by_text("凭证号 " + rid))).to_be_visible()
    expect(fde.locator("body")).not_to_contain_text(rid, timeout=500)
    expect(login).to_be_visible()
    assert checks == [401] and not fde.evaluate("window.stopReceiptObserver()")
    login_again(fde)
    expect(fde.get_by_role("heading", name="问卷汇总")).to_be_visible()
    expect(fde.locator("a[href='#models']")).to_have_count(0)
    expect(fde.locator("body")).not_to_contain_text(rid)
    change_scope(admin, False)
    fde.reload()
    expect(login).to_be_visible()
    login_again(fde)
    reconcile(fde, admin, fdg_url, tmp_path, result, server, width, "revoked")


@pytest.mark.parametrize("width", [390, 1440])
def test_late_model_lookup_cannot_retire_previous_workspace_receipt(
    trial, fdg_url, tmp_path, width
):
    admin, fde, server, model = trial
    no_signals(fde)
    peer = fde.context.new_page()
    peer.goto(fdg_url)
    desk(peer, "jc")
    go(fde, fdg_url, "models/try", "单次试判")
    submit = prepare(fde, "infer", model, PROMPT)

    def drop(route):
        assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "合成网络中断"})

    fde.route("**/models/infer", drop, times=1)
    route, original = hold_result(fde, "**/models/receipt", submit.click)
    result = original.json()
    assert result["status"] == "unconfirmed" and result["reported"] == 37
    assert result["duplicate"] and server.calls == server.once
    rid = result["reservation"]
    peer.get_by_label("切换租户").select_option("hl")
    desk(peer, "hl")
    assert peer.evaluate("window.blockedSignals") == 1
    expect(fde.get_by_label("切换租户")).to_have_value("jc")
    watch_receipt(fde, rid)
    with fde.expect_response("**/models/receipt") as response:
        route.fulfill(response=original)
    assert response.value.json() == result
    expect(fde.locator("#cap-answer")).to_contain_text(
        "暂时无法确认是否已记账", timeout=2000
    )
    assert not fde.evaluate("window.stopReceiptObserver()")
    assert pending_keys(fde, result["operation_id"]) == 1
    button(fde, "刷新工作区").click()
    expect(fde.get_by_label("切换租户")).to_have_value("hl")
    expect(fde.locator("#cap-infer")).to_be_visible()
    expect(fde.locator("[data-model-recovery]")).to_be_hidden()
    expect(fde.locator("body")).not_to_contain_text(rid)
    go(fde, fdg_url, "models/ledger", "预留与结算")
    expect(fde.locator("tbody tr")).to_have_count(0)
    fde.get_by_label("切换租户").select_option("jc")
    desk(fde, "jc")
    reconcile(fde, admin, fdg_url, tmp_path, result, server, width, "switched")


@pytest.mark.parametrize("width", [390, 1440])
def test_model_scope_read_interruption_rechecks_without_dispatch_or_stale_ledger(
    trial, fdg_url, tmp_path, width
):
    _, page, server, model = trial
    go(page, fdg_url, "models/try", "单次试判")
    submit = prepare(page, "infer", model, PROMPT)
    checks, actions = [], []

    def record(response):
        if response.url.endswith("/api/session"):
            checks.append(response.status)
        elif "/models/" in response.url and response.request.method == "POST":
            actions.append(response.url.rsplit("/", 1)[-1])

    def interrupt(route):
        route.fulfill(status=503, json={"detail": "合成会话核对中断"})

    page.on("response", record)
    page.route("**/api/session", interrupt, times=1)
    with page.expect_response("**/models/infer") as sent:
        submit.click()
    assert sent.value.ok and server.calls == server.once
    result = sent.value.json()
    rid, operation = result["reservation"], result["operation_id"]
    panel = page.locator("#cap-answer")
    expect(panel).to_contain_text("暂时无法确认是否已记账")
    expect(panel).not_to_contain_text(rid)
    assert checks == [503] and actions == ["infer"]
    assert pending_keys(page, operation) == 1

    with page.expect_response("**/models/receipt") as read:
        button(page, "核对试判结果").click()
    assert read.value.ok and read.value.json()["operation_id"] == operation
    expect(panel).to_contain_text(rid)
    expect(panel).to_contain_text("回执 37 Token")
    assert pending_keys(page, operation) == 0
    page.route("**/api/session", interrupt, times=1)
    page.get_by_role("link", name="查看额度台账", exact=False).click()
    expect(page.get_by_text("合成会话核对中断")).to_be_visible()
    expect(page.locator("tbody tr")).to_have_count(0)
    button(page, "重试").click()
    expect(page.locator("tbody")).to_contain_text(rid)
    expect(page.locator("tbody")).to_contain_text("管理员核实")
    assert checks == [503, 200, 503, 200]
    assert actions == ["infer", "receipt"] and server.calls == server.once
    (entry,) = screens.ledger(tmp_path)
    assert entry["id"] == rid and entry["operation_id"] == operation
    assert entry["status"] == "unconfirmed" and entry["actual"] is None
    fits(page)
    screens.DEST.mkdir(exist_ok=True, parents=True)
    stem = screens.DEST / f"round37-model-{screens.MODE}-retry-{width}"
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "renderer": screens.MODE,
                "width": width,
                "checks": checks,
                "actions": actions,
                "local_calls": len(server.calls),
                "tenant": entry["tenant"],
                "operation": operation,
                "reservation": rid,
                "status": entry["status"],
            },
            indent=2,
        )
    )
