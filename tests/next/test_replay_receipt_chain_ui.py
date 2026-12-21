"""A scheduled report must not forget an unresolved attempt after a rejected retry."""

import json
from functools import partial
from threading import Event

import pytest
from playwright.sync_api import expect

from fdg import replay_engine, replay_notify
from fdg.core import connect, load
from tests.next import test_replay_confirmation_handoff as ui
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen

recipients = ui.recipients
no_email = ui.no_email


@pytest.mark.parametrize("width", [390, 1440])
def test_scheduled_report_preserves_unresolved_receipt_across_rejections(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=880)
    base, token = ui.reviewed(page, fdg_url)
    ui.create_form(page)
    _, template = ui.approve(page, button(page, "创建并运行"), base)
    ui.delivered(page)
    with page.expect_response(base + "/schedules"):
        page.get_by_role("link", name="全部回放任务", exact=True).click()
    panel = ui.panel_for(page)
    button(panel, "新建计划").click()
    panel.get_by_label("模板任务").select_option(template["id"])
    panel.locator("input[name=minutes]").fill("60")
    panel.locator("input[name=first_at]").fill("2099-12-20T15:30")
    body, entry = ui.approve(page, button(panel, "保存并启用"), base + "/schedules")
    assert body["confirmation_ids"] == {"slot": token}
    path = tmp_path / "browser.sqlite3"
    received, release = Event(), Event()
    accept = replay_notify._post
    attempts = []

    def delayed(channel, message, key):
        attempts.append(key)
        if len(attempts) == 1:
            accept(channel, message, key)
            received.set()
            assert release.wait(65)
        else:
            raise replay_notify._Rejected

    monkeypatch.setattr(replay_notify, "_post", delayed)
    run = partial(replay_engine.deliver_once, partial(connect, path))
    try:
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    "UPDATE replay_schedules SET next_at='2000-01-01' WHERE id=? AND template=?",
                    (entry["id"], template["id"]),
                ).rowcount
                == 1
            )
        assert received.wait(18)
        [(sid, tid, enabled, rev, job)] = ui.db_plans(tmp_path)
        assert (sid, tid, enabled, rev) == (entry["id"], template["id"], 1, 1)
        with connect(path, write=True) as db:
            original = db.execute(
                "SELECT id FROM replay_outbox WHERE job=? AND status='sending'", (job,)
            ).fetchone()[0]
            assert (
                db.execute(
                    "UPDATE replay_outbox SET updated='2000' WHERE id=?", (original,)
                ).rowcount
                == 1
            )
        assert run()
        page.reload()
        panel.get_by_role("link", name="最近任务", exact=True).click()
        pane = page.locator("details summary").filter(has_text=ui.NAME)
        ids = [original]
        for n in (1, 2, 3):
            page.reload()
            expect(pane.filter(has_text="结果未知")).to_have_count(1)
            page.get_by_label("通知渠道", exact=True).select_option("slot")
            if n > 1:
                note = page.get_by_text("更早的投递结果仍未知", exact=False)
                expect(note).to_be_visible(timeout=2200)
                expect(note).to_contain_text(original)
                fits_screen(page)
            data, _ = ui.approve(
                page, button(page, "手动通知"), base + "/" + job + "/notify"
            )
            assert data["reviewed_delivery"] == ids[-1]
            with connect(path) as db:
                latest = db.execute(
                    "SELECT id,status FROM replay_outbox WHERE job=? ORDER BY rowid DESC LIMIT 1",
                    (job,),
                ).fetchone()
                assert latest["status"] == "queued"
                ids.append(latest["id"])
            if n < 3:
                assert run()
        assert len(attempts) == 3
    finally:
        release.set()
    ui.delivered(page)
    expect(pane.filter(has_text="未重发")).to_have_count(1, timeout=15000)
    page.reload()
    ui.delivered(page)
    expect(pane).to_have_count(4)
    expect(pane.filter(has_text="结果未知")).to_have_count(0)
    last = pane.filter(has_text="未重发")
    last.click()
    expect(last.locator("..")).to_contain_text("同一接收方已受理的更早投递 " + original)
    expect(last.locator("..")).to_contain_text("关联投递 " + ids[-2])
    assert (
        len(attempts) == len(set(attempts)) == 3
        and len(recipients.posted) == 2
        and not run()
    )
    with connect(path) as db:
        task = load(
            db.execute(
                "SELECT doc FROM replay_jobs WHERE id=? AND tenant='jc' AND actor='fde' AND ver=1",
                (job,),
            ).fetchone()[0]
        )
        assert (
            task["source"] == "schedule"
            and task["summary"]["calls"] == 6
            and task["status"] == "completed"
        )
        records = [
            load(r[0])
            for r in db.execute(
                "SELECT doc FROM replay_outbox WHERE job=? AND actor='fde' AND channel_id='slot' ORDER BY rowid",
                (job,),
            )
        ]
        assert [r["id"] for r in records] == ids
        states = [r["status"] for r in records]
        assert states == ["sent", "failed", "failed", "superseded"]
        assert [r.get("reviewed_delivery") for r in records] == [None, *ids[:-1]]
        assert records[-1]["accepted_delivery"] == original
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.notify' AND resource=?",
                (job,),
            ).fetchone()[0]
            == 3
        )
    fits_screen(page)
    name = f"round31-replay-chain-{width}"
    screenshot(page, name)
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(
            dict(
                width=width,
                tenant="jc",
                actor="fde",
                version=1,
                source="schedule",
                calls=6,
                schedule=sid,
                template=tid,
                job=job,
                deliveries=ids,
                states=states,
                acknowledged=original,
                confirmed_retries=3,
                transports_for_child=3,
                accepted_for_child=1,
                audit=3,
                refreshed=True,
                real_messages=0,
            ),
            indent=2,
        )
    )
