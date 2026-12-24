"""One real assignment from dispatch through edits, reassignment and aggregate counts."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch, seal

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
DATE = "[data-answer='0']"
DRAFT = "**/invite/*/draft"


def dispatch(logged_page, fdg_url, width):
    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    assert campaign["received"] == 0 and campaign["required"] == 2
    expert = logged_page(campaign["packets"][0]["expert"], width=width)
    doc = claim(expert)
    assert doc["revision"] == 0 and doc["questions"][0]["draft"] == {}
    return fde, expert, campaign


def record(page, step, width, report):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"round19-draft-{MODE}-{step}-{width}"
    page.screenshot(path=path.with_suffix(".png"), animations="disabled")
    path.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )


def hold_first_request(page, pattern=DRAFT):
    held = []

    def pause(route):
        if held:
            return route.fallback()
        held.append(route)

    # Keep interception active when the first acknowledgement is released.
    # The status read or next PUT can race teardown of a one-shot route.
    page.route(pattern, pause)
    return held


def writes(db, packet):
    return [
        r[0]
        for r in db.execute(
            "SELECT action FROM events WHERE tenant='jc' AND resource=? AND action IN ('reviews.save','reviews.submit') ORDER BY id",
            (packet,),
        )
    ]


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("in_flight", [False, True])
def test_reload_can_be_cancelled_until_latest_answer_is_saved(
    logged_page, fdg_url, width, in_flight
):
    _, page, _ = dispatch(logged_page, fdg_url, width)
    prompts = []

    def stay(dialog):
        prompts.append(dialog.type)
        dialog.dismiss()

    page.on("dialog", stay)
    sent = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.url.endswith("/draft") else None,
    )
    if in_flight:
        page.clock.install()
        held = hold_first_request(page)
        with page.expect_request(DRAFT):
            fill(page, "周六")
            page.clock.fast_forward(1000)
        expect(page.locator("[data-status]")).to_have_text("保存中…")
        (route,) = held
        first = route.fetch()
        assert first.ok and first.json()["revision"] == 1
        page.locator(DATE).fill("周日")
        page.clock.fast_forward(1300)
        assert len(sent) == 1
    else:
        fill(page, "周日")
        assert not sent

    with page.expect_event("dialog", timeout=2500):
        page.evaluate("location.reload()")
    assert prompts == ["beforeunload"]
    expect(page.locator(DATE)).to_have_value("周日")
    if in_flight:
        route.fulfill(response=first)
    # After reload the page re-saves the dirty answer through a debounce and a
    # round trip; on the loaded free runner that can exceed the 5s default
    # (PR run 50833849913, [True-390] stayed at "有未保存的更改"). Widen only
    # this status assertion; the text and the revision checks are unchanged.
    #
    # PR run 50886286138 stayed at "有未保存的更改" for the full 30s on
    # [True-1440], while all four parameters pass locally. A status that never
    # moves is not slowness: either the re-save request never left the page, or
    # it left and is still held. Print which one before asserting, so the next
    # failure names its own cause instead of reporting only the stale text.
    try:
        expect(page.locator("[data-status]")).to_have_text("草稿已保存", timeout=30000)
    except AssertionError:
        print(
            f"\n[draft] status stuck at "
            f"{page.locator('[data-status]').inner_text()!r}; "
            f"url={page.url!r}; draft_posts={len(sent)}; "
            f"revisions={[body.get('revision') for body in sent]}; "
            f"held={len(held) if in_flight else 0}"
        )
        raise
    assert [body["revision"] for body in sent] == ([0, 1] if in_flight else [0])
    assert list(sent[-1]["answers"].values())[0]["expected"]["日期"] == "周日"
    page.reload()
    expect(page.locator(DATE)).to_have_value("周日")
    assert prompts == ["beforeunload"]


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("action", ["exit", "next"])
def test_edit_while_saving_survives_exit_and_inspection(
    logged_page, fdg_url, tmp_path, width, action
):
    fde, page, campaign = dispatch(logged_page, fdg_url, width)
    held = hold_first_request(page)
    sent = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.url.endswith("/draft") else None,
    )
    fill(page, "周六")
    with page.expect_request(DRAFT):
        page.locator(f"[data-{action}]").click()
    expect(page.locator("[data-status]")).to_have_text("保存中…")
    (route,) = held
    saved = route.fetch()
    page.locator(DATE).fill("周日")
    page.locator("[data-reason]").fill("第二次核对，顺延一天。")
    assert saved.ok and saved.json()["revision"] == 1
    # Verify that the second edit really reached the server before waiting for
    # the task list. Do not let a lost write look like a missing Open button.
    with page.expect_response(
        lambda response: response.request.method == "PUT"
        and response.url.endswith("/draft")
        and response.request.post_data_json["revision"] == 1,
        timeout=15000,
    ) as second:
        route.fulfill(response=saved)
    assert second.value.ok and second.value.json()["revision"] == 2
    if action == "exit":
        expect(page).to_have_url(fdg_url + "/#tasks", timeout=15000)
        page.locator("[data-open]").first.click(timeout=15000)
        expect(page.locator(DATE)).to_have_value("周日", timeout=2300)
        expect(page.locator("[data-reason]")).to_have_value("第二次核对，顺延一天。")
        page.locator("[data-next]").click()
    expect(page.locator(".rev-result")).to_contain_text(
        "第二次核对，顺延一天。", timeout=2300
    )
    expect(page.locator(".rev-result")).to_contain_text("周日")
    assert list(sent[0]["answers"].values())[0]["expected"]["日期"] == "周六"
    assert list(sent[1]["answers"].values())[0]["expected"]["日期"] == "周日"
    assert [r["revision"] for r in sent[:2]] == [0, 1]
    with page.expect_response("**/submit") as response:
        page.locator("[data-final]").click()
    assert response.value.ok
    code = page.locator(".rev-receipt code").inner_text()
    page.reload()
    expect(page.locator(".rev-receipt code")).to_have_text(code)
    fde.reload()
    expect(fde.locator(".rev-checks")).to_contain_text("1 / 2")
    packet = campaign["packets"][0]["id"]
    with connect(tmp_path / "browser.sqlite3") as db:
        row = db.execute(
            """SELECT p.status,p.revision,p.receipt,x.answer FROM rev_packets p
            JOIN rev_slots x ON x.tenant=p.tenant AND x.packet=p.id WHERE p.tenant='jc' AND p.id=?""",
            (packet,),
        ).fetchone()
        assert row[0] == "submitted" and row[2] == code
        answer = json.loads(row[3])
        assert (
            answer["reason"] == "第二次核对，顺延一天。"
            and answer["expected"]["日期"] == "周日"
        )
        history = writes(db, packet)
        assert history == ["reviews.save"] * len(sent) + ["reviews.submit"]
    record(
        page,
        action,
        width,
        dict(
            tenant="jc",
            campaign=campaign["id"],
            packet=packet,
            changes=["周六", "周日"],
            stored=answer["expected"],
            revision=row[1],
            audit=history,
            received=1,
            required=2,
        ),
    )


@pytest.mark.parametrize("stalled", ["draft", "status"])
def test_stalled_save_rechecks_committed_revision_before_saving_newer_edits(
    logged_page, fdg_url, tmp_path, stalled
):
    _, page, campaign = dispatch(logged_page, fdg_url, 390)
    page.clock.install()
    blocked = "**/invite/*/" + stalled
    held = hold_first_request(page, blocked)
    sent = []
    page.on(
        "request",
        lambda r: sent.append(r.post_data_json) if r.url.endswith("/draft") else None,
    )
    page.on("dialog", lambda dialog: dialog.dismiss())
    fill(page, "周六")
    with page.expect_request(blocked):
        page.locator("[data-exit]").click()
    expect(page.locator("[data-status]")).to_have_text("保存中…")
    (route,) = held
    if stalled == "draft":
        # The server committed the write but its acknowledgement never arrives.
        assert route.fetch().json()["revision"] == 1
    page.locator(DATE).fill("周日")
    with page.expect_event("dialog"):
        page.evaluate("location.reload()")
    expect(page.locator("[data-status]")).to_have_text("有未保存的更改")
    assert len(sent) == 1

    # The timeout itself must initiate a read-only recovery.
    with page.expect_response("**/api/reviews/invite/*") as check:
        page.clock.fast_forward(15100)
    assert check.value.json()["revision"] == 1
    route.abort("failed")
    expect(page).to_have_url(fdg_url + "/#tasks")
    page.locator("[data-open]").first.click()
    expect(page.locator(DATE)).to_have_value("周日")
    assert [body["revision"] for body in sent] == [0, 1]
    packet = campaign["packets"][0]["id"]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert writes(db, packet) == ["reviews.save", "reviews.save"]


@pytest.mark.parametrize("width", [390, 1440])
def test_draft_conflict_read_failure_can_recover_without_silent_overwrite(
    logged_page, fdg_url, tmp_path, width
):
    fde, page, campaign = dispatch(logged_page, fdg_url, width)
    peer = logged_page(campaign["packets"][0]["expert"])
    peer.locator("[data-open]").first.click()
    expect(peer.locator(DATE)).to_be_visible()
    fill(peer, "周六")
    expect(peer.locator("[data-status]")).to_have_text("草稿已保存")
    page.route(
        "**/api/reviews/invite/*",
        lambda r: r.fulfill(status=503, json={"detail": "合成回读中断"}),
        times=1,
    )
    fill(page, "周日")
    with page.expect_response(DRAFT) as conflict:
        page.locator("[data-exit]").click()
    assert conflict.value.status == 409
    expect(page.locator(".rev-error")).to_contain_text("合成回读中断")
    expect(page.locator(DATE)).to_have_value("周日")
    retry = page.get_by_role("button", name="重新核对草稿", exact=True)
    expect(retry).to_be_visible(timeout=1300)
    retry.click()
    expect(page.locator("[data-take]")).to_be_visible()
    page.locator(".rev-info summary").click()
    expect(page.locator(".rev-info details")).to_contain_text("周六")
    packet = campaign["packets"][0]["id"]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert writes(db, packet) == ["reviews.save"]
    record(
        page,
        "conflict",
        width,
        dict(
            campaign=campaign["id"],
            packet=packet,
            status=[409, 503, 200],
            writes=1,
            local="周日",
            remote="周六",
        ),
    )
    page.locator("[data-keep]").click()
    expect(page.locator("[data-status]")).to_have_text("草稿已保存")
    page.reload()
    expect(page.locator(DATE)).to_have_value("周日")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert writes(db, packet) == ["reviews.save", "reviews.save"]
    fde.reload()
    expect(fde.locator(".rev-checks")).to_contain_text("0 / 2")


@pytest.mark.parametrize("width", [390, 1440])
def test_reassignment_during_delayed_save_retires_old_editor_before_inspection(
    logged_page, fdg_url, tmp_path, width
):
    fde, page, campaign = dispatch(logged_page, fdg_url, width)
    paused = hold_first_request(page)
    fill(page, "周六")
    with page.expect_request(DRAFT):
        page.locator("[data-next]").click()
    expect(page.locator("[data-status]")).to_have_text("保存中…")
    (route,) = paused
    old = route.fetch()
    fde.locator('[data-move="0"]').click()
    fde.locator(".rev-modal select").select_option("expert3")
    with fde.expect_response("**/actions") as move:
        fde.locator(".rev-modal [data-confirm]").click()
    assert move.value.json() == {"count": 1}
    assert old.ok and old.json()["revision"] == 1
    route.fulfill(response=old)
    expect(page.get_by_text("此答卷已停止访问", exact=True)).to_be_visible(timeout=2100)
    expect(
        page.locator("[data-answer],[data-final],[data-bound],.rev-result")
    ).to_have_count(0)
    page.locator("[data-back]").click()
    expect(page.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    new = logged_page("expert3", width=width)
    fresh = claim(new)
    assert fresh["revision"] == 0 and fresh["questions"][0]["draft"] == {}
    fill(new, "周日")
    seal(new)
    receipt = new.locator(".rev-receipt code").inner_text()
    new.reload()
    expect(new.locator(".rev-receipt code")).to_have_text(receipt)
    with fde.expect_response("**/reviews/campaigns") as read:
        fde.reload()
    (report,) = read.value.json()["items"]
    assert (
        report["id"] == campaign["id"]
        and report["received"] == 1
        and report["effective"] == report["required"] == 2
        and not report["shortfall"]
    )
    expect(fde.locator(".rev-checks")).to_contain_text("1 / 2")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        rows = db.execute(
            """SELECT expert,status,revision,receipt FROM rev_packets WHERE tenant='jc' AND campaign=? ORDER BY rowid""",
            (campaign["id"],),
        ).fetchall()
        assert (
            [r[1] for r in rows] == ["replaced", "invited", "submitted"]
            and not rows[0][3]
            and rows[2][3] == receipt
        )
        assert writes(db, campaign["packets"][0]["id"]) == ["reviews.save"]
        db.execute(
            """INSERT INTO users SELECT 'r19-summary','r19-summary','合成汇总员',password_hash,1 FROM users WHERE id='fde'"""
        )
        db.execute("INSERT INTO memberships VALUES ('jc','r19-summary','fde_summary')")
    totals = logged_page("r19-summary", width=width)
    expect(totals.locator("[data-summary] .rev-stat strong")).to_have_text(
        ["1", "1", "0"]
    )
    with totals.expect_response("**/reviews/summary") as counts:
        totals.reload()
    summary = counts.value.json()
    assert summary == {"campaigns": 1, "pending": 1, "submitted": 1, "conflicts": 0}
    expect(totals.locator("[data-summary] .rev-stat strong")).to_have_text(
        ["1", "1", "0"]
    )
    expect(totals.locator(".wb-view")).not_to_contain_text("MC-01")
    record(
        totals,
        "moved",
        width,
        dict(
            tenant="jc",
            campaign=report["id"],
            states=[list(r[:3]) for r in rows],
            required=report["required"],
            received=report["received"],
            shortfall=report["shortfall"],
            summary=summary,
        ),
    )


@pytest.mark.parametrize("committed", [True, False])
def test_lost_draft_response_needs_read_only_recovery_before_retry(
    logged_page, fdg_url, tmp_path, committed
):
    width = 390 if committed else 1440
    fde, page, campaign = dispatch(logged_page, fdg_url, width)
    packet = campaign["packets"][0]["id"]
    calls = []
    page.on(
        "request",
        lambda r: calls.append(r.post_data_json) if r.url.endswith("/draft") else None,
    )

    def lose(route):
        if committed:
            assert route.fetch().json()["revision"] == 1
        route.abort("failed")

    page.route(DRAFT, lose, times=1)
    page.route(
        "**/api/reviews/invite/*",
        lambda r: r.fulfill(status=503, json={"detail": "合成回读中断"}),
        times=1,
    )
    fill(page, "周日")
    with page.expect_request(DRAFT):
        page.locator("[data-exit]").click()
    retry = page.get_by_role("button", name="重新核对草稿", exact=True)
    expect(retry).to_be_visible(timeout=1800)
    expect(page.locator("[data-exit]")).to_be_disabled()
    expect(page.locator(DATE)).to_have_value("周日")
    with page.expect_response("**/api/reviews/invite/*") as check:
        retry.click()
    assert check.value.json()["revision"] == int(committed)
    assert len(calls) == 1
    with connect(tmp_path / "browser.sqlite3") as db:
        assert writes(db, packet) == ["reviews.save"] * int(committed)
    expect(page.locator("[data-exit]")).to_be_enabled()
    expect(page.locator("[data-status]")).to_have_text(
        "草稿已保存" if committed else "草稿尚未保存"
    )
    record(
        page,
        "recovered" if committed else "absent",
        width,
        dict(
            tenant="jc",
            campaign=campaign["id"],
            writes=len(calls),
            persisted=int(committed),
            held="周日",
        ),
    )
    page.locator("[data-exit]").click()
    page.locator("[data-open]").first.click()
    expect(page.locator(DATE)).to_have_value("周日")
    assert len(calls) == (1 if committed else 2)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert writes(db, packet) == ["reviews.save"]
    fde.reload()
    expect(fde.locator(".rev-checks")).to_contain_text("0 / 2")


@pytest.mark.parametrize("width", [390, 1440])
def test_dispatch_refresh_and_selected_campaign_never_fall_back_to_newest(
    logged_page, fdg_url, width
):
    fde = logged_page(width=width)

    def send(page, sid, title):
        page.goto(fdg_url + "/#reviews/" + sid)
        page.locator("#rev-title").fill(title)
        return launch(page)

    old = send(fde, "MC-01", "原活动")
    other = send(logged_page(width=width), "LC-07", "另一活动")
    assert other["id"] != old["id"]
    selected = fde.locator(".rev-campaign[aria-pressed=true]")
    expect(selected).to_contain_text("原活动")
    fde.reload()
    expect(selected).to_contain_text("原活动", timeout=2500)
    expect(fde.locator(".rev-checks")).to_contain_text("MC-01")
    assert fde.url.endswith("#reviews/progress/" + old["id"])
    fde.goto(fdg_url + "/#reviews")
    fde.locator(".rev-campaign").filter(has_text="原活动").click()
    expect(selected).to_contain_text("原活动")
    fde.reload()
    expect(selected).to_contain_text("原活动", timeout=2500)
    expect(fde.locator(".rev-checks")).to_contain_text("MC-01")
    assert fde.url.endswith("#reviews/progress/" + old["id"])
    record(
        fde,
        "pinned",
        width,
        dict(selected=old["id"], other=other["id"], sample="MC-01"),
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_partial_sheet_conflict_discloses_other_answers_before_combining(
    logged_page, fdg_url, tmp_path, width
):
    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/select/new")
    for i in range(2, 6):
        fde.locator(f"input[name=expert][value='{i}']").uncheck()
    campaign = launch(fde)
    packet = next(p for p in campaign["packets"] if p["count"] >= 2)
    page = logged_page(packet["expert"], width=width)
    doc = claim(page)
    assert len(doc["questions"]) >= 2
    sibling = logged_page(packet["expert"])
    sibling.goto(page.url)

    def missing(p, reason):
        p.locator("[data-outcome]").select_option("missing")
        p.locator("[data-reason]").fill(reason)

    missing(sibling, "另一窗口第一题")
    sibling.locator("[data-next]").click()
    expect(sibling.locator("h1").last).to_contain_text("第 2 /")
    missing(sibling, "另一窗口第二题")
    sibling.locator("[data-exit]").click()
    expect(sibling.locator("[data-open]").first).to_be_visible()
    missing(page, "本窗口第一题")
    with page.expect_response(DRAFT) as conflict:
        page.locator("[data-exit]").click()
    assert conflict.value.status == 409
    keep = page.locator("[data-keep]")
    expect(keep).to_be_visible()
    page.locator(".rev-info summary").click()
    expect(page.locator(".rev-info details")).to_contain_text("另一窗口第二题")
    label = keep.inner_text()
    with page.expect_response(DRAFT) as saving:
        keep.click()
    assert saving.value.ok
    expect(page.locator("[data-status]")).to_have_text("草稿已保存")
    page.locator("[data-next]").click()
    expect(page.locator("h1").last).to_contain_text("第 2 /")
    before_reload = page.locator("[data-reason]").input_value()
    page.reload()
    expect(page.locator("[data-reason]")).to_have_value("另一窗口第二题")
    assert before_reload == "另一窗口第二题"
    assert "合并" in label and "1 题" in label
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT answer FROM rev_slots WHERE tenant='jc' AND packet=? ORDER BY ordinal",
            (packet["id"],),
        ).fetchall()
        reasons = [json.loads(x[0])["reason"] for x in rows[:2]]
        assert reasons == ["本窗口第一题", "另一窗口第二题"]
        assert "reviews.submit" not in writes(db, packet["id"])
    record(
        page,
        "combined",
        width,
        dict(
            campaign=campaign["id"],
            packet=packet["id"],
            reasons=reasons,
            decision=label,
            before=before_reload,
            after=page.locator("[data-reason]").input_value(),
        ),
    )
