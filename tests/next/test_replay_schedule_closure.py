"""A lost response must not turn one human request into two schedules."""

from datetime import datetime

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo


@pytest.fixture(autouse=True)
def no_destinations(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)


def plan(page, url):
    open_demo(page, url)
    page.get_by_role("link", name="评测任务", exact=True).click()
    button(page, "新建回放任务").click()
    page.get_by_label("任务名称", exact=True).fill("合成回放八号")
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/replays")
    ) as task:
        button(page, "创建并运行").click()
    assert task.value.ok, task.value.text()
    assert task.value.request.post_data_json["channels"] == []
    tid = task.value.json()["id"]
    expect(page.get_by_text("已完成", exact=True).first).to_be_visible(timeout=18000)
    page.get_by_role("link", name="全部回放任务", exact=True).click()
    panel = page.get_by_role("heading", name="定时评测").locator(
        "xpath=ancestor::section[1]"
    )
    button(panel, "新建计划").click()
    panel.get_by_label("模板任务").select_option(tid)
    panel.locator("input[name=minutes]").fill("60")
    panel.locator("input[name=first_at]").fill("2099-12-20T15:30")
    return panel, task.value.url + "/schedules", tid


def stored(tmp_path):
    with connect(tmp_path / "browser.sqlite3") as db:
        return [
            dict(row)
            for row in db.execute(
                "SELECT id,template,minutes,operation,next_at,enabled FROM replay_schedules"
            )
        ]


