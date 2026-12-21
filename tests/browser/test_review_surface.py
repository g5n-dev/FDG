"""Inject invalid catalogs and lose the final HTTP response on the real browser path."""

import pytest
from playwright.sync_api import expect
from tests.browser import test_review_browser as review
from tests.browser.test_review_browser import launch, claim, fill, fits

login = review.login


def opened(login):
    fde = login("fde", "reviews/MC-01")
    launch(fde)
    page = login("expert1", width=390)
    claim(page)
    fill(page, "周六")
    page.locator("[data-next]").click()
    expect(page.locator("[data-inspect-surface]")).to_be_visible()
    return page


@pytest.mark.parametrize("problem", ["catalog", "component", "path", "event"])
def test_reject_bad_component_catalog_path_and_event_keep_existing_draft(
    login, problem
):
    page = opened(login)
    posts = []
    page.on(
        "request",
        lambda r: posts.append(r.url.split("/")[-1]) if r.method == "POST" else None,
    )

    def corrupt(route):
        res = route.fetch()
        data = res.json()
        c = data["message"]["createSurface"]
        field = next(x for x in c["components"] if x["component"] == "TextField")
        if problem == "catalog":
            c["catalogId"] = "https://example.invalid"
        if problem == "component":
            field["component"] = "HTML"
        if problem == "path":
            field["value"] = {"@path": "/gold"}
        if problem == "event":
            c["components"][-2]["action"]["event"]["name"] = "deploy"
        route.fulfill(response=res, json=data)

    page.route("**/surface", corrupt)
    with page.expect_response("**/surface/reject") as denied:
        page.locator("[data-inspect-surface]").click()
    assert denied.value.request.post_data_json == {"code": problem}
    assert denied.value.ok
    expect(page.locator("[data-seal-surface]")).to_have_count(0)
    expect(page.locator(".rev-paper")).to_contain_text("草稿已保留")
    assert posts == ["reject"]
    page.unroute("**/surface", corrupt)
    page.locator("[data-inspect-surface]").click()
    expect(page.locator('[data-bound="field0"]')).to_have_value("周六")
    page.locator("[data-cancel-surface]").click()
    expect(page.locator(".rev-paper")).to_contain_text("周六")


def test_send_latest_draft_recover_lost_receipt_and_show_only_seal(login):
    page = opened(login)
    page.locator("[data-inspect-surface]").click()
    page.locator('[data-bound="field0"]').fill("周日")
    events = []

    def lose(route):
        response = route.fetch()
        assert response.ok
        events.append(route.request.post_data_json)
        route.abort()

    page.route("**/surface/actions", lose)
    page.locator("[data-seal-surface]").click()
    try:
        expect(page.get_by_text("答卷已封存", exact=True)).to_be_visible()
    except AssertionError:
        print("提交次数",len(events),"状态",page.locator(".rev-error").first.inner_text())
        raise
    assert len(events) == 1 and events[0]["action"]["context"]["field0"] == "周日"
    code = page.locator(".rev-receipt code").inner_text()
    page.reload()
    expect(page.locator(".rev-receipt code")).to_have_text(code)
    expect(page.locator("[data-answer],[data-bound]")).to_have_count(0)
    fits(page)
