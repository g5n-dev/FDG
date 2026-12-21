"""Find a shared case outside the latest forty proposals, even after a revision."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_surface_confirmation import (
    CONFIRM,
    DRAFT,
    KNOWN,
    cases,
    prepare,
)
from tests.browser.test_surface_receipt_handoff import MODE, OUT
from tests.test_dashboard_review_closure import add_manager
from tests.test_surface_history_closure import seed_history


@pytest.mark.parametrize("width", [390, 1440])
def test_deep_card_history_recovers_shared_case_after_revision_and_interruption(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    author = logged_page(width=width)
    sid, ident = prepare(author, fdg_url, "HISTORY-26")
    author.get_by_label("问题依据").fill(DRAFT)
    with author.expect_response("**/api/surfaces/*/actions") as confirmed:
        button(author, CONFIRM).click()
    cid = confirmed.value.json()["case_id"]
    expect(author.locator("#surface")).to_contain_text("问题单已创建")
    with connect(path, write=True) as db:
        newer = seed_history(db, 40)[::-1]
    desk = logged_page("second-fde", width=width)
    go(desk, fdg_url, "ai", "AI 委托")
    history = desk.locator("section").filter(
        has=desk.get_by_role("heading", name="界面草稿与回执")
    )
    links = history.locator('a[href^="#ai/"]')
    expect(links).to_have_count(40)
    assert not history.locator(f'a[href^="#ai/{ident}"]').count()
    expect(button(history, "下一页")).to_be_visible(timeout=1600)
    with connect(path, write=True) as db:
        extra = seed_history(db, 1)[0]
        assert (
            db.execute(
                "UPDATE samples SET revision=2 WHERE id=? AND revision=1 AND tenant='jc'",
                (sid,),
            ).rowcount
            == 1
        )
    writes = []
    desk.on(
        "request",
        lambda req: writes.append(req.method) if req.method != "GET" else None,
    )
    reads = []

    def interrupt(route):
        reads.append(route.request.url.split("?")[1])
        if len(reads) == 1:
            return route.fulfill(status=503, json={"detail": "合成网络中断"})
        route.continue_()

    desk.route("**/api/delegates?*", interrupt)
    button(history, "下一页").click()
    expect(history).to_contain_text("暂时无法读取", timeout=2000)
    button(history, "重试读取").click()
    expect(links).to_have_count(1)
    assert reads[:2] == ["surface_before=" + newer[-1]] * 2
    expect(links).to_contain_text(sid)
    fits(desk)
    desk.reload()
    expect(links).to_have_count(1)
    expect(links).to_contain_text(sid)
    button(history, "上一页").click()
    expect(links).to_have_count(40)
    assert links.evaluate_all("rows=>rows.map(a=>a.hash.split('/')[1])") == newer
    button(history, "下一页").click()
    expect(links).to_have_count(1)
    with desk.expect_response("**/api/surfaces/" + ident) as old:
        links.click()
    assert old.value.status == 409 and KNOWN not in old.value.text()
    host = desk.locator("#surface")
    expect(host).to_contain_text("样本已从修订 1 更新至 2")
    expect(button(desk, CONFIRM)).to_have_count(0)
    expect(links).to_have_count(1)
    host.scroll_into_view_if_needed()
    fits(desk)
    stem = OUT / f"round26-card-{MODE}-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    desk.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    host.locator(f'a[href="#cases/{cid}"]').click()
    expect(desk.locator(".wb-view")).to_contain_text(DRAFT)
    desk.reload()
    expect(desk.locator(".wb-view")).to_contain_text(DRAFT)
    desk.go_back()
    expect(host).to_contain_text(cid)
    expect(links).to_have_count(1)
    button(history, "查看最新").click()
    expect(links).to_have_count(40)
    assert links.first.get_attribute("href") == "#ai/" + extra
    assert cases(tmp_path, sid) == [(cid, DRAFT)] and not writes
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='agent.confirm' AND resource=?",
                (ident,),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute("SELECT count(*) FROM surfaces WHERE tenant='jc'").fetchone()[0]
            == 42
        )
    dashboard = desk.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(p for p in dashboard["portfolio"] if p["id"] == "jc")["open"] == 1
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "author": "fde",
                "reader": "second-fde",
                "sample": sid,
                "card": ident,
                "case": cid,
                "source_revision": 1,
                "current_revision": 2,
                "visible_cards": 42,
                "concurrent_insert": extra,
                "boundary": newer[-1],
                "interrupted": 503,
                "requests": reads,
                "old_response": 409,
                "open": 1,
                "audits": 1,
                "writes": writes,
                "reloaded": True,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_hidden_history_boundary_and_empty_tail_keep_unsent_reason(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        oldest = seed_history(db, 1, "MC-03")[0]
        older = seed_history(db, 1)[0]
        boundary = seed_history(db, 1, "MC-02")[0]
        newest = seed_history(db, 39)[-1]

    def hide(sample):
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id=? AND tenant='jc'",
                    (sample,),
                ).rowcount
                == 1
            )

    desk = logged_page(width=width)
    go(desk, fdg_url, "ai/" + newest, "AI 委托")
    history = desk.locator("#ai-history")
    links = history.locator('a[href^="#ai/"]')
    expect(links).to_have_count(40)
    assert links.last.get_attribute("href") == "#ai/" + boundary
    reason = desk.get_by_label("问题依据")
    reason.fill(DRAFT)
    writes = []
    desk.on(
        "request",
        lambda req: writes.append(req.method) if req.method != "GET" else None,
    )
    hide("MC-02")
    with desk.expect_response(
        "**/api/delegates?surface_before=" + boundary
    ) as rejected:
        button(history, "下一页").click()
    assert rejected.value.status == 404
    expect(history).to_contain_text("翻页位置已失效")
    expect(links).to_have_count(0)
    expect(reason).to_have_value(DRAFT)
    button(history, "查看最新").click()
    expect(links).to_have_count(40)
    assert links.last.get_attribute("href") == "#ai/" + older
    hide("MC-03")
    with desk.expect_response("**/api/delegates?surface_before=" + older) as empty:
        button(history, "下一页").click()
    assert empty.value.ok and empty.value.json()["surfaces"] == []
    expect(history).to_contain_text("这一页已无记录")
    expect(reason).to_have_value(DRAFT)
    fits(desk)
    stem = OUT / f"round26-card-{MODE}-empty-{width}"
    OUT.mkdir(exist_ok=True, parents=True)
    desk.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    button(history, "查看最新").click()
    expect(links).to_have_count(40)
    expect(button(history, "下一页")).to_have_count(0)
    expect(reason).to_have_value(DRAFT)
    assert oldest not in history.inner_html() and boundary not in history.inner_html()
    assert not writes and cases(tmp_path, "MC-01") == []
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "selected": newest,
                "unavailable": 404,
                "hidden": [boundary, oldest],
                "empty_after": older,
                "latest_count": 40,
                "draft_preserved": True,
                "writes": writes,
            },
            indent=2,
        )
    )