def lose_reply(page, url, fail_recheck=False):
    posts = []

    def intercept(route):
        if route.request.method == "POST":
            sent = route.fetch()
            assert sent.ok, sent.text()
            posts.append((route.request.post_data_json, sent.json()["id"]))
            route.fulfill(status=503, json={"detail": "合成回执丢失"})
        elif fail_recheck:
            route.fulfill(status=503, json={"detail": "合成回查暂不可用"})
        else:
            route.continue_()

    page.route(url, intercept)
    return posts


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_schedule_reply_recovers_existing_plan_before_any_edit(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    panel, url, tid = plan(page, fdg_url)
    posts = lose_reply(page, url)
    button(panel, "保存并启用").click()
    expect(button(panel, "暂停计划")).to_be_visible(timeout=2500)
    expect(panel.locator("input[name=first_at]")).to_have_count(0)
    assert len(posts) == 1
    args, sid = posts[0]
    rows = stored(tmp_path)
    assert len(rows) == 1 and rows[0]["id"] == sid and rows[0]["template"] == tid
    assert rows[0]["operation"] == args["operation"] and rows[0]["minutes"] == 60
    assert datetime.fromisoformat(rows[0]["next_at"]) == datetime.fromisoformat(
        args["first_at"]
    )
    expect(panel).to_contain_text("已核对")
    fits_screen(page)
    screenshot(page, "round8-ui-recovered-" + str(width))
    page.unroute(url)
    page.reload()
    expect(button(panel, "暂停计划")).to_have_count(1)
    with page.expect_response(url + "/" + sid + "/toggle") as toggle:
        button(panel, "暂停计划").click()
    assert toggle.value.ok and toggle.value.request.post_data_json["revision"] >= 1
    expect(button(panel, "恢复计划")).to_be_visible()
    assert stored(tmp_path)[0]["enabled"] == 0
    page.reload()
    with page.expect_response(url + "/" + sid + "/toggle") as resume:
        button(panel, "恢复计划").click()
    assert resume.value.ok
    assert (
        resume.value.request.post_data_json["revision"]
        > toggle.value.request.post_data_json["revision"]
    )
    expect(button(panel, "暂停计划")).to_have_count(1)
    assert len(stored(tmp_path)) == 1 and stored(tmp_path)[0]["enabled"] == 1


def test_schedule_recheck_failure_cannot_duplicate_a_plan(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    panel, url, _ = plan(page, fdg_url)
    posts = lose_reply(page, url, True)
    button(panel, "保存并启用").click()
    expect(panel.get_by_role("alert")).to_contain_text("合成", timeout=2500)
    field = panel.locator("input[name=first_at]")
    if field.count() and field.is_enabled():
        field.fill("2099-12-21T11:00")
        button(panel, "保存并启用").click()
        expect(panel).to_contain_text("合成回执丢失")
    assert len(posts) == len(stored(tmp_path)) == 1
    expect(field).to_be_disabled()
    expect(button(panel, "核对保存结果")).to_be_visible(timeout=1500)
    fits_screen(page)
    screenshot(page, "round8-ui-retry-390")
    page.unroute(url)
    button(panel, "核对保存结果").click()
    expect(button(panel, "暂停计划")).to_have_count(1)
    expect(panel).to_contain_text("已核对")
    assert len(posts) == len(stored(tmp_path)) == 1


def test_outdated_schedule_button_cannot_override_another_session(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    panel, url, _ = plan(page, fdg_url)
    button(panel, "保存并启用").click()
    expect(button(panel, "暂停计划")).to_be_visible()
    button(panel, "暂停计划").click()
    expect(button(panel, "恢复计划")).to_be_visible()
    peer = logged_page(width=1440)
    peer.goto(page.url)
    button(peer, "恢复计划").click()
    expect(button(peer, "暂停计划")).to_be_visible()
    button(peer, "暂停计划").click()
    expect(button(peer, "恢复计划")).to_be_visible()
    rows = stored(tmp_path)
    assert rows[0]["enabled"] == 0
    with page.expect_response(url + "/" + rows[0]["id"] + "/toggle") as conflict:
        button(panel, "恢复计划").click()
    assert conflict.value.status == 409
    expect(panel).to_contain_text("重新核对")
    expect(button(panel, "恢复计划")).to_be_visible()
    assert stored(tmp_path) == rows


def test_schedule_lost_before_write_only_retries_original_request_by_hand(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    panel, url, tid = plan(page, fdg_url)
    sent = []

    def drop_first(route):
        if route.request.method == "POST":
            sent.append(route.request.post_data_json)
            if len(sent) == 1:
                route.fulfill(status=503, json={"detail": "合成服务中断"})
                return
        route.continue_()

    page.route(url, drop_first)
    panel.locator("input[name=first_at]").fill("")
    button(panel, "保存并启用").click()
    retry = button(panel, "按原配置重试")
    expect(retry).to_be_visible(timeout=2500)
    assert not stored(tmp_path) and len(sent) == 1
    expect(panel.locator("input[name=minutes]")).to_be_disabled()
    retry.click()
    expect(button(panel, "暂停计划")).to_be_visible()
    assert sent[0] == sent[1] and len(sent) == 2
    assert len(stored(tmp_path)) == 1 and stored(tmp_path)[0]["template"] == tid


@pytest.mark.parametrize("width", [390, 1440])
def test_recovered_plan_runs_once_and_links_its_own_preview_and_report(
    logged_page, fdg_url, tmp_path, width
):
    """Follow one recovered browser submission through the real background workers."""
    import re
    import time

    page = logged_page(width=width)
    panel, url, tid = plan(page, fdg_url)
    button(page, "管理订阅").click()
    dialog = page.get_by_role("dialog", name="管理订阅")
    dialog.get_by_label("通知渠道", exact=True).select_option("preview-feishu")
    dialog.get_by_label("通知条件").select_option("all")
    button(dialog, "添加订阅").click()
    expect(button(dialog, "取消订阅")).to_be_visible()
    button(dialog, "关闭").click()
    posts = lose_reply(page, url)
    button(panel, "保存并启用").click()
    expect(button(panel, "暂停计划")).to_be_visible()
    page.unroute(url)
    assert len(posts) == 1
    body, sid = posts[0]
    database = tmp_path / "browser.sqlite3"
    # Advance only this synthetic plan's due time. The worker must do all other writes.
    with connect(database, write=True) as db:
        assert (
            db.execute(
                """UPDATE replay_schedules SET next_at='2000-01-01T00:00:00+00:00'
            WHERE id=? AND operation=? AND template=? AND last_job IS NULL""",
                (sid, body["operation"], tid),
            ).rowcount
            == 1
        )
    until = time.monotonic() + 20
    while time.monotonic() < until:
        with connect(database) as db:
            rows = db.execute(
                """SELECT j.id, j.actor, j.tenant, j.project, j.ver, o.channel_id, o.status
                FROM replay_schedules s JOIN replay_jobs j ON j.id=s.last_job
                AND j.tenant=s.tenant AND j.actor=s.actor AND j.project=s.project AND j.ver=s.ver
                JOIN replay_outbox o ON o.job=j.id AND o.actor=j.actor
                JOIN replay_subs b ON b.id=o.sub_id AND b.actor=o.actor AND b.channel_id=o.channel_id
                WHERE s.id=? AND j.status='completed' AND o.status='preview'""",
                (sid,),
            ).fetchall()
        if rows:
            break
        time.sleep(0.1)
    (row,) = rows
    assert row["id"] != tid and row["channel_id"] == "preview-feishu"
    assert row["actor"] == "fde" and row["ver"] == 1
    assert url.endswith(
        f"/projects/{row['project']}/contracts/{row['ver']}/replays/schedules"
    )
    page.reload()
    recent = panel.get_by_role("link", name="最近任务", exact=True)
    expect(recent).to_have_attribute("href", re.compile("/replay/" + row["id"] + "$"))
    with page.expect_response(
        lambda r: (
            r.request.method == "GET"
            and r.url.partition("?")[0]
            == url.removesuffix("/schedules") + "/" + row["id"]
        )
    ) as detail:
        recent.click()
    task = detail.value.json()["task"]
    assert task["source"] == "schedule" and task["parent_id"] == tid
    assert task["total"] == task["summary"]["calls"] == 6
    assert "共 6 通" in task["report"] and task["verdict"] != "pass"
    page.reload()
    expect(page.get_by_text("评测报告", exact=True)).to_be_visible()
    expect(page.locator("details summary").filter(has_text="仅预览")).to_have_count(1)
    fits_screen(page)
    screenshot(page, "round8-ui-receipt-" + str(width))
    receipt = (
        page.locator("details")
        .filter(has=page.locator("summary").filter(has_text="仅预览"))
        .last
    )
    receipt.locator("summary").click()
    expect(receipt.locator("p")).to_have_text(task["report"])
    report = page.get_by_text("评测报告", exact=True).locator("..").locator("p")
    expect(report).to_have_text(task["report"])
    fits_screen(page)
    screenshot(page, "replay-version-" + str(width))
    assert f"合同 V{row['ver']}" in task["report"]
    page.get_by_role("link", name="全部回放任务", exact=True).click()
    expect(button(panel, "暂停计划")).to_have_count(1)
    with connect(database) as db:
        assert db.execute("SELECT count(*) FROM replay_jobs").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM replay_outbox").fetchone()[0] == 1
        assert (
            db.execute(
                "SELECT count(*) FROM replay_members WHERE job=? AND output IS NOT NULL",
                (row["id"],),
            ).fetchone()[0]
            == 6
        )
