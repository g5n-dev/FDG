"""Older ambiguous alerts are reachable without replaying them or dropping a draft."""

import json
import time
from functools import partial
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg import replay_metrics, replay_notify
from fdg.core import connect
from tests.next import test_metric_confirmation_handoff as confirmation
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor

recipients = confirmation.recipients
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


@pytest.mark.parametrize("width", [390, 1440])
def test_older_metric_receipt_reopens_after_interrupted_read(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=870)
    project, version = open_editor(page, fdg_url)
    db = partial(connect, tmp_path / "browser.sqlite3")
    box = dialog(page)
    confirmation.choose_metric(box)
    page.once("dialog", lambda prompt: prompt.accept())
    with page.expect_response(confirmation.post_metrics) as initial:
        button(box, "添加订阅").click()
    sid = initial.value.json()["id"]
    assert initial.value.ok and initial.value.request.headers["x-tenant"] == "jc"
    mine = box.get_by_label("我的指标订阅")
    recent = box.get_by_label("最近指标事件")
    expect(mine).to_contain_text("合成值班群")
    original = replay_notify._post

    def lose_first(*args):
        original(*args)
        if len(recipients.posted) == 1:
            raise TimeoutError()

    monkeypatch.setattr(replay_notify, "_post", lose_first)
    button(box, "关闭").click()
    note = page.get_by_role("textbox", name="修订说明", exact=True)
    note.fill("合成第一笔")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    session = page.request.get(fdg_url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
    with db() as conn:
        first = conn.execute(
            "SELECT id,call_id FROM replay_metric_events WHERE sub=?", (sid,)
        ).fetchone()
    path = fdg_url + "/api/voice/calls/" + first["call_id"] + "/labels"
    segments = page.request.get(path, headers=headers).json()["segments"]
    for revision in range(1, 31):
        response = page.request.post(
            path,
            headers=headers,
            data={
                "previous": revision,
                "segments": segments,
                "operation": f"metric-history-{revision}",
                "note": "合成后续修订",
            },
        )
        assert response.ok and response.json()["revision"] == revision + 1
    for _ in range(35):
        if not replay_metrics.deliver_once(db):
            break
    # An empty queue can still have a delivery claimed by the server worker.
    # Poll its committed receipt without dispatching a duplicate notification.
    deadline = time.monotonic() + 3
    while True:
        with db() as conn:
            rows = conn.execute(
                "SELECT id,revision,status FROM replay_metric_events WHERE sub=? AND tenant='jc' AND project=? AND ver=? AND actor='fde' ORDER BY revision",
                (sid, project, version),
            ).fetchall()
        if not any(row["status"] == "sending" for row in rows):
            break
        assert time.monotonic() < deadline, "指标通知仍在发送，未收到最终回执"
        time.sleep(0.02)
    assert len(rows) == 31 and rows[0]["status"] == "failed"
    assert all(r["status"] == "sent" for r in rows[1:])
    assert len(recipients.posted) == 31
    recipients.change()
    page.reload()
    note.fill("保留未提交的标注")
    writes = []
    page.on(
        "request",
        lambda r: (
            writes.append(r.method)
            if r.method != "GET" and "/replays/metrics" in r.url
            else None
        ),
    )
    box = dialog(page)
    expect(mine).to_contain_text("已触发 31 次")
    expect(mine).to_contain_text("1 次结果未知")
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(30)
    expect(button(recent, "更早事件")).to_be_visible(timeout=1600)
    page.route(
        "**/replays/metrics?*before=*",
        lambda r: r.fulfill(status=503, json={"detail": "合成旧页暂不可用"}),
        times=1,
    )
    with page.expect_response("**/replays/metrics?*before=*") as lost:
        button(recent, "更早事件").click()
    assert lost.value.status == 503
    expect(box).to_contain_text("合成旧页暂不可用")
    with page.expect_response("**/replays/metrics?*before=*") as recovery:
        button(box, "刷新订阅").click()
    assert recovery.value.ok
    expect(recent).to_contain_text("结果未知")
    expect(recent).to_contain_text("原接收方已变化或无法核对")
    expect(recent).not_to_contain_text("合成值班群")
    assert [item["id"] for item in recovery.value.json()["recent"]] == [first["id"]]
    expect(recent.get_by_text("标注修订 1", exact=True)).to_have_count(1)
    expect(button(recent, "更早事件")).to_have_count(0)
    button(recent, "返回最新事件").click()
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(30)
    with page.expect_response("**/replays/metrics?*unknown_for=*") as filtered:
        button(mine, "查看未知结果").click()
    assert filtered.value.ok and filtered.value.json()["unknown_for"] == sid
    expect(recent.get_by_text("结果未知", exact=True)).to_have_count(1)
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(0)
    expect(recent).to_contain_text(first["id"])
    fits_screen(page)
    assert box.evaluate("el=>el.scrollWidth <= el.clientWidth")
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round26-metric-{width}"
    recent.scroll_into_view_if_needed()
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    recent.get_by_role("link", name="返回本通电话标注").click()
    expect(note).to_have_value("保留未提交的标注")
    box = dialog(page)
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(30)
    assert not writes and len(recipients.posted) == 31
    assert all(x[0] == "original" for x in recipients.posted)
    report = {
        "project": project,
        "version": version,
        "tenant": "jc",
        "actor": "fde",
        "subscription": sid,
        "original": first["id"],
        "call": first["call_id"],
        "events": len(rows),
        "unknown": filtered.value.json()["recent"][0]["id"],
        "failed_read": lost.value.status,
        "recovered_read": recovery.value.status,
        "posted": len(recipients.posted),
        "writes_after_reload": writes,
        "real_messages": 0,
    }
    assert report["unknown"] == report["original"]
    dest.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )
