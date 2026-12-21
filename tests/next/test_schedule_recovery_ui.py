"""Check a lost scheduled delivery receipt from the actual workbench."""

import re
import time

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect, load
from tests.next import test_replay_confirmation_handoff as ui
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen

recipients = ui.recipients
no_email = ui.no_email


@pytest.mark.parametrize("width", [390, 1440])
def test_schedule_timeout_and_deliberate_recovery(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=880)
    base, _ = ui.reviewed(page, fdg_url)
    ui.create_form(page)
    _, parent = ui.approve(page, button(page, "创建并运行"), base)
    ui.delivered(page)
    assert len(recipients.posted) == 1
    accept = replay_notify._post

    def timeout(*args):
        accept(*args)
        raise TimeoutError

    monkeypatch.setattr(replay_notify, "_post", timeout)
    page.get_by_role("link", name="全部回放任务", exact=True).click()
    panel = ui.panel_for(page)
    button(panel, "新建计划").click()
    panel.get_by_label("模板任务").select_option(parent["id"])
    panel.locator("input[name=first_at]").fill("2099-12-20T15:30")
    _, plan = ui.approve(page, button(panel, "保存并启用"), base + "/schedules")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_schedules SET next_at='2000' WHERE id=? AND template=?",
                (plan["id"], parent["id"]),
            ).rowcount
            == 1
        )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and len(recipients.posted) < 2:
        time.sleep(0.1)
    assert len(recipients.posted) == 2
    [(sid, tid, enabled, revision, child)] = ui.db_plans(tmp_path)
    assert (sid, tid, enabled, revision) == (plan["id"], parent["id"], 1, 1)
    assert child and child != tid
    page.reload()
    recent = panel.get_by_role("link", name="最近任务", exact=True)
    expect(recent).to_have_attribute("href", re.compile("/replay/" + child + "$"))
    recent.click()
    expect(page.get_by_text("评测报告", exact=True)).to_be_visible()
    expect(page.get_by_text(re.compile("通知请求超时"))).to_be_visible()
    page.reload()
    unknown = (
        page.locator("details summary")
        .filter(has_text=ui.NAME)
        .filter(has_text="结果未知")
    )
    expect(unknown).to_have_count(1, timeout=3500)
    with connect(tmp_path / "browser.sqlite3") as db:
        row = db.execute(
            """SELECT j.doc,o.id,o.doc AS receipt FROM replay_jobs j
        JOIN replay_outbox o ON o.job=j.id WHERE j.id=? AND j.tenant='jc'
        AND j.actor='fde' AND j.ver=1 AND o.actor=j.actor AND o.channel_id='slot'""",
            (child,),
        ).fetchone()
        doc, receipt = load(row["doc"]), load(row["receipt"])
        assert doc["source"] == "schedule" and doc["parent_id"] == tid
        assert doc["summary"]["calls"] == 6 and doc["status"] == "completed"
        assert receipt["uncertain"] and receipt["id"] == row["id"]
    page.get_by_label("通知渠道", exact=True).select_option("slot")
    expect(page.get_by_text(re.compile("先核对接收端"))).to_be_visible()
    fits_screen(page)
    screenshot(page, f"round14-schedule-unknown-{width}")
    sent = []
    page.on(
        "request", lambda r: sent.append(r.url) if r.url.endswith("/notify") else None
    )
    dialogs = []

    def dismiss(dialog):
        dialogs.append(dialog.message)
        dialog.dismiss()

    page.once("dialog", dismiss)
    button(page, "手动通知").click()
    assert len(dialogs) == 1 and "重复" in dialogs[0] and ui.NAME in dialogs[0]
    assert sent == [] and len(recipients.posted) == 2
    monkeypatch.setattr(replay_notify, "_post", accept)
    body, _ = ui.approve(page, button(page, "手动通知"), base + "/" + child + "/notify")
    assert body["reviewed_delivery"] == row["id"]
    ui.delivered(page)
    page.reload()
    ui.delivered(page)
    expect(unknown).to_have_count(1)
    assert len(sent) == 1 and len(recipients.posted) == 3
    assert len({p[2] for p in recipients.posted}) == 3
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            r[0]
            for r in db.execute(
                "SELECT status FROM replay_outbox WHERE job=? ORDER BY rowid", (child,)
            )
        ] == ["failed", "sent"]
    fits_screen(page)
    screenshot(page, f"round14-schedule-recovered-{width}")
