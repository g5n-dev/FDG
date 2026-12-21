"""Real browser sessions; every scenario runs against its own fixture database."""

import json
import re

import pytest
from playwright.sync_api import expect


@pytest.fixture()
def login(browser, fdg_url):
    contexts, errors = [], []
    url = fdg_url.rstrip("/") + "/#"

    def open_user(name, route="tasks", width=1360):
        ctx = browser.new_context(viewport={"width": width, "height": 855})
        contexts.append(ctx)
        page = ctx.new_page()
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.set_default_timeout(6500)
        page.goto(url + route)
        page.locator("input[name=username]").fill(name)
        page.locator("input[name=password]").fill("Fdg-test-2026!")
        page.locator(".wb-form button").click()
        return page

    yield open_user
    for context in reversed(contexts):
        context.close()
    assert not errors, f"Unexpected browser errors: {errors}"


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= window.innerWidth")


def launch(fde, *, rating=False, trial=False):
    if rating:
        fde.locator("[data-kind=rating]").click()
    fde.locator("[data-preview]").click()
    expect(fde.locator("[data-send]")).to_be_visible()
    if trial:
        fde.locator("[data-size=phone]").click()
        fde.locator("[data-cite]").first.click()
        fde.locator("[data-answer='0']").fill("预览专用")
        fde.locator("[data-size=wide]").click()
        expect(fde.locator("[data-answer='0']")).to_have_value("预览专用")
        expect(fde.locator(".rev-citation")).to_have_count(1)
    with fde.expect_response(
        lambda r: r.url.endswith("/reviews/campaigns") and r.request.method == "GET"
    ) as info:
        fde.locator("[data-send]").click()
    fde.locator("[data-link]").first.wait_for()
    return info.value.json()["items"][0]


def claim(page):
    page.locator("[data-open]").first.click()
    with page.expect_response(lambda r: r.url.endswith("/claim")) as claimed:
        page.locator("[data-claim]").click()
    page.locator("[data-cite]").first.wait_for()
    return claimed.value.json()


def fill(page, date):
    page.locator("[data-cite]").last.click()
    page.locator("[data-answer='0']").fill(date)
    page.locator("[data-answer='1']").fill("09:00")
    page.locator("[data-reason]").fill("以原时段为准，顺延一个日历日。")
    fits(page)


def seal(page):
    page.locator("[data-next]").click()
    page.locator("[data-final]").click()
    expect(page.get_by_text("答卷已封存", exact=True)).to_be_visible()
    assert page.locator("[data-answer],[data-score],[data-final]").count() == 0


def test_live_progress_follows_evidence_and_keyboard_shortcuts(login):
    launch(login("fde", "reviews/MC-01"))
    page = login("expert1", width=390)
    page.emulate_media(reduced_motion="reduce")
    claim(page)
    progress = page.get_by_role("progressbar", name="答卷填写进度")
    expect(progress).to_have_attribute("aria-valuenow", "0")
    expect(progress).to_have_attribute("aria-valuemax", "1")
    page.locator("[data-step=cite]").press("Enter")
    source = page.locator("[data-cite]").first
    expect(source).to_be_focused()
    source.press("Enter")
    expect(source).to_have_text("已引用")
    page.locator("[data-answer='0']").fill("周日")
    page.locator("[data-step=answer]").click()
    expect(page.locator("[data-answer='1']")).to_be_focused()
    page.keyboard.type("09:00")
    page.locator("[data-step=reason]").click()
    expect(page.locator("[data-reason]")).to_be_focused()
    page.locator("[data-reason]").fill("   ")
    expect(progress).to_have_attribute("aria-valuenow", "0")
    page.locator("[data-reason]").fill("周六顺延一天，时刻不变。")
    expect(progress).to_have_attribute("aria-valuenow", "1")
    expect(page.locator("[data-ready]")).to_be_visible()
    expect(page.locator("[data-ready]")).to_contain_text("全卷已填齐")
    fits(page)

    page.locator("[data-remove]").click()
    expect(source).to_have_text("引用")
    expect(progress).to_have_attribute("aria-valuenow", "0")
    expect(page.locator("[data-ready]")).to_be_hidden()
    source.click()
    expect(progress).to_have_attribute("aria-valuenow", "1")
    seal(page)
    expect(page.locator(".rev-receipt code")).not_to_be_empty()
    expect(page.locator(".rev-receipt .rev-check")).to_have_css(
        "animation-name", "none"
    )
    expect(progress).to_have_count(0)
    fits(page)


