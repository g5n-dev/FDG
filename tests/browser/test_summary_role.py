"""Switch the very same FDE session after a real administrator changes its scope."""

import json

from playwright.sync_api import expect

from tests.browser.test_review_browser import claim


def switch(page, tenant):
    with page.expect_response("**/api/switch") as result:
        page.get_by_label("切换租户").select_option(tenant)
    assert result.value.ok
    session = result.value.json()
    assert session["user"]["tenant"] == tenant
    return session


def test_q01_trial_dispatch_and_restricted_tenant(logged_page, fdg_url):
    fde = logged_page("fde")
    admin = logged_page("admin")
    switch(admin, "hl")
    expect(admin.locator(".wb-top")).to_contain_text("仅输入输出")
    scope = admin.locator("[data-fde-scope='fde']")
    expect(scope).to_have_text("设为仅汇总")
    scope.click()
    admin.get_by_role("button", name="确认调整").click()
    expect(scope).to_have_text("授予完整 FDE")

    fde.goto(fdg_url + "/#reviews")
    fde.locator("[data-preview]").wait_for()
    for i in (2, 3, 4, 5):
        fde.locator(f"input[name=expert][value='{i}']").uncheck()
    fde.locator("[data-preview]").click()
    expect(fde.locator(".rev-modal .rev-stat strong")).to_have_text(["3", "5", "2"])
    fde.locator(".rev-modal [data-cite]").first.click()
    fde.locator(".rev-modal [data-answer='0']").first.fill("试填专用")
    campaigns = fdg_url + "/api/reviews/campaigns"
    assert fde.request.get(campaigns, headers={"X-Tenant": "jc"}).json()["items"] == []
    expert = logged_page("expert1")
    expect(expert.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    with (
        fde.expect_response(
            lambda r: r.url == campaigns and r.request.method == "POST"
        ) as sent,
        fde.expect_response(
            lambda r: r.url == campaigns and r.request.method == "GET"
        ) as read,
    ):
        fde.locator("[data-send]").click()
    assert sent.value.ok
    original = sent.value.request.post_data_json
    assert "试填专用" not in json.dumps(original, ensure_ascii=False)
    campaign = read.value.json()["items"][0]
    assert (campaign["required"], campaign["received"], len(campaign["packets"])) == (
        5,
        0,
        2,
    )
    expect(fde.locator("[data-link]")).to_have_count(2)
    expert.reload()
    doc = claim(expert)
    assert "试填专用" not in json.dumps(doc, ensure_ascii=False)

    session = switch(fde, "hl")
    assert session["user"]["role"] == "fde_summary"
    expect(fde.locator("[data-summary] .rev-stat strong")).to_have_text(["0", "0", "0"])
    expect(fde.locator("h1")).to_contain_text("问卷汇总")
    expect(fde.locator(".wb-view")).not_to_contain_text("MC-01")
    expect(
        fde.locator(
            "[data-preview],[data-link],[data-send],a[href^='#reviews'],a[href^='#samples']"
        )
    ).to_have_count(0)
    calls = []
    fde.on("request", lambda r: calls.append(r.url) if "/api/" in r.url else None)
    for forbidden in (
        "reviews/MC-01",
        "samples/MC-01",
        "invite/" + campaign["packets"][0]["token"],
    ):
        fde.goto(fdg_url + "/#" + forbidden)
        expect(fde).to_have_url(fdg_url + "/#summary")
        expect(fde.locator("[data-summary]")).to_be_visible()
    assert all(url.endswith(("/reviews/summary", "/session")) for url in calls)
    replay = fde.request.post(
        campaigns,
        data=original,
        headers={"X-Tenant": "hl", "X-CSRF-Token": session["csrf"]},
    )
    assert replay.status == 403 and "仅获" in replay.json()["detail"]
    assert switch(fde, "jc")["user"]["role"] == "fde"
    expect(fde).to_have_url(fdg_url + "/#dashboard")
    saved = fde.request.get(campaigns, headers={"X-Tenant": "jc"}).json()["items"]
    assert (
        len(saved) == 1
        and saved[0]["id"] == campaign["id"]
        and saved[0]["received"] == 0
    )
