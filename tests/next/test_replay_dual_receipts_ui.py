"""Observe both independent acknowledgements after the second sender has left the queue."""

import json
from functools import partial
from threading import Event
from time import monotonic, sleep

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
def test_report_recognizes_both_dispatched_receipts_after_late_acceptance(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=890)
    base, _ = ui.reviewed(page, fdg_url)
    ui.create_form(page)
    path = tmp_path / "browser.sqlite3"
    accept = replay_notify._post
    received, release = Event(), Event()

    def delay(*args):
        accept(*args)
        if len(recipients.posted) == 1:
            received.set()
            assert release.wait(45)

    monkeypatch.setattr(replay_notify, "_post", delay)
    try:
        _, job = ui.approve(page, button(page, "创建并运行"), base)
        expect(page.get_by_text("评测报告", exact=True)).to_be_visible(timeout=20000)
        assert received.wait(8)
        assert len(recipients.posted) == 1
        with connect(path, write=True) as db:
            row = db.execute(
                """SELECT j.doc,o.id,o.status FROM replay_jobs j JOIN replay_outbox o ON j.id=o.job
              WHERE j.id=? AND j.tenant='jc' AND j.actor='fde' AND j.ver=1 AND o.actor=j.actor AND o.channel_id='slot'""",
                (job["id"],),
            ).fetchone()
            assert row["status"] == "sending"
            task = load(row["doc"])
            assert task["status"] == "completed" and task["summary"]["calls"] == 6
            assert (
                db.execute(
                    "UPDATE replay_outbox SET updated='2000' WHERE id=? AND status='sending'",
                    (row["id"],),
                ).rowcount
                == 1
            )
        run = partial(replay_engine.deliver_once, partial(connect, path))
        assert run()
        page.reload()
        receipts = page.locator("details summary").filter(has_text=ui.NAME)
        expect(receipts.filter(has_text="结果未知")).to_have_count(1)
        page.get_by_label("通知渠道", exact=True).select_option("slot")
        action, _ = ui.approve(
            page, button(page, "手动通知"), base + "/" + job["id"] + "/notify"
        )
        assert action["reviewed_delivery"] == row["id"]
        assert run() and not run()
        assert len(recipients.posted) == 2
        page.reload()
        ui.delivered(page, 1)
        expect(receipts.filter(has_text="结果未知")).to_have_count(1)
        expect(page.get_by_text("原通知和重发均已受理", exact=False)).to_have_count(0)
    finally:
        release.set()
    until = monotonic() + 8
    while True:
        with connect(path) as db:
            items = [
                load(r[0])
                for r in db.execute(
                    "SELECT doc FROM replay_outbox WHERE job=? ORDER BY rowid",
                    (job["id"],),
                )
            ]
        if [r["status"] for r in items] == ["sent", "sent"]:
            break
        assert monotonic() < until
        sleep(0.02)
    original, retry = items
    assert retry["reviewed_delivery"] == original["id"] == row["id"]
    page.reload()
    ui.delivered(page, 2)
    expect(receipts.filter(has_text="结果未知")).to_have_count(0)
    alert = page.get_by_text("原通知和重发均已受理", exact=False)
    expect(alert).to_be_visible(timeout=2500)
    expect(alert).to_contain_text("可能重复")
    expect(receipts.filter(has_text="原通知")).to_have_count(1)
    expect(receipts.filter(has_text="重发")).to_have_count(1)
    for label, item in [("原通知", original), ("重发", retry)]:
        pane = receipts.filter(has_text=label)
        pane.click()
        expect(pane.locator("..")).to_contain_text(item["id"])
        fits_screen(page)
        pane.click()
    page.reload()
    expect(alert).to_be_visible()
    assert len(recipients.posted) == 2 and len({r[-1] for r in recipients.posted}) == 2
    assert not run()
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.notify' AND resource=?",
                (job["id"],),
            ).fetchone()[0]
            == 1
        )
    alert.scroll_into_view_if_needed()
    fits_screen(page)
    name = f"round28-dual-receipts-{width}"
    screenshot(page, name)
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                channel="slot",
                version=1,
                source=task["source"],
                calls=6,
                job=job["id"],
                original=original["id"],
                retry=retry["id"],
                reviewed_delivery=retry["reviewed_delivery"],
                before=["failed-uncertain", "sent"],
                after=["sent", "sent"],
                manual_confirmations=1,
                mock_calls=2,
                real_messages=0,
                refreshed=True,
            ),
            indent=2,
        )
        + "\n"
    )