def test_review_blind_label_arbitrate_and_freeze(login):
    fde = login("fde", "reviews/MC-01")
    campaign = launch(fde, trial=True)
    assert campaign["required"] == 2 and campaign["received"] == 0
    assert fde.locator("[data-link]").count() == 2
    for n in (1, 2):
        page = login(f"expert{n}", width=390 if n == 1 else 1360)
        response = claim(page)
        payload = json.dumps(response, ensure_ascii=False)
        assert all(
            term not in payload
            for term in ("周日", "先核对", "预览专用", "uncertainty", "trace", "gold")
        )
        expect(page.locator(".wb-side,#tenant")).to_have_count(0)
        expect(page.locator("[data-answer='0']")).to_have_value("")
        if n == 1:
            page.locator("[data-next]").click()
            expect(page.locator("main").first.get_by_role("alert")).to_contain_text(
                "判断理由"
            )
        fill(page, "周日" if n == 1 else "周六")
        if n == 1:
            page.locator("[data-exit]").click()
            page.locator("[data-open]").first.click()
            expect(page.locator("[data-answer='0']")).to_have_value("周日")
            expect(page.locator(".rev-citation")).to_have_count(1)
        seal(page)
        if n == 1:
            fde.locator("[data-refresh]").click()
            expect(fde.locator("tbody")).to_contain_text("1 / 2")
            expect(fde.locator("body")).not_to_contain_text("原时段为准")
    arb = login("arbiter")
    arb.locator("[data-open]").first.click()
    expect(arb.locator("[data-confirm]")).to_be_visible()
    expect(arb.locator(".rev-result")).to_have_count(0)
    fill(arb, "周日")
    arb.locator("[data-confirm]").click()
    expect(arb.get_by_text("独立判断 1", exact=True)).to_be_visible()
    expect(arb.locator(".rev-result")).to_have_count(2)
    arb.locator("[data-comment]").fill("核对原话，顺延至周日。")
    arb.locator("[data-confirm]").click()
    expect(arb.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    owner = login("owner")
    owner.locator("[data-open]").first.click()
    expect(owner.locator(".rev-result").last).to_contain_text("仲裁结论")
    owner.locator("[data-confirm]").click()
    expect(owner.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    fde.locator("[data-refresh]").click()
    expect(fde.get_by_text("金标已冻结", exact=True)).to_be_visible()


def test_anonymous_ratings_survive_reload_and_do_not_make_gold(login):
    fde = login("fde", "reviews/MC-01")
    launch(fde, rating=True)
    for i in (1, 2):
        p = login(f"expert{i}", width=390)
        response = claim(p)
        q = response["questions"][0]
        assert "flipped" not in q and "model" not in q
        output = p.locator(".rev-output .rev-quote")
        before = output.all_text_contents()
        assert len(before) == 2
        p.locator("[data-reason]").fill("周六顺延一天是周日。")
        progress = p.get_by_role("progressbar", name="答卷填写进度")
        p.locator("[data-pref]").select_option("incomparable")
        expect(progress).to_have_attribute("aria-valuenow", "1")
        p.locator("[data-pref]").select_option("")
        expect(progress).to_have_attribute("aria-valuenow", "0")
        p.locator("[data-cite]").first.click()
        left = "周日" in before[0]
        scores = [5, 5, 5, 1, 1, 1] if left else [1, 1, 1, 5, 5, 5]
        for k, value in enumerate(scores):
            p.locator(f"[data-score='{k}']").select_option(str(value))
        expect(progress).to_have_attribute("aria-valuenow", "0")
        p.locator("[data-pref]").select_option("left" if left else "right")
        expect(progress).to_have_attribute("aria-valuenow", "1")
        p.locator("[data-exit]").click()
        p.locator("[data-open]").first.click()
        expect(output).to_have_text(before)
        expect(p.locator("[data-score='0']")).to_have_value(str(scores[0]))
        fits(p)
        seal(p)
    owner = login("owner")
    owner.locator("[data-open]").first.click()
    expect(owner.locator("[data-confirm]")).to_have_text("确认收录评分")
    owner.locator("[data-confirm]").click()
    expect(owner.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()
    fde.locator("[data-refresh]").click()
    expect(fde.locator("tbody")).to_contain_text("评分已验收")
    expect(fde.locator("tbody")).not_to_contain_text("金标已冻结")


def test_reassignment_stops_old_writes_and_replacement_has_clean_sheet(login):
    fde = login("fde", "reviews/MC-01")
    c = launch(fde)
    first = login(c["packets"][0]["expert"])
    claim(first)
    fill(first, "尚未核实")
    expect(first.locator("[data-status]")).to_have_text("草稿已保存")
    fde.locator("[data-move='0']").click()
    fde.locator(".rev-modal select").select_option("expert3")
    fde.locator(".rev-modal [data-confirm]").click()
    expect(fde.locator(".rev-delivery").first).to_contain_text("已改派")
    first.locator("[data-exit]").click()
    expect(first.locator("body")).to_contain_text(re.compile("停止访问|已失效"))
    expect(first.locator("[data-answer]")).to_have_count(0)
    replacement = login("expert3")
    draft = claim(replacement)["questions"][0]["draft"]
    assert draft == {}
    expect(replacement.locator("[data-answer='0']")).to_have_value("")


def test_tenant_locator_only_for_invitee_and_revocation(login):
    fde = login("fde", "reviews")
    with fde.expect_response(lambda r: r.url.endswith("/api/switch")) as switched:
        fde.locator("#tenant").select_option("hl")
    assert switched.value.status == 200
    expect(fde).to_have_url(re.compile("#dashboard$"))
    expect(fde.locator("#tenant")).to_have_value("hl")
    fde.get_by_role("link", name="标注与问卷", exact=True).click()
    expect(fde.locator(".rev-case")).to_have_count(1)
    c = launch(fde)
    p = c["packets"][0]
    target = "invite/" + p["token"]
    wrong = login("expert6", target)
    expect(wrong.get_by_text("暂时无法打开此页", exact=True)).to_be_visible()
    expect(wrong.locator("[data-switch],[data-claim],.rev-quote")).to_have_count(0)
    expert = login(p["expert"], target, width=390)
    expect(expert.locator("[data-switch]")).to_be_visible()
    expect(expert.locator(".rev-quote")).to_have_count(0)
    expert.locator("[data-switch]").click()
    expert.locator("[data-claim]").click()
    expect(expert.locator(".rev-quote").last).to_have_text("往后推一天，还是这个点。")
    assert expert.url.endswith(target)
    fde.locator("[data-withdraw='0']").click()
    fde.locator(".rev-modal [data-confirm]").click()
    expect(fde.locator(".rev-delivery").first).to_contain_text("已撤回")
    expert.reload()
    expect(expert.get_by_text("暂时无法打开此页", exact=True)).to_be_visible()
    expect(expert.locator(".rev-quote")).to_have_count(0)


def test_lost_receipt_recovers_seal_without_resubmission(login):
    fde = login("fde", "reviews/MC-01")
    launch(fde)
    p = login("expert1")
    claim(p)
    fill(p, "周日")
    sends = []

    def lose_receipt(route):
        response = route.fetch()
        assert response.status == 200
        sends.append(response.json()["receipt"])
        route.abort("failed")

    p.route("**/submit", lose_receipt)
    seal(p)
    assert len(sends) == 1
    expect(p.locator(".rev-receipt code")).to_have_text(sends[0])
    p.reload()
    expect(p.locator(".rev-receipt code")).to_have_text(sends[0])
    fde.locator("[data-refresh]").click()
    expect(fde.locator("tbody")).to_contain_text("1 / 2")


def test_two_devices_do_not_overwrite_a_newer_draft(login):
    fde = login("fde", "reviews/MC-01")
    launch(fde)
    one, two = login("expert1"), login("expert1")
    claim(one)
    second_link = one.url
    two.goto(second_link)
    expect(two.locator("[data-answer='0']")).to_be_visible()
    fill(one, "周日")
    expect(one.locator("[data-status]")).to_have_text("草稿已保存")
    fill(two, "尚未核实")
    expect(two.locator("[data-take]")).to_be_visible()
    two.locator("[data-take]").click()
    expect(two.locator("[data-answer='0']")).to_have_value("周日")
    expect(two.locator(".rev-citation")).to_have_count(1)


def test_long_context_and_missing_evidence_dont_become_gold(login):
    fde = login("fde", "reviews/LC-07", width=390)
    fde.locator("[data-inspect]").first.click()
    expect(fde.locator(".rev-modal")).to_contain_text("126 轮")
    expect(fde.locator(".rev-modal")).to_contain_text("滨江店")
    fde.locator(".rev-modal [data-close]").click()
    launch(fde)
    for n in (1, 2):
        p = login(f"expert{n}", "tasks", width=390)
        response = claim(p)
        assert [m["turn"] for m in response["questions"][0]["messages"]] == [3, 90, 91]
        expect(p.locator("body")).not_to_contain_text("城西店")
        expect(p.locator(".rev-scene")).to_contain_text("材料尚未齐全")
        p.locator("[data-outcome]").select_option("missing")
        p.locator("[data-reason]").fill("需要前文完整业务记录。")
        seal(p)
    fde.locator("[data-refresh]").click()
    expect(fde.locator("tbody")).to_contain_text("待补证")
    owner = login("owner")
    expect(owner.get_by_text("目前没有待处理任务", exact=True)).to_be_visible()


def test_admin_withdraws_expert_while_draft_is_open(login):
    fde = login("fde", "reviews/MC-01")
    c = launch(fde)
    who = c["packets"][0]["expert"]
    expert = login(who, width=390)
    claim(expert)
    fill(expert, "周日")
    expect(expert.locator("[data-status]")).to_have_text("草稿已保存")
    admin = login("admin", "workspace")
    admin.locator(f"[data-remove='{who}']").click()
    with admin.expect_response(
        lambda r: r.request.method == "DELETE" and r.url.endswith("/members/" + who)
    ) as result:
        admin.get_by_role("button", name="确认移除", exact=True).click()
    assert result.value.status == 200
    expert.locator("[data-exit]").click()
    expect(expert.locator(".wb-form")).to_be_visible()
    expect(expert.locator(".rev-quote")).to_have_count(0)
    fde.locator("[data-refresh]").click()
    expect(fde.locator(".rev-delivery").first).to_contain_text("已撤回")
    expect(fde.locator(".rev-progress-layout")).to_contain_text("仍缺 1 份独立指派")


def test_multiple_questions_resume_position_and_preserve_prior_answer(login):
    fde = login("fde", "reviews")
    fde.locator("[data-preview]").wait_for()
    for i in (3, 4, 5, 6):
        fde.locator(f"input[name=expert][value='{i - 1}']").uncheck()
    c = launch(fde)
    assert c["required"] == 5 and len(c["packets"]) == 2
    first = next(p for p in c["packets"] if p["count"] == 3)
    expert = login(first["expert"], width=390)
    expert.emulate_media(reduced_motion="no-preference")
    doc = claim(expert)
    assert len(doc["questions"]) == 3
    progress = expert.get_by_role("progressbar", name="答卷填写进度")
    expect(progress).to_have_attribute("aria-valuemax", "3")
    expert.locator("[data-outcome]").select_option("missing")
    expect(progress).to_have_attribute("aria-valuenow", "0")
    expect(expert.locator("[data-step=cite]")).to_be_hidden()
    expect(expert.locator("[data-step=answer]")).to_be_hidden()
    expert.locator("[data-reason]").fill("部分轮次缺材料，请核对。")
    expect(progress).to_have_attribute("aria-valuenow", "1")
    expert.locator("[data-next]").click()
    expect(expert.get_by_text("事实盲标 · 第 2 / 3 题", exact=True)).to_be_visible()
    expect(progress).to_have_attribute("aria-valuenow", "1")
    fill(expert, "周日")
    expert.locator("[data-exit]").click()
    expert.locator("[data-open]").first.click()
    expect(expert.locator("[data-answer='0']")).to_have_value("周日")
    expect(progress).to_have_attribute("aria-valuenow", "2")
    expect(expert.locator("[data-cite]").last).to_have_text("已引用")
    expert.locator("[data-prev]").click()
    expect(expert.locator("[data-outcome]")).to_have_value("missing")
    expect(expert.locator("[data-reason]")).to_have_value("部分轮次缺材料，请核对。")
    expert.locator("[data-next]").click()
    expect(expert.locator("[data-answer='0']")).to_have_value("周日")
    expert.locator("[data-next]").click()
    expect(expert.get_by_text("事实盲标 · 第 3 / 3 题", exact=True)).to_be_visible()
    expert.locator("[data-outcome]").select_option("missing")
    expert.locator("[data-reason]").fill("缺少订单凭证。")
    expect(progress).to_have_attribute("aria-valuenow", "3")
    seal(expert)
    expect(expert.locator(".rev-receipt .rev-check")).not_to_have_css(
        "animation-name", "none"
    )
    fde.locator("[data-refresh]").click()
    expect(fde.locator(".rev-stats")).to_contain_text("3 / 5")
    expect(fde.locator(".rev-progress-layout")).to_contain_text("按有效答卷 · 1 / 2")
