"""The MC-01 draft, its exact receipt and the owner's queue across interruption."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.test_evaluation_preview_closure import fixture_rule

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
ACTION = "**/api/compare-surfaces/MC-01/actions"
CHECK = "**/api/compare-surfaces/MC-01/receipt?*"
RECHECK = "重新核对送审状态"


def draft(page, url, reason):
    go(page, url, "samples/MC-01/compare", "非盲对照 · MC-01")
    panel = page.locator("[data-compare-surface]")
    button(panel, "打开非盲对照卡").click()
    for label, value in [
        ("期望日期", "周日"),
        ("期望时刻", "09:00"),
        ("修订依据", reason),
    ]:
        panel.get_by_label(label).fill(value)
    return panel


def check_counts(tmp_path, total):
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM compare_submissions WHERE tenant='jc' AND sample_id='MC-01' AND status='pending_review'"
            ).fetchone()[0]
            == total
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='compare.review.submit'"
            ).fetchone()[0]
            == total
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_lost_write_recovered_after_rule_change_and_owner_reload(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    panel = draft(page, fdg_url, "周六顺延一天，保留原时刻")
    stored = []

    def lose(route):
        reply = route.fetch()
        assert reply.status == 200
        stored.append(reply.json()["receipt"])
        route.abort("failed")

    page.route(ACTION, lose)
    button(panel, "确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    assert len(stored) == 1
    rid = stored[0]["id"]
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        fixture_rule(db)
    button(panel, RECHECK).click()
    expect(panel).to_contain_text(rid, timeout=1800)
    expect(panel).to_contain_text("原文或规则已变化")
    expect(panel.locator("form")).to_have_count(0)
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    stem = OUT / f"round30-compare-{MODE}-{width}"
    panel.scroll_into_view_if_needed()
    page.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    button(panel, "打开当前版本").click()
    expect(panel.get_by_label("修订依据")).to_have_value("")
    expect(panel).not_to_contain_text(rid)
    owner = logged_page("owner", width=width)
    go(owner, fdg_url, "rubrics", "金标规则")
    queue = owner.locator("[data-compare-pending]")
    expect(queue).to_contain_text(rid)
    owner.reload()
    expect(queue).to_contain_text("原文或规则已变化")
    expect(queue.locator("article")).to_have_count(1)
    expect(queue).to_contain_text(rid)
    expect(queue).to_contain_text(stored[0]["reason"])
    fits(owner)
    assert len(stored) == 1
    check_counts(tmp_path, 1)
    stem.with_suffix(".json").write_text(
        json.dumps(
            dict(
                renderer=MODE,
                width=width,
                tenant="jc",
                sample="MC-01",
                receipt=rid,
                posts=len(stored),
                pending=1,
                audit=1,
                stale=True,
                owner_reload=True,
                new_draft_empty=True,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_other_tab_receipt_never_claims_or_discards_local_draft(
    logged_page, fdg_url, tmp_path, width
):
    first = logged_page(width=width)
    second = logged_page(width=width)
    a = draft(first, fdg_url, "同账号先送审")
    b = draft(second, fdg_url, "本页依据尚未送达")
    with first.expect_response(ACTION) as sent:
        button(a, "确认并送审").click()
    rid = sent.value.json()["receipt"]["id"]
    expect(a).to_contain_text(rid)
    with second.expect_response(ACTION) as conflict:
        button(b, "确认并送审").click()
    assert conflict.value.status == 409
    button(b, RECHECK).click()
    expect(b).to_contain_text(rid)
    for _ in range(2):
        expect(b.get_by_role("alert")).to_contain_text("本页内容未送审", timeout=1400)
        expect(b).to_contain_text("本页依据尚未送达")
        expect(b).to_contain_text("同账号先送审")
        expect(button(b, "确认并送审")).to_have_count(0)
        fits(second)
        button(b, RECHECK).click()
        expect(button(b, RECHECK)).to_be_enabled()
    check_counts(tmp_path, 1)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE id='MC-01' AND tenant='jc'"
        )
    button(b, RECHECK).click()
    expect(button(b, "打开非盲对照卡")).to_be_enabled()
    expect(b).not_to_contain_text(rid)
    expect(b).not_to_contain_text("本页依据尚未送达")


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_prewrite_failure_keeps_draft_through_empty_lookup_and_retry(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    panel = draft(page, fdg_url, "离线待核对")
    page.route(ACTION, lambda route: route.abort("failed"), times=1)
    button(panel, "确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    button(panel, RECHECK).click()
    expect(button(panel, RECHECK)).to_be_enabled()
    expect(panel.get_by_label("修订依据")).to_have_value("离线待核对", timeout=1400)
    check_counts(tmp_path, 0)
    expect(panel).to_contain_text("未查到送审记录")
    button(panel, "确认并送审").click()
    expect(panel).to_contain_text("只读回执")
    check_counts(tmp_path, 1)
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_other_content_in_success_packet_needs_exact_read(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    panel = draft(page, fdg_url, "未改写的原依据")
    captured = []

    def wrong(route):
        reply = route.fetch()
        assert reply.status == 200
        captured.append(reply.json()["receipt"]["id"])
        route.fulfill(
            response=reply,
            json=json.loads(reply.text().replace("未改写的原依据", "误配的其他依据")),
        )

    page.route(ACTION, wrong)
    button(panel, "确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认", timeout=1900)
    expect(panel).not_to_contain_text("误配的其他依据")
    page.route(
        CHECK, lambda r: r.fulfill(status=503, json={"detail": "稍后核对"}), times=1
    )
    button(panel, RECHECK).click()
    expect(panel.get_by_role("alert")).to_contain_text("待确认")
    expect(panel.get_by_label("修订依据")).to_have_value("未改写的原依据")
    button(panel, RECHECK).click()
    expect(panel).to_contain_text(captured[0])
    expect(panel).to_contain_text("未改写的原依据")
    assert len(captured) == 1
    check_counts(tmp_path, 1)
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_compare_well_formed_ack_without_persistence_is_not_a_receipt(
    logged_page, fdg_url, tmp_path, width
):
    from fdg.compare_surface import _closed

    page = logged_page(width=width)
    panel = draft(page, fdg_url, "确认未入库")
    intercepted = []

    def acknowledge_only(route):
        event = route.request.post_data_json["action"]
        scope = event["surfaceId"]
        intercepted.append(scope)
        receipt = dict(
            id="review_" + "a" * 20,
            status="pending_review",
            revision=1,
            normalized_weekday="SUN",
            **{k: event["context"][k] for k in ("weekday", "time", "reason")},
        )
        route.fulfill(
            status=200,
            json={
                "receipt": receipt,
                "messages": [
                    {
                        "version": "1.0",
                        "updateDataModel": {
                            "surfaceId": scope,
                            "path": "/review",
                            "value": receipt,
                        },
                    },
                    {
                        "version": "1.0",
                        "updateComponents": {
                            "surfaceId": scope,
                            "components": _closed(receipt),
                        },
                    },
                ],
            },
        )

    # Keep routing active through the immediate read-back. In Chromium a
    # one-shot handler can be removed while the real GET is starting.
    page.route(CHECK, lambda route: route.fallback())
    page.route(ACTION, acknowledge_only, times=1)
    with page.expect_response(CHECK, timeout=15000) as read:
        button(panel, "确认并送审").click()
    assert len(intercepted) == 1 and read.value.json()["receipt"] is None
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    expect(panel).not_to_contain_text("只读回执")
    check_counts(tmp_path, 0)
    button(panel, RECHECK).click()
    expect(panel).to_contain_text("未查到送审记录")
    expect(panel.get_by_label("修订依据")).to_have_value("确认未入库")
    button(panel, "确认并送审").click()
    expect(panel).to_contain_text("只读回执")
    check_counts(tmp_path, 1)
    fits(page)
