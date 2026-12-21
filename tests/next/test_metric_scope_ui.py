"""An open subscription editor must drop withdrawn values without retargeting a draft."""

import json
from time import monotonic

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor


@pytest.mark.parametrize("width", [390, 1440])
def test_business_alert_scope_refresh_and_recovery(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=870)
    project, version = open_editor(page, fdg_url)
    box = dialog(page)
    button(box, "合同指标").click()
    select = box.get_by_label("订阅指标", exact=True)
    select.select_option("autonomous_rate")
    expect(box).to_contain_text("合同当前值 60%")
    threshold = box.get_by_label("触发阈值", exact=True)
    threshold.fill("55")
    channel = box.get_by_label("通知渠道", exact=True)
    channel.select_option(":workbench")
    with page.expect_response("**/replays/metrics") as result:
        button(box, "添加订阅").click()
    assert (
        result.value.ok
        and result.value.request.post_data_json["metric"] == "autonomous_rate"
    )
    items = box.get_by_label("我的指标订阅")
    history = box.get_by_label("最近指标事件")
    expect(items).to_contain_text("自主解决率")
    session, response = import_unresolved(page, fdg_url, project, version)
    button(box, "刷新订阅").click()
    expect(history).to_contain_text("已记录", timeout=15000)
    expect(history).to_contain_text("50%")
    button(items, "修改条件").click()
    threshold.fill("57")
    chip = page.locator('[data-metric="autonomous_rate"]')
    expect(chip).to_contain_text("50%")
    dbfile = tmp_path / "browser.sqlite3"
    ticket = result.value.json()["id"]
    with connect(dbfile) as db:
        (row,) = db.execute(
            """SELECT e.id,e.sub,e.tenant,e.actor,m.role,e.project,e.ver,e.call_id,e.revision,
                      e.channel_id,e.metric,e.op,e.threshold,e.value,e.status,e.created_at,e.updated
               FROM replay_metric_events e JOIN memberships m ON m.user_id=e.actor AND m.tenant=e.tenant"""
        )
        receipt = dict(row)
    assert (receipt["tenant"], receipt["actor"], receipt["role"]) == (
        "jc",
        session["user"]["id"],
        "fde",
    )
    assert (receipt["sub"], receipt["project"], receipt["ver"]) == (
        ticket,
        project,
        version,
    )
    assert (receipt["call_id"], receipt["revision"], receipt["channel_id"]) == (
        response.json()["id"],
        0,
        ":workbench",
    )
    assert (
        receipt["metric"],
        receipt["op"],
        receipt["threshold"],
        receipt["value"],
        receipt["status"],
    ) == ("autonomous_rate", "lt", 55, 50, "recorded")
    assert receipt["updated"] >= receipt["created_at"]
    history.scroll_into_view_if_needed()
    screenshot(page, f"round17-metric-before-{width}")
    with connect(dbfile, write=True) as db:
        assert db.execute("UPDATE tenants SET mode='io' WHERE id='jc'").rowcount == 1
    with page.expect_response("**/replays/metrics?*") as reduced:
        button(box, "刷新订阅").click()
    assert reduced.value.ok
    expect(items).to_contain_text("当前仅会话接入，已暂停提醒")
    reduced_data = reduced.value.json()
    (paused,) = reduced_data["items"]
    assert paused["id"] == ticket and paused["restricted"]
    assert (
        not paused["events"]
        and not paused["last_status"]
        and not reduced_data["recent"]
    )
    assert all(m["key"] != "autonomous_rate" for m in reduced_data["metrics"])
    expect(items).to_contain_text("自主解决率")
    expect(items).not_to_contain_text("已触发")
    expect(button(items, "修改条件")).to_have_count(0)
    expect(button(items, "取消订阅")).to_be_enabled()
    expect(history).to_contain_text("当前范围内尚无触发记录")
    expect(box).not_to_contain_text("50%")
    expect(chip).to_have_count(0)
    expect(box.locator('option[value="autonomous_rate"]')).to_have_count(0)
    expect(channel).to_have_value("")
    expect(threshold).not_to_have_value("57")
    expect(button(box, "添加订阅")).to_be_disabled()
    fits_screen(page)
    assert box.evaluate("el => el.scrollWidth <= el.clientWidth")
    history.scroll_into_view_if_needed()
    screenshot(page, f"round17-metric-paused-{width}")
    page.reload()
    box = dialog(page)
    expect(items).to_contain_text("当前仅会话接入，已暂停提醒")
    expect(chip).to_have_count(0)
    with connect(dbfile, write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    page.reload()
    expect(chip).to_contain_text("50%")
    with page.expect_response("**/replays/metrics?*") as restored:
        box = dialog(page)
    restored_data = restored.value.json()
    (restored_event,) = restored_data["recent"]
    for key in (
        "id",
        "metric",
        "value",
        "call_id",
        "revision",
        "status",
        "created_at",
        "channel_id",
        "threshold",
        "op",
    ):
        assert restored_event[key] == receipt[key]
    expect(history.get_by_text("已记录", exact=True)).to_have_count(1)
    expect(items).to_contain_text("已触发 1 次")
    with connect(dbfile) as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT call_id,revision,status,value FROM replay_metric_events"
            )
        ] == [(response.json()["id"], 0, "recorded", 50)]
    history.scroll_into_view_if_needed()
    screenshot(page, f"round17-metric-restored-{width}")
    with connect(dbfile, write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    button(box, "刷新订阅").click()
    expect(items).to_contain_text("当前仅会话接入，已暂停提醒")
    with page.expect_response(f"**/replays/metrics/{ticket}/delete") as cancelled:
        button(items, "取消订阅").click()
    assert cancelled.value.ok
    expect(items).to_contain_text("本版合同暂无指标订阅")
    expect(history).not_to_contain_text("自主解决率")
    button(box, "关闭").click()
    expect(chip).to_have_count(0)
    fits_screen(page)
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM replay_metric_subs").fetchone()[0] == 0
    (EVIDENCE / f"round17-metric-ui-{width}.json").write_text(
        json.dumps(
            {
                "width": width,
                "submitted": result.value.request.post_data_json,
                "recorded": receipt,
                "paused": paused,
                "visible_history_while_paused": reduced_data["recent"],
                "restored_history": restored_event,
                "cancelled_under": "io",
                "subscriptions_after_cancel": 0,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def import_unresolved(page, fdg_url, project, version):
    session = page.request.get(fdg_url + "/api/session").json()
    response = page.request.post(
        fdg_url + "/api/voice/calls",
        headers={
            "X-CSRF-Token": session["csrf"],
            "X-Tenant": session["user"]["tenant"],
        },
        data={
            "project_id": project,
            "contract_version": version,
            "external_id": "scope-ui",
            "title": "仅本机合成回执",
            "duration_ms": 2000,
            "started_at": "2026-11-01T11:30:00+08:00",
            "segments": [
                {
                    "speaker": "customer",
                    "start_ms": 0,
                    "end_ms": 900,
                    "text": "进度如何",
                },
                {
                    "speaker": "agent",
                    "start_ms": 1200,
                    "end_ms": 1800,
                    "text": "正在处理",
                },
            ],
            "resolved": False,
            "receipt": "模拟回执-订阅-001",
            "transferred": False,
        },
    )
    assert response.ok, response.text()[:250]
    return session, response


@pytest.mark.parametrize("width", [390, 1440])
def test_metric_strip_reconciles_external_contract_crossing_after_resume(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=870)
    project, version = open_editor(page, fdg_url)
    note = page.get_by_role("textbox", name="修订说明", exact=True)
    note.fill("只保留在编辑器的合成草稿")
    box = dialog(page)
    button(box, "合同指标").click()
    box.get_by_label("订阅指标", exact=True).select_option("autonomous_rate")
    box.get_by_label("触发阈值", exact=True).fill("55")
    box.get_by_label("通知渠道", exact=True).select_option(":workbench")
    with page.expect_response("**/replays/metrics") as write:
        button(box, "添加订阅").click()
    sub = write.value.json()["id"]
    expect(box.get_by_label("我的指标订阅")).to_contain_text("自主解决率")
    button(box, "关闭").click()
    chip = page.locator('[data-metric="autonomous_rate"]')
    expect(chip).to_contain_text("60%")
    expect(chip).to_have_attribute("data-result", "clear")
    chip.scroll_into_view_if_needed()
    page.clock.install()
    reads = []
    sent = []
    page.on(
        "request",
        lambda req: sent.append(req.method) if "/replays/metrics" in req.url else None,
    )
    page.evaluate("""() => {
      Object.defineProperty(document, 'visibilityState', {configurable:true, value:'hidden'});
      document.dispatchEvent(new Event('visibilitychange'));
    }""")
    session, response = import_unresolved(page, fdg_url, project, version)
    latest = page.request.get(
        fdg_url + f"/api/voice/projects/{project}/contracts/{version}/replays/metrics",
        headers={"X-CSRF-Token": session["csrf"], "X-Tenant": "jc"},
    )
    assert latest.ok
    assert (
        next(m for m in latest.json()["metrics"] if m["key"] == "autonomous_rate")[
            "value"
        ]
        == 50
    )
    call_id = response.json()["id"]
    endpoint = "**/replays/metrics?*"

    def stall(route):
        reads.append(route)

    page.route(endpoint, stall, times=1)

    def capture(state):
        fits_screen(page)
        EVIDENCE.mkdir(exist_ok=True, parents=True)
        page.screenshot(
            path=EVIDENCE / f"round43-strip-{width}-{state}.png", animations="disabled"
        )

    try:
        page.evaluate("""() => {
          delete document.visibilityState;
          document.dispatchEvent(new Event('visibilitychange'));
        }""")
        expect(chip).to_have_count(0, timeout=1500)
        # wait_for_function polls via main-world eval, which the strict CSP
        # blocks. The held request is observable from Python: poll reads and
        # pump the dispatcher (same pattern as test_replay_history_ui).
        until = monotonic() + 5
        while not reads and monotonic() < until:
            page.wait_for_timeout(20)
        assert len(reads) == 1
        expect(page.get_by_text("正在核对订阅指标…", exact=True)).to_be_visible(
            timeout=1500
        )
    finally:
        capture("return")
    delayed = reads[0].fetch()
    assert delayed.ok
    saved = delayed.json()
    assert (
        next(m for m in saved["metrics"] if m["key"] == "autonomous_rate")["value"]
        == 50
    )
    with page.expect_event(
        "requestfailed", predicate=lambda r: r.url == reads[0].request.url
    ):
        page.clock.fast_forward(16_000)
    expect(chip).to_have_count(0)
    retry = button(page, "重新核对订阅")
    expect(retry).to_be_visible()
    expect(
        page.get_by_text("核对订阅超时，当前读数待确认。", exact=True)
    ).to_be_visible()
    retry.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(retry).to_be_focused()
    assert retry.evaluate(
        "el=>el.getBoundingClientRect().height>=44 && getComputedStyle(el).outlineStyle!=='none'"
    )
    capture("timeout")
    with page.expect_response(endpoint) as result:
        page.keyboard.press("Enter")
    assert result.value.ok and result.value.request.method == "GET"
    assert result.value.json()["call_id"] == saved["call_id"]
    expect(chip).to_contain_text("50%")
    expect(chip).to_have_attribute("data-result", "hit")
    expect(note).to_have_value("只保留在编辑器的合成草稿")
    assert sent == ["GET", "GET"]
    chip.scroll_into_view_if_needed()
    capture("recovered")
    box = dialog(page)
    expect(box.get_by_label("最近指标事件")).to_contain_text("已记录", timeout=15000)
    expect(box.get_by_label("我的指标订阅")).to_contain_text("已触发 1 次")
    button(box, "关闭").click()
    page.reload()
    expect(chip).to_contain_text("50%")
    assert set(sent) == {"GET"}
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT tenant,project,ver,call_id,revision,value,threshold,status FROM replay_metric_events WHERE sub=?",
            (sub,),
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("jc", project, version, call_id, 0, 50, 55, "recorded")
        ]
        assert (
            db.execute("SELECT count(*) FROM replay_metric_receipts").fetchone()[0] == 0
        )
    (EVIDENCE / f"round43-strip-{width}.json").write_text(
        json.dumps(
            {
                "width": width,
                "sub": sub,
                "row": dict(rows[0]),
                "methods_after_resume": sent,
                "external_calls": 0,
            },
            indent=2,
        )
    )
