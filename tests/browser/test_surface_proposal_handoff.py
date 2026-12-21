"""A lost proposal response must not create a second card after another reviewer acts."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_surface_confirmation import CONFIRM, DRAFT, cases
from tests.browser.test_surface_receipt_handoff import MODE, OUT
from tests.test_dashboard_review_closure import add_manager


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_proposal_recovers_peers_original_case_across_revision(
    logged_page, fdg_url, tmp_path, width
):
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        add_manager(db)
    first = logged_page(width=width)
    go(first, fdg_url, "ai", "AI 委托")
    sid = "MC-01"
    first.locator("#propose select[name=sample_id]").select_option(sid)
    path = fdg_url + "/api/agent/invoke"
    generate = button(first, "生成受控界面")
    saved = []

    def lose(route):
        res = route.fetch()
        assert res.ok
        saved.append(res.json()["id"])
        route.fulfill(status=503, json={"detail": "合成响应中断"})

    first.route(path, lose, times=1)
    with first.expect_response(path) as lost:
        generate.click()
    assert lost.value.status == 503 and len(saved) == 1
    original = saved[0]
    history = first.locator("#ai-history")
    expect(button(history, "查看最新")).to_be_visible(timeout=1500)
    with first.expect_response("**/api/delegates") as refreshed:
        button(history, "查看最新").click()
    assert refreshed.value.ok and refreshed.value.request.method == "GET"
    expect(history.locator(f"a[href='#ai/{original}']")).to_be_visible()
    expect(first.locator("#propose")).to_contain_text("原操作号")
    colleague = logged_page("second-fde", width=width)
    go(colleague, fdg_url, "ai", "AI 委托")
    colleague.locator(f"#ai-history a[href='#ai/{original}']").click()
    colleague.get_by_label("问题依据").fill(DRAFT)
    with colleague.expect_response("**/surfaces/*/actions") as action:
        button(colleague, CONFIRM).click()
    assert action.value.ok
    cid = action.value.json()["case_id"]
    expect(colleague.locator("#surface")).to_contain_text("问题单已创建")
    assert cases(tmp_path, sid) == [(cid, DRAFT)]
    with connect(dbfile, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id=? AND revision=1",
                (sid,),
            ).rowcount
            == 1
        )
    with first.expect_response(path) as retry:
        generate.click()
    assert retry.value.ok
    returned = retry.value.json()["id"]
    with connect(dbfile) as db:
        cards = [
            tuple(r)
            for r in db.execute(
                "SELECT id,source_revision FROM surfaces WHERE tenant='jc' AND sample_id=? ORDER BY rowid",
                (sid,),
            )
        ]
        confirmations = [
            tuple(r)
            for r in db.execute(
                "SELECT resource,actor FROM events WHERE tenant='jc' AND action='agent.confirm'"
            )
        ]
    card = first.locator("#surface")
    expect(card).not_to_be_empty()
    fits(first)
    OUT.mkdir(parents=True, exist_ok=True)
    name = OUT / f"round29-card-{MODE}-{width}"
    card.scroll_into_view_if_needed()
    first.screenshot(path=name.with_suffix(".png"), animations="disabled")
    details = {
        "tenant": "jc",
        "sample": sid,
        "card": original,
        "returned": returned,
        "cards": cards,
        "case": cid,
        "confirmations": confirmations,
        "editor": "fde",
        "reviewer": "second-fde",
        "responses": [503, 200],
        "same_request": lost.value.request.post_data_json
        == retry.value.request.post_data_json,
        "can_confirm_again": button(first, CONFIRM).count() > 0,
        "real_messages": 0,
    }
    name.with_suffix(".json").write_text(json.dumps(details, indent=2))
    assert cards == [(original, 1)] and returned == original
    assert details["same_request"] and not details["can_confirm_again"]
    assert confirmations == [(original, "second-fde")]
    expect(card).to_contain_text("样本已从修订 1 更新至 2")
    card.locator(f"a[href='#cases/{cid}']").click()
    expect(first.locator(".wb-view")).to_contain_text(DRAFT)
    first.reload()
    expect(first.locator(".wb-view")).to_contain_text(DRAFT)
    assert cases(tmp_path, sid) == [(cid, DRAFT)]
    stats = first.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(p for p in stats["portfolio"] if p["id"] == "jc")["open"] == 1
    assert [c["id"] for c in stats["cases"]] == [cid]
    details.update(open_cases=1, refreshed=True)
    name.with_suffix(".json").write_text(json.dumps(details, indent=2))
    fits(first)


@pytest.mark.parametrize("abandon", [False, True])
def test_unwritten_proposal_does_not_retry_until_reviewer_decides(
    logged_page, fdg_url, tmp_path, abandon
):
    page = logged_page(width=390)
    go(page, fdg_url, "ai", "AI 委托")
    path = fdg_url + "/api/agent/invoke"
    btn = button(page, "生成受控界面")
    form = page.locator("#propose")
    form.locator("select[name=sample_id]").select_option("MC-01")
    instruction = form.locator("input[name=instruction]")
    instruction.fill("只核对预约凭证")
    page.route(
        path,
        lambda route: route.fulfill(status=503, json={"detail": "合成写前中断"}),
        times=1,
    )
    with page.expect_response(path) as failed:
        btn.click()
    assert failed.value.status == 503
    expect(form).to_contain_text("原操作号", timeout=1500)
    expect(instruction).to_be_disabled()
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute("SELECT count(*) FROM surfaces WHERE tenant='jc'").fetchone()[0]
            == 0
        )
    if abandon:
        button(page, "放弃重试并修改").click()
        expect(instruction).to_be_enabled()
        instruction.fill("另行核对新的证据")
    with page.expect_response(path) as result:
        btn.click()
    assert result.value.ok
    a, b = failed.value.request.post_data_json, result.value.request.post_data_json
    assert (a["operation_id"] == b["operation_id"]) is not abandon
    assert (a["arguments"] == b["arguments"]) is not abandon
    expect(page.get_by_label("问题依据")).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute("SELECT count(*) FROM surfaces WHERE tenant='jc'").fetchone()[0]
            == 1
        )
    assert not cases(tmp_path, "MC-01")
    fits(page)


def test_pending_proposal_cannot_redirect_a_reviewer_after_leaving(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    go(page, fdg_url, "ai", "AI 委托")
    path = fdg_url + "/api/agent/invoke"
    page.evaluate("""() => {
      const send = window.fetch;
      const gate = new Promise(resolve => window.resumeCard = resolve);
      window.fetch = async (...args) => {
        const res = await send(...args);
        if (!res.url.endsWith('/api/agent/invoke')) return res;
        const body = await res.json();
        res.json = async () => { window.cardReady = true; await gate; return body };
        return res;
      };
    }""")
    with page.expect_response(path) as created:
        button(page, "生成受控界面").click()
    assert created.value.ok
    page.wait_for_function("window.cardReady === true")
    expect(button(page, "生成受控界面")).to_be_disabled(timeout=1500)
    page.locator("#propose").evaluate("form=>form.requestSubmit()")
    go(page, fdg_url, "connections", "数据接入与工具")
    page.evaluate("""async () => {
      window.resumeCard();
      await new Promise(resolve=>requestAnimationFrame(()=>requestAnimationFrame(resolve)));
    }""")
    expect(
        page.get_by_role("heading", name="数据接入与工具", exact=True)
    ).to_be_visible()
    assert page.url.endswith("#connections")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute("SELECT count(*) FROM surfaces WHERE tenant='jc'").fetchone()[0]
            == 1
        )


def test_invalid_proposal_ack_waits_for_visibility_before_reusing_original(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    go(page, fdg_url, "ai", "AI 委托")
    form = page.locator("#propose")
    form.locator("select[name=sample_id]").select_option("MC-01")
    path = fdg_url + "/api/agent/invoke"
    btn = button(page, "生成受控界面")
    original = []

    def truncate(route):
        reply = route.fetch()
        assert reply.ok
        original.append(reply.json()["id"])
        route.fulfill(status=200, json={"state": "pending_confirmation"})

    page.route(path, truncate, times=1)
    with page.expect_response(path) as lost:
        btn.click()
    assert lost.value.ok and len(original) == 1
    expect(form).to_contain_text("原操作号")
    assert page.url.endswith("#ai")
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    with page.expect_response(path) as denied:
        btn.click()
    assert denied.value.status == 404 and original[0] not in denied.value.text()
    expect(form).to_contain_text("无权访问", timeout=1500)
    expect(form).to_contain_text("原操作号")
    expect(page.locator("#surface form")).to_have_count(0)
    assert denied.value.request.post_data_json == lost.value.request.post_data_json
    with connect(dbfile, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_remove(meta,'$.holdout') WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    with page.expect_response(path) as recovered:
        btn.click()
    assert recovered.value.ok and recovered.value.json()["id"] == original[0]
    assert recovered.value.request.post_data_json == lost.value.request.post_data_json
    expect(page.get_by_label("问题依据")).to_be_visible()
    with connect(dbfile) as db:
        assert (
            db.execute("SELECT count(*) FROM surfaces WHERE tenant='jc'").fetchone()[0]
            == 1
        )
    assert not cases(tmp_path, "MC-01")
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_stalled_history_preserves_pending_proposal_and_retries_read_only(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "ai", "AI 委托")
    assert bool(page.locator('script[src*="/_next/"]').count()) == (MODE == "next")
    path = fdg_url + "/api/agent/invoke"
    history_url = fdg_url + "/api/delegates"
    history = page.locator("#ai-history")
    proposal = page.locator("#propose")
    search = page.locator("#ai-lookup input")
    generate = button(page, "生成受控界面")
    proposal.locator("[name=sample_id]").select_option("MC-01")
    instruction = proposal.locator("[name=instruction]")
    instruction.fill("核对合成预约的原始回执")
    created, writes, reads, held, cancelled = [], [], [], [], []

    def observe(request):
        if request.url == path:
            writes.append(request.post_data_json)
        if request.url == history_url:
            reads.append(request.method)

    def lose(route):
        response = route.fetch()
        assert response.ok
        created.append(response.json()["id"])
        route.fulfill(status=503, json={"detail": "合成回包丢失"})

    def stall(route):
        held.append(route)
        page.evaluate("console.debug('history-read-held')")

    page.on("request", observe)
    page.on(
        "requestfailed",
        lambda request: (
            cancelled.append(request.url) if request.url == history_url else None
        ),
    )
    page.route(path, lose, times=1)
    with page.expect_response(path) as lost:
        generate.click()
    assert lost.value.status == 503 and len(created) == len(writes) == 1
    expect(proposal).to_contain_text("原操作号")
    page.clock.install()
    page.route(history_url, stall, times=1)
    with page.expect_console_message(
        lambda m: m.text == "history-read-held", timeout=4000
    ):
        button(history, "查看最新").click()
    expect(search).to_be_disabled()
    expect(history).to_contain_text("正在读取草稿与回执")
    assert reads == ["GET"] and len(held) == 1
    page.clock.fast_forward(20000)
    retry = button(history, "重试读取")
    try:
        expect(retry).to_be_visible(timeout=1800)
        # Every suggested action must still be available on the stalled page.
        missing_latest = (
            "「查看最新」" in proposal.inner_text()
            and not button(history, "查看最新").is_visible()
        )
        height = retry.bounding_box()["height"]
        assert not missing_latest and height >= 44, (missing_latest, height)
        expect(search).to_be_enabled()
        expect(history).to_contain_text("超时")
        expect(proposal).to_contain_text("原操作号")
        expect(instruction).to_be_disabled()
        expect(instruction).to_have_value("核对合成预约的原始回执")
    finally:
        if folder := os.getenv("FDG_SURFACE_HISTORY_SHOTS"):
            page.screenshot(
                path=Path(folder) / f"{MODE}-{width}.png",
                animations="disabled",
                full_page=True,
            )
        # Release the synthetic route only after recording the browser cancellation.
        cancelled_by_client = cancelled.copy()
        held[0].abort()
    assert cancelled_by_client == [history_url] and len(writes) == len(reads) == 1
    fits(page)
    with page.expect_response(history_url) as recovered:
        retry.press("Enter")
    assert recovered.value.ok and reads == ["GET", "GET"] and len(writes) == 1
    expect(history.locator(f"a[href='#ai/{created[0]}']")).to_be_visible()
    expect(proposal).to_contain_text("原操作号")
    with page.expect_response(path) as original:
        generate.click()
    assert original.value.ok and original.value.json()["id"] == created[0]
    assert len(writes) == 2 and writes[0] == writes[1]
    expect(page.get_by_label("问题依据")).to_be_visible()
    page.reload()
    expect(page.locator("#surface")).to_contain_text(created[0])
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT id,sample_id,source_revision FROM surfaces WHERE tenant='jc'"
            )
        ] == [(created[0], "MC-01", 1)]
        assert (
            db.execute(
                "SELECT count(*) FROM agent_ops WHERE tenant='jc' AND op=?",
                (writes[0]["operation_id"],),
            ).fetchone()[0]
            == 1
        )
    assert not cases(tmp_path, "MC-01") and len(writes) == 2
    fits(page)
