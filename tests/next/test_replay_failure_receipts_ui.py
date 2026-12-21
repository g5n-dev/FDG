"""Resolve each rejection to its own stored attempt, even on identically named reports."""

import json

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect, load
from tests.next import test_replay_confirmation_handoff as ui
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen

recipients = ui.recipients
no_email = ui.no_email


@pytest.mark.parametrize("width", [390, 1440])
def test_replay_rejection_opens_its_own_record_without_sending(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=880)
    base, _ = ui.reviewed(page, fdg_url)
    accept = replay_notify._post
    attempts = []
    path = tmp_path / "browser.sqlite3"

    def receiver(channel, message, key):
        attempts.append(key)
        if len(attempts) <= 2:
            raise replay_notify._Rejected
        if len(attempts) == 4:
            raise TimeoutError
        accept(channel, message, key)

    monkeypatch.setattr(replay_notify, "_post", receiver)
    alerts = page.get_by_role("alert").filter(has_text=ui.NAME)
    panes = page.locator("details").filter(
        has=page.locator("summary").filter(has_text=ui.NAME)
    )

    def create():
        ui.create_form(page)
        body, job = ui.approve(page, button(page, "创建并运行"), base)
        assert body["channels"] == ["slot"]
        expect(page.locator('[data-task-status="completed"]')).to_be_visible(
            timeout=20000
        )
        expect(alerts).to_have_count(1, timeout=15000)
        return job["id"], page.url

    first, first_url = create()
    for index in range(2):
        page.get_by_label("通知渠道", exact=True).select_option("slot")
        ui.approve(page, button(page, "手动通知"), base + "/" + first + "/notify")
        if index == 0:
            expect(alerts).to_have_count(2, timeout=15000)
        else:
            ui.delivered(page)
    page.get_by_role("link", name="全部回放任务", exact=True).click()
    second, second_url = create()
    assert first != second and first_url != second_url
    with connect(path) as db:

        def records(job):
            task = load(
                db.execute(
                    "SELECT doc FROM replay_jobs WHERE id=? AND tenant='jc' AND actor='fde' AND ver=1",
                    (job,),
                ).fetchone()[0]
            )
            assert task["status"] == "completed" and task["summary"]["calls"] == 6
            assert task["name"] == "合成回放确认"
            return [
                load(r[0])
                for r in db.execute(
                    "SELECT doc FROM replay_outbox WHERE job=? AND actor='fde' AND channel_id='slot' ORDER BY rowid",
                    (job,),
                )
            ]

        rows, other = records(first), records(second)
        assert [r["status"] for r in rows] == ["failed", "failed", "sent"]
        assert (
            len(other) == 1 and other[0]["uncertain"] and other[0]["status"] == "failed"
        )
        assert rows[0]["detail"] == rows[1]["detail"] and "拒绝" in rows[0]["detail"]
    assert len({r["id"] for r in rows + other}) == 4
    for url, job, source, forbidden in (
        (first_url, first, rows, other),
        (second_url, second, other, rows),
    ):
        page.goto(url)
        expect(panes).to_have_count(len(source))
        with page.expect_response(
            lambda r, job=job: (
                r.request.method == "GET" and r.url.split("?")[0] == base + "/" + job
            )
        ) as response:
            page.reload()
        detail = response.value.json()
        assert detail["task"]["id"] == job
        assert {v["id"] for v in detail["deliveries"]} == {r["id"] for r in source}
        failed = [r for r in source if r["status"] == "failed"]
        expect(alerts).to_have_count(len(failed))
        expect(panes).to_have_count(len(source))
        fits_screen(page)
        name = f"round33-replay-{'timeout' if job == second else 'refused'}-{width}"
        screenshot(page, name)
        visible = alerts.all_inner_texts()
        assert all(all(r["id"] not in text for r in forbidden) for text in visible)
        for row in failed:
            attempt = row["id"]
            match = alerts.filter(has_text=attempt)
            expect(match).to_have_count(1, timeout=1500)
            expect(match).to_contain_text(row["detail"])
            assert all(
                other_row["id"] not in match.inner_text()
                for other_row in source
                if other_row != row
            )
            button(match, "查看投递详情").click()
            pane = page.locator("details[open]").filter(has_text=attempt)
            expect(pane).to_have_count(1)
            expect(pane.locator("summary")).to_be_focused()
            expect(pane).to_contain_text("投递编号 " + attempt)
            expect(pane.locator("summary")).to_contain_text(
                "结果未知" if row.get("uncertain") else "发送失败"
            )
            fits_screen(page)
            pane.locator("summary").click()
            expect(pane).to_have_count(0)
        (EVIDENCE / (name + ".json")).write_text(
            json.dumps(
                {
                    "width": width,
                    "tenant": "jc",
                    "actor": "fde",
                    "version": 1,
                    "job": job,
                    "calls": 6,
                    "ids": [r["id"] for r in source],
                    "states": [r["status"] for r in source],
                    "alerts": visible,
                    "opened": [r["id"] for r in failed],
                    "refreshed": True,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    assert len(attempts) == len(set(attempts)) == 4 and len(recipients.posted) == 1
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM replay_outbox").fetchone()[0] == 4
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.replay.notify' AND resource=?",
                (first,),
            ).fetchone()[0]
            == 2
        )
