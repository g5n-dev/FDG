"""A live catalog refresh cannot transfer a pending choice to a different group."""

import json
import re
from threading import Event

import pytest
from playwright.sync_api import expect

from fdg import replay_engine
from fdg.core import connect, load
from tests.next import test_replay_confirmation_handoff as ui
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen

recipients = ui.recipients
no_email = ui.no_email


@pytest.fixture
def hold_queue(monkeypatch):
    released = Event()
    claim = replay_engine._claim
    monkeypatch.setattr(
        replay_engine, "_claim", lambda db: claim(db) if released.is_set() else None
    )
    yield released
    released.set()


def catalog(response, base):
    return response.request.method == "GET" and response.url.split("?")[0] == base


def slot(response, task):
    assert response.ok
    data = response.json()
    assert [(x["id"], x["status"]) for x in data["items"]] == [(task, "queued")]
    return next(c for c in data["channels"] if c["id"] == "slot")


def record(page, mode, width, evidence):
    fits_screen(page)
    name = f"round21-replay-{mode}-{width}"
    screenshot(page, name)
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(evidence, indent=2, ensure_ascii=False)
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("mode", ["compose", "subscribe"])
def test_active_poll_does_not_retarget_a_pending_replay_choice(
    recipients, hold_queue, logged_page, fdg_url, tmp_path, mode, width
):
    page = logged_page(width=width)
    base, initial = ui.reviewed(page, fdg_url)
    button(page, "新建回放任务").click()
    page.get_by_label("任务名称", exact=True).fill("合成排队任务")
    with page.expect_response(base) as started:
        button(page, "创建并运行").click()
    assert started.value.ok
    task = started.value.json()["id"]
    with page.expect_response(lambda r: catalog(r, base)) as listing:
        page.get_by_role("link", name="全部回放任务", exact=True).click()
    old = slot(listing.value, task)
    assert old["confirmation_id"] == initial
    if mode == "compose":
        ui.create_form(page)
        target = page.get_by_role("checkbox", name=re.compile(ui.NAME))
        preview = page.get_by_role("checkbox", name=re.compile("飞书群机器人"))
        preview.check()
        send = button(page, "创建并运行")
    else:
        button(page, "管理订阅").click()
        target = page.get_by_label("通知渠道", exact=True)
        target.select_option("slot")
        page.get_by_label("通知条件", exact=True).select_option("attention")
        send = button(page, "添加订阅")
    # A real poll with fresh JSON objects but the same destination must be harmless.
    same = page.wait_for_event("response", predicate=lambda r: catalog(r, base))
    assert slot(same, task) == old
    expect(send).to_be_enabled()
    if mode == "compose":
        expect(target).to_be_checked()
    else:
        expect(target).to_have_value("slot")
    recipients.change()
    changed = page.wait_for_event("response", predicate=lambda r: catalog(r, base))
    current = slot(changed, task)
    assert current["confirmation_id"] != initial
    assert {**current, "confirmation_id": initial} == old
    # A later poll proves the changed catalog was consumed before we inspect it.
    again = page.wait_for_event("response", predicate=lambda r: catalog(r, base))
    assert slot(again, task) == current
    if mode == "compose":
        expect(target).not_to_be_checked(timeout=1200)
        expect(preview).to_be_checked()
        expect(page.get_by_label("任务名称", exact=True)).to_have_value("合成回放确认")
    else:
        expect(target).to_have_value("", timeout=1200)
        expect(page.get_by_label("通知条件", exact=True)).to_have_value("attention")
    expect(send).to_be_disabled()
    expect(page.get_by_text(re.compile("通知目标已变化"))).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM replay_jobs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM replay_subs").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM replay_outbox").fetchone()[0] == 0
    assert not recipients.posted
    note = dict(
        tenant="jc",
        actor="fde",
        version=1,
        queued=task,
        catalogs=["same", "changed", "changed"],
        writes_before_reselection=0,
    )
    record(page, mode + "-changed", width, note)
    if mode == "compose":
        target.check()
        sent, reply = ui.approve(page, send, base)
        assert sent["confirmation_ids"] == {"slot": current["confirmation_id"]}
        assert set(sent["channels"]) == {"preview-feishu", "slot"}
        hold_queue.set()
        ui.delivered(page)
        page.reload()
        ui.delivered(page)
        assert [p[0] for p in recipients.posted] == ["replacement"]
        with connect(tmp_path / "browser.sqlite3") as db:
            job = db.execute(
                "SELECT tenant,actor,ver,doc FROM replay_jobs WHERE id=?",
                (reply["id"],),
            ).fetchone()
            assert tuple(job[:3]) == ("jc", "fde", 1)
            summary = load(job["doc"])["summary"]
            assert summary["calls"] == 6
            rows = [
                list(x)
                for x in db.execute(
                    "SELECT channel_id,status FROM replay_outbox WHERE job=? ORDER BY channel_id",
                    (reply["id"],),
                )
            ]
            assert rows == [["preview-feishu", "preview"], ["slot", "sent"]]
        note.update(
            job=reply["id"], calls=summary["calls"], outbox=rows, simulated_calls=1
        )
    else:
        target.select_option("slot")
        sent, _ = ui.approve(page, send, base + "/subscriptions")
        assert sent["confirmation_id"] == current["confirmation_id"]
        assert sent["event"] == "attention"
        expect(button(page, "取消订阅")).to_be_visible()
        page.reload()
        button(page, "管理订阅").click()
        expect(button(page, "取消订阅")).to_have_count(1)
        with connect(tmp_path / "browser.sqlite3") as db:
            rows = [
                list(x)
                for x in db.execute(
                    "SELECT tenant,actor,ver,channel_id,event FROM replay_subs"
                )
            ]
            assert rows == [["jc", "fde", 1, "slot", "attention"]]
        assert not recipients.posted
        note.update(subscriptions=rows, simulated_calls=0)
    record(page, mode + "-reselected", width, note)


