"""Confirm the displayed destination through the real replay and scheduling UI."""

import re
import time

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect, load
from tests.next import test_metric_confirmation_handoff as metric
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo

recipients = metric.recipients
NAME = "合成值班群"


@pytest.fixture(autouse=True)
def no_email(monkeypatch):
    def reject(*_args, **_kwargs):
        pytest.fail("Email must not be used")

    monkeypatch.setattr(replay_notify, "_email", reject)


def reviewed(page, url):
    open_demo(page, url)
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url.split("?")[0].endswith("/replays")
    ) as listing:
        page.get_by_role("link", name="评测任务", exact=True).click()
    assert listing.value.ok
    target = next(c for c in listing.value.json()["channels"] if c["id"] == "slot")
    assert target["mode"] == "live" and target["name"] == NAME
    assert "synthetic-" not in str(target)
    return listing.value.url.split("?")[0], target["confirmation_id"]


def create_form(page):
    button(page, "新建回放任务").click()
    page.get_by_label("任务名称", exact=True).fill("合成回放确认")
    page.get_by_role("checkbox", name=re.compile(NAME)).check()


def approve(page, control, url, *, change=None, expected=200):
    seen = []

    def accept(dialog):
        seen.append(dialog.message)
        if change:
            change()
        dialog.accept()

    page.once("dialog", accept)
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url == url
    ) as reply:
        control.click()
    res = reply.value
    assert len(seen) == 1 and NAME in seen[0]
    assert res.request.headers["x-tenant"] == "jc"
    assert res.status == expected, res.text()
    data = res.request.post_data_json
    assert data["confirm_live"] is True and "synthetic-" not in str(data)
    return data, res.json()


def delivered(page, count=1):
    expect(button(page, "刷新任务详情")).to_be_visible()
    expect(page.locator('[data-task-status="completed"]')).to_be_visible(timeout=20000)
    sent = (
        page.locator("details summary").filter(has_text=NAME).filter(has_text="已发送")
    )
    expect(sent).to_have_count(count, timeout=15000)
    expect(page.get_by_text("评测报告", exact=True)).to_be_visible()


def panel_for(page):
    return page.get_by_role("heading", name="定时评测").locator(
        "xpath=ancestor::section[1]"
    )


def db_plans(tmp_path):
    with connect(tmp_path / "browser.sqlite3") as db:
        return [
            tuple(x)
            for x in db.execute("""SELECT s.id,s.template,s.enabled,r.revision,s.last_job FROM replay_schedules s
         JOIN replay_schedule_receipts r ON r.schedule=s.id WHERE s.tenant='jc' AND s.actor='fde' AND s.ver=1""")
        ]


def test_confirming_replaced_direct_recipient_cannot_enqueue_task(
    recipients, logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    base, token = reviewed(page, fdg_url)
    create_form(page)
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url.split("?")[0] == base,
        timeout=5000,
    ) as refreshed:
        body, reply = approve(
            page,
            button(page, "创建并运行"),
            base,
            change=recipients.change,
            expected=409,
        )
    assert "通知目标" in reply["detail"]
    assert body.get("confirmation_ids") == {"slot": token}
    with connect(tmp_path / "browser.sqlite3") as db:
        for table in ("replay_jobs", "replay_outbox", "replay_recipients"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0
    assert not recipients.posted
    expect(
        page.get_by_text(re.compile("通知目标|重新确认|重新选择")).first
    ).to_be_visible()
    fits_screen(page)
    screenshot(page, "round10-replay-ui-changed-direct-390")
    assert refreshed.value.ok
    current = next(c for c in refreshed.value.json()["channels"] if c["id"] == "slot")
    assert current["confirmation_id"] != token
    expect(page.get_by_label("任务名称", exact=True)).to_have_value("合成回放确认")
    checkbox = page.get_by_role("checkbox", name=re.compile(NAME))
    expect(checkbox).not_to_be_checked()
    checkbox.check()
    retry, task = approve(page, button(page, "创建并运行"), base)
    assert retry["confirmation_ids"] == {"slot": current["confirmation_id"]}
    assert retry["name"] == body["name"] and retry["checks"] == body["checks"]
    delivered(page)
    page.reload()
    delivered(page)
    assert [p[0] for p in recipients.posted] == ["replacement"]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute("SELECT id,tenant,actor,ver,status FROM replay_jobs")
        ] == [(task["id"], "jc", "fde", 1, "completed")]
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT job,actor,channel_id,status FROM replay_outbox"
            )
        ] == [(task["id"], "fde", "slot", "sent")]
    screenshot(page, "round10-replay-ui-reselected-direct-390")


