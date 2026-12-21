"""Additional cross-tenant fault injections for R-08 and UI-04.

Run with python -m pytest scripts/verify_recovery.py -q from the project root.
"""

import pytest
from playwright.sync_api import expect
from tests.browser import conftest
from tests.browser import test_review_browser as reviews
from tests.browser.test_review_surface import opened

browser = conftest.browser
fdg_url = conftest.fdg_url
logged_page = conftest.logged_page
login = reviews.login


def switch(page, url, to):
    current = page.request.get(url + "/api/session").json()
    headers = {"X-Tenant": current["user"]["tenant"], "X-CSRF-Token": current["csrf"]}
    reply = page.request.post(url + "/api/switch", headers=headers, data={"tenant": to})
    assert reply.ok
    return {"X-Tenant": to, "X-CSRF-Token": reply.json()["csrf"]}


def test_lost_receipt_switch_tenant_before_client_reconciles_and_replay(login, fdg_url):
    page = opened(login)
    old = page.url
    page.locator("[data-inspect-surface]").click()
    page.locator('[data-bound="field0"]').fill("周日")
    recorded = []

    def cut(route):
        response = route.fetch()
        assert response.ok
        reply = response.json()["receipt"]
        foreign = switch(page, fdg_url, "hl")
        recorded.append(
            (route.request.url, route.request.post_data_json, reply, foreign)
        )
        route.abort()

    page.route("**/surface/actions", cut)
    page.locator("[data-seal-surface]").click()
    expect(page.get_by_text("此答卷已停止访问", exact=True)).to_be_visible()
    assert len(recorded) == 1
    uri, event, receipt, foreign = recorded[0]
    assert page.request.post(uri, headers=foreign, data=event).status == 404
    assert receipt["receipt"] not in page.content()
    assert page.locator("[data-bound]").count() == 0
    assert not page.request.get(fdg_url + "/api/reviews/tasks", headers=foreign).json()[
        "items"
    ]
    original = switch(page, fdg_url, "jc")
    replay = page.request.post(uri, headers=original, data=event)
    assert replay.ok and replay.json()["receipt"] == receipt
    assert receipt["revision"] == event["action"]["context"]["revision"] + 1
    if page.url == old:
        page.reload()
    else:
        page.goto(old)
    expect(page.locator(".rev-receipt code")).to_have_text(receipt["receipt"])
    assert page.locator("[data-bound],[data-answer]").count() == 0


def test_delayed_surface_does_not_replace_new_tenant_view(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#ai")
    page.locator("#propose select[name=sample_id]").select_option("MC-01")
    marker = "只属于客服运营的草稿 8251"
    page.get_by_label("任务意图").fill(marker)
    pending = []

    def intercept(route):
        response = route.fetch()
        assert response.ok and marker in response.text()
        pending.append((route, response))

    page.route("**/api/surfaces/*", intercept)
    with page.expect_request("**/api/surfaces/*"):
        page.get_by_role("button", name="生成受控界面").click()
    page.locator("#tenant").select_option("hl")
    expect(page.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    expect(page.locator("#tenant")).to_have_value("hl")
    assert len(pending) == 1
    route, response = pending[0]
    route.fulfill(response=response)
    page.unroute("**/api/surfaces/*", intercept)
    page.goto(fdg_url + "/#ai")
    expect(page.locator("#propose")).to_be_visible()
    expect(page.locator("body")).not_to_contain_text(marker)
    expect(page.locator("#propose select[name=sample_id] option")).to_have_count(1)
    expect(page.locator("#surface")).to_be_empty()
    assert page.locator('[href^="#ai/"]').count() == 0


@pytest.mark.parametrize("persistent", [False, True], ids=["retry", "fail-closed"])
def test_same_id_stale_cache_never_reaches_current_tenant(
    logged_page, fdg_url, persistent
):
    page = logged_page()
    endpoint = "/api/samples/MC-01"
    url = fdg_url + endpoint
    stale = page.request.get(url, headers={"X-Tenant": "jc"})
    assert stale.ok and stale.headers["cache-control"] == "no-store"
    assert stale.headers["x-fdg-view"]
    old = stale.json()
    marker = "客服运营私有字段_同号缓存_528"
    old["sample"]["title"] = marker
    page.locator("#tenant").select_option("hl")
    expect(page.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    expect(page.locator("#tenant")).to_have_value("hl")
    fresh = page.request.get(url, headers={"X-Tenant": "hl"})
    assert fresh.ok and fresh.headers["x-fdg-view"] != stale.headers["x-fdg-view"]
    current_title = fresh.json()["sample"]["title"]
    page.evaluate(
        """marker => {
            window.renderedStale = false
            new MutationObserver(changes => {
              for (const change of changes)
                for (const node of change.addedNodes)
                  if (node.textContent?.includes(marker)) window.renderedStale = true
            }).observe(document.body, {subtree:true, childList:true})
        }""",
        marker,
    )
    attempts = []

    def same_key(route):
        assert route.request.headers["x-tenant"] == "hl"
        attempts.append(route.request.method)
        if len(attempts) == 1 or persistent:
            route.fulfill(response=stale, json=old)
        else:
            route.continue_()

    page.route(url, same_key)
    page.goto(fdg_url + "/#samples/MC-01")
    if persistent:
        expect(page.locator("body")).to_contain_text("工作区已变化，请刷新后重试")
    else:
        expect(
            page.get_by_role("heading", name=current_title, exact=True)
        ).to_be_visible()
    assert attempts == ["GET", "GET"]
    assert marker not in page.content()
    assert page.evaluate("window.renderedStale") is False
