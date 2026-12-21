"""Check one alert from the annotation editor to the mocked receiving side."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect
from tests.next import test_metric_confirmation_handoff as confirmations
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor

recipients = confirmations.recipients
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def capture(page, box, width, name):
    fits_screen(page)
    assert box.evaluate("box => box.scrollWidth <= box.clientWidth")
    box.get_by_label("最近指标事件").scroll_into_view_if_needed()
    OUT.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=OUT / f"round19-metric-{name}-{width}.png", animations="disabled"
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_metric_uncertain_history_survives_rebind_and_new_revision(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=884)
    project, version = open_editor(page, fdg_url)
    app_db = tmp_path / "browser.sqlite3"
    note = "合成草稿仅在本机，不得随通知发送"
    page.get_by_role("textbox", name="修订说明", exact=True).fill(note)
    box = dialog(page)
    confirmations.choose_metric(box)
    page.once("dialog", lambda prompt: prompt.accept())
    with page.expect_response(confirmations.post_metrics) as initial:
        button(box, "添加订阅").click()
    assert initial.value.ok and initial.value.request.headers["x-tenant"] == "jc"
    sid = initial.value.json()["id"]
    expect(box.get_by_label("我的指标订阅")).to_contain_text("合成值班群")
    original = replay_notify._post

    def accepted_but_lost(*args):
        original(*args)
        if len(recipients.posted) == 1:
            raise TimeoutError()

    monkeypatch.setattr(replay_notify, "_post", accepted_but_lost)
    button(box, "关闭").click()
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    box = dialog(page)
    recent = box.get_by_label("最近指标事件")
    mine = box.get_by_label("我的指标订阅")
    expect(recent).to_contain_text("尚未确认是否送达", timeout=12000)
    assert [m[0] for m in recipients.posted] == ["original"]
    capture(page, box, width, "timeout")
    expect(recent).not_to_contain_text("投递失败", timeout=1200)
    expect(recent).to_contain_text("结果未知")
    expect(mine).to_contain_text("结果未知")
    expect(mine).to_contain_text("已触发 1 次")
    recipients.change()
    with page.expect_response("**/replays/metrics?*") as changed:
        button(box, "刷新订阅").click()
    assert changed.value.ok
    expect(mine).to_contain_text("需重新确认")
    expect(recent).to_contain_text("原接收方已变化或无法核对")
    expect(recent).not_to_contain_text("合成值班群")
    capture(page, box, width, "changed")
    button(mine, "修改条件").click()
    expect(box.get_by_label("通知渠道", exact=True)).to_have_value("")
    confirmations.choose_metric(box)
    page.once("dialog", lambda prompt: prompt.accept())
    with page.expect_response(confirmations.post_metrics) as rebound:
        button(box, "更新订阅").click()
    assert rebound.value.ok and rebound.value.json()["id"] == sid
    expect(mine).not_to_contain_text("需重新确认")
    expect(recent).to_contain_text("结果未知")
    expect(recent).not_to_contain_text("合成值班群")
    assert [m[0] for m in recipients.posted] == ["original"]
    button(box, "关闭").click()
    page.get_by_role("textbox", name="修订说明", exact=True).fill(note + "第二次")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='2']")).to_have_count(1)
    page.reload()
    box = dialog(page)
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(1, timeout=12000)
    expect(recent.get_by_text("结果未知", exact=True)).to_have_count(1)
    expect(recent).to_contain_text("标注修订 2")
    expect(recent).to_contain_text("标注修订 1")
    expect(mine).to_contain_text("已触发 2 次")
    expect(mine).to_contain_text("最近一次", timeout=1200)
    expect(mine).to_contain_text("1 次结果未知", timeout=1200)
    assert [m[0] for m in recipients.posted] == ["original", "replacement"]
    assert note not in str(recipients.posted) and note not in recent.inner_text()
    capture(page, box, width, "recovered")
    with connect(app_db) as db:
        rows = [
            dict(row)
            for row in db.execute(
                """
            SELECT id,tenant,project,ver,actor,channel_id,call_id,revision,status,created_at,updated
            FROM replay_metric_events WHERE sub=? ORDER BY revision""",
                (sid,),
            )
        ]
        assert len(rows) == 2
        assert all(
            (r["tenant"], r["actor"], r["project"], r["ver"], r["channel_id"])
            == ("jc", "fde", project, version, "slot")
            for r in rows
        )
        assert rows[0]["call_id"] == rows[1]["call_id"]
        assert [(r["revision"], r["status"]) for r in rows] == [
            (1, "failed"),
            (2, "sent"),
        ]
        changes = db.execute(
            "SELECT COUNT(*) FROM events WHERE action='voice.metric.subscribe'"
        ).fetchone()[0]
        assert changes == 2
    session = page.request.get(fdg_url + "/api/session").json()
    read = page.request.get(
        initial.value.url, headers={"X-Tenant": session["user"]["tenant"]}
    ).json()
    assert [r["id"] for r in read["recent"]] == [r["id"] for r in reversed(rows)]
    assert [(r["uncertain"], r["recipient_changed"]) for r in read["recent"]] == [
        (False, False),
        (True, True),
    ]
    result = {
        "events": rows,
        "subscription": sid,
        "changes": changes,
        "summary": read["items"][0],
        "recent": read["recent"],
        "mock_calls": [r[0] for r in recipients.posted],
    }
    (OUT / f"round19-metric-flow-{width}.json").write_text(
        json.dumps(result, ensure_ascii=False, indent=2)
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_offline_metric_dialog_recovers_by_reading_without_another_write(
    recipients, logged_page, fdg_url, width
):
    page = logged_page(width=width, height=870)
    open_editor(page, fdg_url)
    note = page.get_by_role("textbox", name="修订说明", exact=True)
    note.fill("离线恢复保留本地修改")
    box = dialog(page)
    confirmations.choose_metric(box)
    writes = []
    page.on(
        "request",
        lambda req: (
            writes.append(req.url)
            if req.method == "POST" and "/replays/metrics" in req.url
            else None
        ),
    )
    page.route(
        "**/replays/metrics?*",
        lambda r: r.fulfill(status=503, json={"detail": "合成离线"}),
        times=1,
    )
    with page.expect_response("**/replays/metrics?*") as down:
        button(box, "刷新订阅").click()
    assert down.value.status == 503
    expect(box).to_contain_text("合成离线")
    with page.expect_response("**/replays/metrics?*", timeout=3000) as up:
        page.evaluate("window.dispatchEvent(new Event('online'))")
    assert up.value.ok and up.value.request.method == "GET"
    expect(box.get_by_label("通知渠道", exact=True)).to_have_value("slot")
    expect(box.get_by_label("触发阈值", exact=True)).to_have_value("1")
    expect(box).not_to_contain_text("合成离线")
    capture(page, box, width, "online")
    button(box, "关闭").click()
    expect(note).to_have_value("离线恢复保留本地修改")
    assert not writes and not recipients.posted
