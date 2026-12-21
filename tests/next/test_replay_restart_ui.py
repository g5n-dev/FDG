"""Read a late mock acknowledgement from the live workbench without sending twice."""

from functools import partial
from threading import Event
import json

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
def test_queued_replay_retry_shows_original_ack_after_refresh(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=880)
    base, _ = ui.reviewed(page, fdg_url)
    ui.create_form(page)
    path = tmp_path / "browser.sqlite3"
    accept = replay_notify._post
    received, release = Event(), Event()

    def delay(*args):
        accept(*args)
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
                """SELECT j.doc, o.id, o.status FROM replay_jobs j JOIN replay_outbox o ON j.id=o.job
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
        assert replay_engine.deliver_once(partial(connect, path))
        page.reload()
        pane = page.locator("details summary").filter(has_text=ui.NAME)
        expect(pane.filter(has_text="结果未知")).to_have_count(1)
        page.get_by_label("通知渠道", exact=True).select_option("slot")
        expect(
            page.get_by_text("上次投递结果未知。请先核对接收端，避免重复发送。")
        ).to_be_visible()
        action, _ = ui.approve(
            page, button(page, "手动通知"), base + "/" + job["id"] + "/notify"
        )
        assert action["reviewed_delivery"] == row["id"]
        with connect(path) as db:
            assert [
                r[0]
                for r in db.execute(
                    "SELECT status FROM replay_outbox WHERE job=? ORDER BY rowid",
                    (job["id"],),
                )
            ] == ["failed", "queued"]
    finally:
        release.set()
    ui.delivered(page)
    expect(pane.filter(has_text="未重发")).to_have_count(1, timeout=10000)
    page.reload()
    ui.delivered(page)
    receipt = pane.filter(has_text="未重发")
    expect(receipt).to_have_count(1)
    expect(pane.filter(has_text="结果未知")).to_have_count(0)
    receipt.click()
    expect(
        page.get_by_text("接收服务已受理同一目标的原通知，本次未重发。", exact=True)
    ).to_be_visible()
    assert len(recipients.posted) == 1
    with connect(path) as db:
        original, retry = [
            load(r[0])
            for r in db.execute(
                "SELECT doc FROM replay_outbox WHERE job=? ORDER BY rowid", (job["id"],)
            )
        ]
        assert original["status"] == "sent" and retry["status"] == "superseded"
        assert (
            retry["accepted_delivery"]
            == retry["reviewed_delivery"]
            == original["id"]
            == row["id"]
        )
        assert not original.get("uncertain") and not retry.get("uncertain")
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.notify' AND resource=?",
                (job["id"],),
            ).fetchone()[0]
            == 1
        )
    fits_screen(page)
    page.get_by_text(
        "接收服务已受理同一目标的原通知，本次未重发。", exact=True
    ).scroll_into_view_if_needed()
    screenshot(page, f"round25-replay-{width}")
    (EVIDENCE / f"round25-replay-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                version=1,
                channel="slot",
                calls=6,
                job=job["id"],
                source=task["source"],
                original=original["id"],
                retry=retry["id"],
                accepted_delivery=retry["accepted_delivery"],
                before=["failed-uncertain", "queued"],
                after=["sent", "superseded"],
                confirmed_requests=1,
                mock_receiver_calls=len(recipients.posted),
                real_messages=0,
                read_after_refresh=True,
            ),
            indent=2,
        )
        + "\n"
    )
