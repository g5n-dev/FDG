"""The original card and receipt must survive a fresh device and a moving history."""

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
from tests.test_surface_history_closure import seed_history


@pytest.mark.parametrize("width", [390, 1440])
def test_relogin_exact_card_recovers_one_case_among_same_second_twins(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    first = logged_page(width=1440 if width == 390 else 390)
    sid, card = prepare(first, fdg_url, "LOOKUP-34")
    first.get_by_label("问题依据").fill(DRAFT)
    with first.expect_response("**/api/surfaces/*/actions") as action:
        button(first, CONFIRM).click()
    cid = action.value.json()["case_id"]
    expect(first.locator("#surface")).to_contain_text("问题单已创建")
    with connect(path, write=True) as db:
        other = seed_history(db, 41, sid)[-1]
        db.execute("UPDATE surfaces SET created_at='2026-01-01T00:00:00+00:00'")
    first.close()
    page = logged_page(width=width)
    writes = []
    page.on(
        "request",
        lambda req: writes.append(req.method) if req.method != "GET" else None,
    )
    go(page, fdg_url, "ai", "AI 委托")
    history = page.locator("#ai-history")
    links = history.locator('a[href^="#ai/"]')
    expect(links).to_have_count(40)
    assert not history.locator(f'a[href^="#ai/{card}"]').count()
    labels = links.all_inner_texts()
    assert len(set(labels)) == len(labels), "同秒同样本草稿无法通过界面区分"
    expect(links.first).to_contain_text(other)
    links.first.click()
    reason = page.get_by_label("问题依据")
    reason.fill("另一张卡的未提交依据")
    lookup = page.get_by_label("完整卡号", exact=True)
    find = button(page, "按卡号查找")
    lookup.fill("surface_" + "f" * 20)
    find.click()
    expect(history).to_contain_text("未找到可查看的草稿")
    expect(links).to_have_count(0)
    lookup.fill(card)
    api = fdg_url + "/api/delegates?surface_id=" + card
    page.route(
        api, lambda route: route.fulfill(status=503, json={"detail": "中断"}), times=1
    )
    find.click()
    expect(history).to_contain_text("暂时无法读取")
    with page.expect_response(api) as exact:
        button(history, "重试读取").click()
    records = exact.value.json()["surfaces"]
    assert [row["id"] for row in records] == [card]
    assert records[0]["sample_id"] == sid and records[0]["source_revision"] == 1
    expect(links).to_have_count(1)
    expect(links).to_contain_text(card)
    expect(reason).to_have_value("另一张卡的未提交依据")
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=2 WHERE tenant='jc' AND id=? AND revision=1",
                (sid,),
            ).rowcount
            == 1
        )
    with page.expect_response("**/api/surfaces/" + card) as stale:
        links.click()
    assert stale.value.status == 409 and KNOWN not in stale.value.text()
    detail = stale.value.json()["detail"]
    assert detail["case_id"] == cid and detail["surface_id"] == card
    host = page.locator("#surface")
    expect(host).to_contain_text("样本已从修订 1 更新至 2")
    expect(host).to_contain_text(card)
    expect(button(page, CONFIRM)).to_have_count(0)
    page.reload()
    expect(lookup).to_have_value(card)
    expect(links).to_have_count(1)
    expect(links).to_contain_text(card)
    expect(host).to_contain_text(cid)
    fits(page)
    host.scroll_into_view_if_needed()
    OUT.mkdir(exist_ok=True, parents=True)
    stem = OUT / f"round34-card-{MODE}-{width}"
    page.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    host.locator(f'a[href="#cases/{cid}"]').click()
    expect(page.locator(".wb-view")).to_contain_text(DRAFT)
    page.reload()
    expect(page.locator(".wb-view")).to_contain_text(DRAFT)
    page.go_back()
    expect(host).to_contain_text(cid)
    expect(links).to_have_count(1)
    button(history, "查看最新").click()
    expect(links).to_have_count(40)
    expect(lookup).to_have_value("")
    assert cases(tmp_path, sid) == [(cid, DRAFT)] and not writes
    with connect(path) as db:
        counts = [
            db.execute(
                "SELECT count(*) FROM " + table + " WHERE tenant='jc' " + clause
            ).fetchone()[0]
            for table, clause in (
                ("surfaces", ""),
                ("case_updates", ""),
                ("events", "AND action='agent.confirm'"),
                ("agent_ops", "AND caller='surface'"),
            )
        ]
        assert counts == [42, 1, 1, 1]
    dashboard = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(p for p in dashboard["portfolio"] if p["id"] == "jc")["open"] == 1
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "actor": "fde",
                "width": width,
                "sample": sid,
                "card": card,
                "case": cid,
                "other_card": other,
                "source_revision": 1,
                "current_revision": 2,
                "cards": counts[0],
                "updates": counts[1],
                "confirmations": counts[2],
                "receipts": counts[3],
                "interrupted": 503,
                "stale": 409,
                "open": 1,
                "writes_after_login": writes,
                "reload": True,
                "retry": True,
                "original_reason": True,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_mismatched_confirmation_revision_requires_a_read_only_retry(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    sid, card = prepare(page, fdg_url, "REVISION-34")
    page.get_by_label("问题依据").fill(DRAFT)
    api = fdg_url + "/api/surfaces/" + card
    checks, writes = [], []
    page.on(
        "request",
        lambda req: writes.append(req.url) if req.url.endswith("/actions") else None,
    )

    def wrong_revision(route):
        result = route.fetch().json()
        assert result["status"] == "recorded" and result["source_revision"] == 1
        checks.append(result)
        route.fulfill(json={**result, "source_revision": 2})

    page.route(api + "/receipt", wrong_revision, times=1)
    with page.expect_response(api + "/receipt") as reply:
        button(page, CONFIRM).click()
    assert reply.value.json()["source_revision"] == 2 and len(checks) == 1
    cid = checks[0]["case_id"]
    host = page.locator("#surface")
    expect(host).to_contain_text("暂时无法确认建单状态", timeout=1800)
    expect(host).not_to_contain_text("问题单已创建")
    expect(host.locator('a[href^="#cases/"]')).to_have_count(0)
    with page.expect_response(api + "/receipt") as retry:
        button(host, "重新核对状态").click()
    assert retry.value.json() == checks[0]
    expect(host).to_contain_text("样本修订 1")
    expect(host).to_contain_text(cid)
    page.reload()
    expect(host).to_contain_text("样本修订 1")
    expect(host).to_contain_text(cid)
    expect(host).to_contain_text(card)
    expect(button(host, CONFIRM)).to_have_count(0)
    assert writes == [api + "/actions"] and cases(tmp_path, sid) == [(cid, DRAFT)]
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    host.scroll_into_view_if_needed()
    stem = OUT / f"round34-card-{MODE}-retry-{width}"
    page.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    stem.with_suffix(".json").write_text(
        json.dumps(
            dict(
                **checks[0],
                actor="fde",
                tenant="jc",
                width=width,
                injected_revision=2,
                confirmed_after_retry=True,
                writes=len(writes),
                reloaded=True,
            ),
            indent=2,
        )
    )
