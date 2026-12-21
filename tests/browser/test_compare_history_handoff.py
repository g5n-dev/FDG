"""Reopen cross-version MC-01 receipts from an independent browser context."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_compare_receipt_handoff import (
    ACTION,
    MODE,
    OUT,
    check_counts,
    draft,
)
from tests.test_evaluation_preview_closure import fixture_rule

LOOK = "核对我的送审记录"
URL = "**/api/compare-surfaces/MC-01/history*"


def reopen(page, url):
    page.goto(url + "/#samples/MC-01/compare")
    panel = page.locator("[data-compare-surface]")
    expect(button(panel, LOOK)).to_be_visible(timeout=1500)
    return panel


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_history_after_tab_closure_does_not_substitute_the_new_card(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    reason = "上次已提交的原依据"
    panel = draft(page, fdg_url, reason)
    stored = []

    def lose(route):
        reply = route.fetch()
        assert reply.status == 200
        stored.append(reply.json()["receipt"])
        route.abort("failed")

    page.route(ACTION, lose, times=1)
    button(panel, "确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    assert len(stored) == 1
    rid = stored[0]["id"]
    check_counts(tmp_path, 1)
    page.close()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        fixture_rule(db)
    other = logged_page(width=width)
    posts = []
    other.on(
        "request", lambda r: posts.append(r.url) if r.url.endswith("/actions") else None
    )
    other.goto(fdg_url + "/#samples/MC-01/compare")
    p = other.locator("[data-compare-surface]")
    button(p, "打开非盲对照卡").click()
    expect(p.get_by_label("修订依据")).to_have_value("")
    expect(p).not_to_contain_text(rid)
    p.get_by_label("修订依据").fill("新版尚未提交")
    expect(button(p, LOOK)).to_be_visible(timeout=1500)
    with other.expect_response(URL) as response:
        button(p, LOOK).click()
    assert response.value.ok and response.value.request.method == "GET"
    items = response.value.json()["items"]
    assert len(items) == 1 and items[0]["receipt"] == stored[0] and items[0]["stale"]
    history = p.locator("[data-compare-history]")
    expect(history).to_contain_text(rid)
    expect(history).to_contain_text("原文或规则已变化")
    expect(history).to_contain_text("日期规则 v0")
    expect(history).to_contain_text(reason)
    expect(history).not_to_contain_text("新版尚未提交")
    expect(p.get_by_label("修订依据")).to_have_value("新版尚未提交")
    history.locator("summary").click()
    expect(history.get_by_text("B 原文", exact=False)).to_be_visible()
    fits(other)
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round32-compare-{MODE}-{width}"
    history.scroll_into_view_if_needed()
    other.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    other.reload()
    button(p, LOOK).click()
    expect(history).to_contain_text(rid)
    expect(p.locator("form")).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    with other.expect_response(URL) as denied:
        button(p, LOOK).click()
    assert denied.value.status == 404
    expect(p).not_to_contain_text(rid)
    expect(p).not_to_contain_text(reason)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',0) WHERE tenant='jc' AND id='MC-01'"
        )
    button(p, LOOK).click()
    expect(history).to_contain_text(rid)
    assert not posts
    owner = logged_page("owner", width=width)
    go(owner, fdg_url, "rubrics", "金标规则")
    queue = owner.locator("[data-compare-pending]")
    expect(queue).to_contain_text(rid)
    owner.reload()
    expect(queue.locator("article")).to_have_count(1)
    expect(queue).to_contain_text(rid)
    expect(queue).to_contain_text("原文或规则已变化")
    check_counts(tmp_path, 1)
    fits(owner)
    dest.with_suffix(".json").write_text(
        json.dumps(
            {
                "renderer": MODE,
                "width": width,
                "tenant": "jc",
                "sample": "MC-01",
                "role": "fde",
                "receipt": rid,
                "posts": 1,
                "submitted_rule": 0,
                "current_rule": 1,
                "stale": True,
                "draft_preserved": True,
                "after_reload": True,
                "denied": 404,
                "restored": True,
                "replayed_writes": len(posts),
                "pending": 1,
                "audit": 1,
                "owner_reload": True,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_history_does_not_claim_missing_submissions_or_failed_reads(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    secret = "从未提交成功的依据"
    panel = draft(page, fdg_url, secret)
    calls = []

    def abort(route):
        calls.append(route.request.method)
        route.abort("failed")

    page.route(ACTION, abort, times=1)
    button(panel, "确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    assert calls == ["POST"]
    assert secret not in page.evaluate("JSON.stringify([localStorage,sessionStorage])")
    page.close()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        fixture_rule(db)
    new = logged_page(width=width)
    p = reopen(new, fdg_url)
    new.route(
        URL,
        lambda route: route.fulfill(status=503, json={"detail": "合成故障"}),
        times=1,
    )
    with new.expect_response(URL) as failed:
        button(p, LOOK).click()
    assert failed.value.status == 503
    expect(p).to_contain_text("未能核对送审记录")
    expect(p).not_to_contain_text("未查到")
    with new.expect_response(URL) as checked:
        button(p, LOOK).click()
    assert checked.value.ok and checked.value.json()["items"] == []
    expect(p).to_contain_text("未查到本人送审记录")
    expect(p).not_to_contain_text(secret)
    button(p, "打开非盲对照卡").click()
    expect(p.get_by_label("修订依据")).to_have_value("")
    check_counts(tmp_path, 0)
    fits(new)


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_history_owner_does_not_credit_misbound_receipt(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    panel = draft(page, fdg_url, "已送审原依据")
    with page.expect_response(ACTION) as reply:
        button(panel, "确认并送审").click()
    rid = reply.value.json()["receipt"]["id"]
    expect(panel).to_contain_text(rid)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE compare_submissions SET receipt=json_set(receipt,'$.reason','错配依据') WHERE tenant='jc' AND sample_id='MC-01'"
            ).rowcount
            == 1
        )
    owner = logged_page("owner", width=width)
    go(owner, fdg_url, "rubrics", "金标规则")
    queue = owner.locator("[data-compare-pending]")
    expect(queue.locator("article")).to_have_count(1)
    expect(queue).not_to_contain_text("错配依据", timeout=800)
    expect(queue).to_contain_text("送审记录无法核实")
    expect(queue).not_to_contain_text(rid)
    fits(owner)
    check_counts(tmp_path, 1)
