"""Find a rejected delivery outside the latest 100 without contacting the receiver again."""

import json
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect, load
from tests.next import test_replay_confirmation_handoff as ui
from tests.next.test_optimization_evidence import EVIDENCE
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.test_replay_history_closure import extend_history

recipients = ui.recipients
no_email = ui.no_email


@pytest.mark.parametrize("width", [390, 1440])
def test_replay_receipt_beyond_first_hundred_is_recoverable_after_reload(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    page = logged_page(width=width, height=880)
    base, _ = ui.reviewed(page, fdg_url)
    attempts = []

    def reject(channel, message, key):
        attempts.append(key)
        raise replay_notify._Rejected

    monkeypatch.setattr(replay_notify, "_post", reject)
    ui.create_form(page)
    _, job = ui.approve(page, button(page, "创建并运行"), base)
    ident = job["id"]
    expect(page.get_by_role("alert").filter(has_text="拒绝")).to_have_count(
        1, timeout=20000
    )
    dbpath = tmp_path / "browser.sqlite3"
    with connect(dbpath, write=True) as db:
        (first,) = db.execute(
            "SELECT id FROM replay_outbox WHERE job=? AND actor='fde' AND status='failed'",
            (ident,),
        ).fetchall()
        original = first[0]
        history = extend_history(db, ident, original, 100)
    path = base + "/" + ident

    def detail(r):
        return r.url.split("?")[0] == path and r.request.method == "GET"

    with page.expect_response(detail) as response:
        page.reload()
    data = response.value.json()
    assert len(data["deliveries"]) == 100 and data["task"]["summary"]["calls"] == 6
    panel = page.locator("section").filter(
        has=page.get_by_role("heading", name="结果通知")
    )
    expect(panel.get_by_role("heading")).to_contain_text("101 条", timeout=2500)
    cursor = history[0]
    reads = []
    writes = []

    def record(req):
        if req.url.startswith(path) and req.method == "POST":
            writes.append(req.url)

    page.on("request", record)

    def transient(route):
        params = parse_qs(urlsplit(route.request.url).query)
        if params.get("delivery_before") == [cursor]:
            reads.append(params)
            if len(reads) == 1:
                route.fulfill(status=503, json={"detail": "合成暂时不可用"})
                return
        route.continue_()

    page.route("**/replays/" + ident + "?*", transient)
    button(page, "更早投递").click()
    expect(page.get_by_text("合成暂时不可用", exact=False)).to_be_visible()
    with connect(dbpath, write=True) as db:
        (latest,) = extend_history(db, ident, original, 1, "concurrent")
    expect(panel.get_by_role("heading")).to_contain_text("102 条", timeout=8500)
    expect(panel.locator("details")).to_have_count(1)
    assert len(reads) >= 2
    expect(panel.get_by_text("102–102 / 102")).to_be_visible()
    button(page, "查看投递详情").click()
    receipt = page.locator("#replay-receipt-" + original)
    expect(receipt).to_have_attribute("open", "")
    expect(receipt).to_contain_text(original)
    expect(panel).not_to_contain_text(latest)
    fits_screen(page)
    name = f"round35-history-{width}"
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    page.screenshot(path=EVIDENCE / (name + ".png"), animations="disabled")
    page.reload()
    expect(panel.locator("details")).to_have_count(1)
    expect(panel).to_contain_text(original)
    button(page, "较新投递").click()
    expect(panel.locator("details")).to_have_count(100)
    expect(panel.get_by_text("2–101 / 102")).to_be_visible()
    search = page.get_by_label("完整投递编号", exact=True)
    search.fill("delivery_not_here")
    button(page, "按编号查找").click()
    expect(panel).to_contain_text("未找到可查看的投递")
    expect(panel.locator("details")).to_have_count(0)
    search.fill(original)
    with page.expect_response(
        lambda r: detail(r) and "delivery_id=" + original in r.url
    ) as match:
        button(page, "按编号查找").click()
    assert [d["id"] for d in match.value.json()["deliveries"]] == [original]
    page.reload()
    expect(panel.get_by_role("alert")).to_contain_text(original)
    expect(panel.locator("details")).to_have_count(1)
    button(page, "返回最新投递").click()
    expect(panel.get_by_text("1–100 / 102")).to_be_visible()
    expect(panel.locator("details").first).to_have_id("replay-receipt-" + latest)
    fits_screen(page)
    # A stale link must offer a way back and never fall through to another record.
    with page.expect_response(
        lambda r: detail(r) and "delivery_before=delivery_gone" in r.url
    ) as stale:
        page.goto(
            page.url.split("/latest/")[0] + "/delivery_before/delivery_gone/all/0"
        )
    assert stale.value.status == 409
    expect(page.get_by_text("投递记录已变化", exact=False)).to_be_visible()
    expect(page.locator("details[id^=replay-receipt]")).to_have_count(0)
    button(page, "返回最新投递").click()
    expect(panel.get_by_text("1–100 / 102")).to_be_visible()
    with connect(dbpath) as db:
        rows = dict(
            db.execute(
                "SELECT status,count(*) FROM replay_outbox WHERE job=? AND actor='fde' GROUP BY status",
                (ident,),
            )
        )
        stored = db.execute(
            "SELECT tenant,project,ver,actor,doc FROM replay_jobs WHERE id=?", (ident,)
        ).fetchone()
        assert tuple(stored[:4]) == ("jc", data["task"]["project_id"], 1, "fde")
        assert load(stored["doc"])["summary"] == data["task"]["summary"]
    assert rows == {"sent": 101, "failed": 1} and len(attempts) == 1 and not writes
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(
            dict(
                width=width,
                tenant="jc",
                actor="fde",
                project=stored["project"],
                version=1,
                job=ident,
                original=original,
                latest=latest,
                counts=rows,
                seeded=101,
                initial_total=101,
                total=102,
                reads=len(reads),
                retry=503,
                invalid_cursor=409,
                attempts=len(attempts),
                extra_writes=writes,
                reloaded=True,
                calls=6,
                verdict=data["task"]["verdict"],
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_history_rechecks_late_acceptance_on_return_without_resending(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width
):
    from functools import partial
    from threading import Event
    from time import monotonic, sleep

    from fdg import replay_engine

    page = logged_page(width=width, height=880)
    base, _ = ui.reviewed(page, fdg_url)
    ui.create_form(page)
    dbpath = tmp_path / "browser.sqlite3"
    receive = replay_notify._post
    arrived, release = Event(), Event()

    def hold(*args):
        receive(*args)
        arrived.set()
        assert release.wait(45)

    monkeypatch.setattr(replay_notify, "_post", hold)
    name = f"round41-history-{width}"
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    panel = page.locator("section").filter(
        has=page.get_by_role("heading", name="结果通知")
    )
    try:
        _, job = ui.approve(page, button(page, "创建并运行"), base)
        ident = job["id"]
        path = base + "/" + ident
        expect(page.get_by_text("评测报告", exact=True)).to_be_visible(timeout=20000)
        assert arrived.wait(8)
        with connect(dbpath, write=True) as db:
            (row,) = db.execute(
                """SELECT id FROM replay_outbox WHERE job=? AND actor='fde'
                   AND channel_id='slot' AND status='sending'""",
                (ident,),
            ).fetchall()
            original = row[0]
            assert (
                db.execute(
                    "UPDATE replay_outbox SET updated='2000' WHERE id=?",
                    (original,),
                ).rowcount
                == 1
            )
        run = partial(replay_engine.deliver_once, partial(connect, dbpath))
        assert run() and not run()
        with connect(dbpath, write=True) as db:
            history = extend_history(db, ident, original, 100)
        page.reload()
        expect(panel.get_by_text("1–100 / 101")).to_be_visible()
        held, writes, reads = [], [], []

        def record(req):
            if req.url.split("?")[0] == path and req.method == "GET":
                reads.append(parse_qs(urlsplit(req.url).query))
            if req.url.startswith(path) and req.method == "POST":
                writes.append(req.method)

        page.on("request", record)
        page.route("**/replays/" + ident + "?*", lambda r: held.append(r), times=1)
        with page.expect_request(lambda r: "delivery_before=" in r.url):
            button(page, "更早投递").click()
        until = monotonic() + 2
        while not held and monotonic() < until:
            page.wait_for_timeout(20)
        assert len(held) == 1
        assert reads[0]["delivery_before"] == [history[0]]
        stale = panel.locator("details").count()
        held[0].continue_()
        expect(panel.get_by_text("101–101 / 101")).to_be_visible()
        receipt = page.locator("#replay-receipt-" + original)
        expect(receipt.locator("summary")).to_contain_text("结果未知")
        expect(panel.get_by_role("alert")).to_contain_text(original)
        receipt.scroll_into_view_if_needed()
        page.screenshot(path=EVIDENCE / (name + "-pending.png"), animations="disabled")
    finally:
        release.set()
    until = monotonic() + 8
    while True:
        with connect(dbpath) as db:
            status = db.execute(
                "SELECT status FROM replay_outbox WHERE id=?",
                (original,),
            ).fetchone()[0]
        if status == "sent":
            break
        assert monotonic() < until
        sleep(0.03)
    with connect(dbpath, write=True) as db:
        (newest,) = extend_history(db, ident, original, 1, "newer")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    try:
        expect(receipt.locator("summary")).to_contain_text("已发送", timeout=2500)
    finally:
        page.screenshot(path=EVIDENCE / (name + "-returned.png"), animations="disabled")
    assert len(reads) >= 2 and reads[-1] == reads[0]
    assert stale == 0, "查询上一页期间不能保留前一页的投递详情"
    expect(panel.get_by_text("102–102 / 102")).to_be_visible()
    expect(panel.get_by_role("alert")).to_have_count(0)
    expect(panel.locator("details")).to_have_count(1)
    expect(panel).not_to_contain_text(newest)
    expect(panel).not_to_contain_text("结果未知")
    fits_screen(page)
    page.reload()
    expect(receipt.locator("summary")).to_contain_text("已发送")
    expect(panel.get_by_text("102–102 / 102")).to_be_visible()
    button(page, "返回最新投递").click()
    expect(panel.locator("details").first).to_have_id("replay-receipt-" + newest)
    assert not run() and len(recipients.posted) == 1 and not writes
    with connect(dbpath) as db:
        saved = db.execute(
            "SELECT tenant,ver,actor,doc FROM replay_jobs WHERE id=?", (ident,)
        ).fetchone()
        assert tuple(saved[:3]) == ("jc", 1, "fde")
        report = load(saved["doc"])
        assert report["summary"]["calls"] == 6
        assert (
            db.execute(
                "SELECT count(*) FROM replay_outbox WHERE job=? AND actor='fde' AND status='sent'",
                (ident,),
            ).fetchone()[0]
            == 102
        )
    (EVIDENCE / (name + ".json")).write_text(
        json.dumps(
            {
                "width": width,
                "job": ident,
                "tenant": "jc",
                "actor": "fde",
                "version": 1,
                "receipt": original,
                "cursor": history[0],
                "latest": newest,
                "stale": stale,
                "before": "uncertain",
                "after": "sent",
                "totals": [101, 102],
                "mock_calls": 1,
                "real_messages": 0,
                "writes": writes,
                "requests": reads,
                "calls": 6,
                "verdict": report["verdict"],
            },
            indent=2,
        )
    )