@pytest.mark.parametrize("width", [390, 1440])
def test_manual_choice_rechecks_on_refresh_and_unknown_survives_close(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    from fdg import replay_notify

    page = logged_page(width=width)
    base, first = ui.reviewed(page, fdg_url)
    button(page, "新建回放任务").click()
    page.get_by_label("任务名称", exact=True).fill("合成手动通知")
    with page.expect_response(base) as started:
        button(page, "创建并运行").click()
    assert started.value.ok
    task = started.value.json()["id"]
    expect(page.locator('[data-task-status="completed"]')).to_be_visible(timeout=20000)
    channel = page.get_by_label("通知渠道", exact=True)
    channel.select_option("slot")
    send = button(page, "手动通知")
    expect(send).to_be_enabled()
    recipients.change()
    with page.expect_response(base + "/" + task + "?*") as fresh:
        button(page, "刷新任务详情").click()
    assert fresh.value.ok
    entry = next(c for c in fresh.value.json()["channels"] if c["id"] == "slot")
    assert entry["confirmation_id"] != first and entry["name"] == ui.NAME
    expect(channel).to_have_value("", timeout=1200)
    expect(send).to_be_disabled()
    expect(page.get_by_text(re.compile("通知目标已变化"))).to_be_visible()
    assert not recipients.posted
    original = replay_notify._post

    def lost(*args):
        original(*args)
        raise TimeoutError

    monkeypatch.setattr(replay_notify, "_post", lost)
    channel.select_option("slot")
    sent, _ = ui.approve(page, send, base + "/" + task + "/notify")
    assert sent["confirmation_id"] == entry["confirmation_id"]
    href = page.url
    page.close()
    other = logged_page(width=width)
    other.goto(href)
    unknown = (
        other.locator("details summary")
        .filter(has_text=ui.NAME)
        .filter(has_text="结果未知")
    )
    expect(unknown).to_have_count(1, timeout=15000)
    other.get_by_label("通知渠道", exact=True).select_option("slot")
    expect(other.get_by_text(re.compile("上次投递结果未知"))).to_be_visible()
    prompts = []

    def dismiss(dialog):
        prompts.append(dialog.message)
        dialog.dismiss()

    other.once("dialog", dismiss)
    button(other, "手动通知").click()
    assert len(prompts) == 1 and "重复" in prompts[0]
    other.reload()
    expect(unknown).to_have_count(1)
    assert [p[0] for p in recipients.posted] == ["replacement"]
    with connect(tmp_path / "browser.sqlite3") as db:
        [row] = db.execute(
            """SELECT j.tenant,j.ver,j.actor,o.actor,o.channel_id,o.status,o.doc,o.operation
               FROM replay_outbox o JOIN replay_jobs j ON j.id=o.job WHERE o.job=?""",
            (task,),
        ).fetchall()
        assert tuple(row[:6]) == ("jc", 1, "fde", "fde", "slot", "failed")
        assert row["operation"] == "manual:" + sent["operation"]
        assert load(row["doc"])["uncertain"]
    record(
        other,
        "manual-reopened",
        width,
        dict(
            job=task,
            tenant="jc",
            actor="fde",
            version=1,
            simulated_calls=1,
            unknown=True,
            retry_cancelled=True,
        ),
    )