@pytest.mark.parametrize("width", [390, 1440])
def test_replay_confirmation_survives_scheduling_and_rejects_rebinding_on_resume(
    recipients, logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=880)
    base, token = reviewed(page, fdg_url)
    create_form(page)
    args, task = approve(page, button(page, "创建并运行"), base)
    assert args["channels"] == ["slot"] and args["confirmation_ids"] == {"slot": token}
    tid = task["id"]
    delivered(page)
    page.reload()
    delivered(page)
    assert [p[0] for p in recipients.posted] == ["original"]
    with page.expect_response(base + "/schedules") as catalog:
        page.get_by_role("link", name="全部回放任务", exact=True).click()
    assert catalog.value.ok
    plans = catalog.value.json()
    assert plans["templates"][0]["id"] == tid and plans["templates"][0][
        "channel_ids"
    ] == ["slot"]
    panel = panel_for(page)
    button(panel, "新建计划").click()
    panel.get_by_label("模板任务").select_option(tid)
    panel.locator("input[name=minutes]").fill("60")
    panel.locator("input[name=first_at]").fill("2099-12-20T15:30")
    data, entry = approve(page, button(panel, "保存并启用"), base + "/schedules")
    sid = entry["id"]
    assert data["template_id"] == tid and data["confirmation_ids"] == {"slot": token}
    target = base + "/schedules/" + sid + "/toggle"
    with page.expect_response(target) as paused:
        button(panel, "暂停计划").click()
    assert paused.value.ok and not paused.value.request.post_data_json["enabled"]
    assert db_plans(tmp_path) == [(sid, tid, 0, 2, None)]
    stale, rejected = approve(
        page, button(panel, "恢复计划"), target, change=recipients.change, expected=409
    )
    assert stale["revision"] == 2 and stale["confirmation_ids"] == {"slot": token}
    assert "通知目标" in rejected["detail"]
    assert db_plans(tmp_path) == [(sid, tid, 0, 2, None)]
    assert [p[0] for p in recipients.posted] == ["original"]
    expect(button(panel, "恢复计划")).to_be_visible()
    expect(page.get_by_text("计划已暂停。", exact=True)).to_be_hidden(timeout=8000)
    expect(panel.get_by_role("alert")).to_contain_text("核对")
    fits_screen(page)
    screenshot(page, f"round10-replay-ui-rejected-{width}")
    with page.expect_response(base + "/schedules") as refresh:
        page.reload()
    new = next(x for x in refresh.value.json()["channels"] if x["id"] == "slot")[
        "confirmation_id"
    ]
    assert new != token
    current, _ = approve(page, button(panel, "恢复计划"), target)
    assert current["confirmation_ids"] == {"slot": new} and current["revision"] == 2
    assert db_plans(tmp_path) == [(sid, tid, 1, 3, None)]
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_schedules SET next_at='2000-01-01' WHERE id=? AND template=?",
                (sid, tid),
            ).rowcount
            == 1
        )
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline and len(recipients.posted) < 2:
        time.sleep(0.1)
    assert [p[0] for p in recipients.posted] == ["original", "replacement"]
    assert len({p[2] for p in recipients.posted}) == 2
    [(plan, parent, enabled, rev, child)] = db_plans(tmp_path)
    assert (plan, parent, enabled, rev) == (sid, tid, 1, 3)
    assert child and child != tid
    page.reload()
    recent = panel.get_by_role("link", name="最近任务", exact=True)
    expect(recent).to_have_attribute("href", re.compile("/replay/" + child + "$"))
    recent.click()
    expect(page).to_have_url(re.compile("/replay/" + child + "$"))
    delivered(page)
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute("""SELECT j.id,j.doc,o.channel_id,o.status FROM replay_jobs j JOIN replay_outbox o ON o.job=j.id
        WHERE j.tenant='jc' AND j.actor='fde' AND j.ver=1 AND o.actor=j.actor ORDER BY j.created""").fetchall()
        assert [(r[0], r[2], r[3]) for r in rows] == [
            (tid, "slot", "sent"),
            (child, "slot", "sent"),
        ]
        doc = load(rows[-1]["doc"])
        assert doc["source"] == "schedule" and doc["parent_id"] == tid
        assert doc["summary"]["calls"] == 6
        assert all(token not in r["doc"] and new not in r["doc"] for r in rows)
    fits_screen(page)
    screenshot(page, f"round10-replay-ui-recovered-{width}")
