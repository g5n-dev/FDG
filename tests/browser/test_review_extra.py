"""Exercise enhanced review controls on real tenant-scoped SQLite records."""

from playwright.sync_api import expect

from tests.browser.test_review_browser import launch, claim, fill, seal, fits
from tests.test_review_extra import long_sample
from tests.test_capabilities import request_body


def request(page, url, path, data=None, method="POST"):
    session = page.request.get(url + "/api/session").json()
    r = page.request.fetch(
        url + "/api/" + path,
        method=method,
        data=data,
        headers={
            "X-Tenant": session["user"]["tenant"],
            "X-CSRF-Token": session["csrf"],
        },
    )
    assert r.ok, r.text()
    return r.json()


def reviews(page, url, sample="MC-01"):
    page.goto(url + "/#reviews/" + sample)
    expect(page.locator(".rev-case")).to_have_count(1)


def filter_rows(p):
    with p.expect_response("**/api/reviews/candidates?*"):
        p.get_by_role("button", name="筛选", exact=True).click()


def test_s01_s08_score_repair_and_two_origins(logged_page, fdg_url):
    f = logged_page(width=390)
    reviews(f, fdg_url)
    f.locator("[name=q]").fill("往后推一天")
    f.locator("[name=tag]").select_option("指代")
    f.locator("[name=source]").select_option("business")
    filter_rows(f)
    expect(f.locator(".rev-case .badge")).to_contain_text("业务评分方向")
    expect(f.locator("[data-preview]")).to_be_disabled()
    f.locator("[data-repair]").click()
    expect(f.locator("[name=direction]")).to_be_focused()
    f.locator("[name=direction]").select_option("lower")
    filter_rows(f)
    expect(f.locator(".rev-case .badge")).to_have_text("请校验业务评分")
    f.locator("[data-repair]").click()
    f.locator("[name=score]").fill("18")
    f.locator("[name=reason]").fill("质检报表甲")
    f.locator("[data-fix]").click()
    expect(f.locator(".rev-ranking b").first).to_have_text("82")
    expect(f.locator(".rev-case")).to_contain_text("关键词「往后推一天」 ＋ 规则")
    fits(f)
    result = launch(f)
    assert len(result["items"]) == 1 and result["required"] == 2
    f.reload()
    f.locator("[data-tab=progress]").click()
    expect(f.locator("tbody")).to_contain_text("质检报表甲")
    expect(f.locator("tbody")).to_contain_text("标签「指代」")
    fits(f)


def test_l01_select_spans_link_and_reopen(logged_page, fdg_url):
    f = logged_page()
    reviews(f, fdg_url)
    launch(f)
    e = logged_page("expert1", width=390)
    claim(e)
    source = e.locator("[data-source=m2]")
    for i, (start, end, field, rel) in enumerate(
        [(0, 5, "日期", "relative"), (6, 11, "时刻", "keep")]
    ):
        source.evaluate(
            """(el, [a,b]) => {
            const range=document.createRange();
            range.setStart(el.firstChild,a); range.setEnd(el.firstChild,b);
            const selection=window.getSelection();
            selection.removeAllRanges();selection.addRange(range);
        }""",
            [start, end],
        )
        e.locator("[data-cite=m2]").click()
        e.locator(f"[data-ref='{i}']").select_option("m0")
        e.locator(f"[data-ref-field='{i}']").select_option(field)
        e.locator(f"[data-ref-rel='{i}']").select_option(rel)
    e.locator("[data-exit]").click()
    e.locator("[data-open]").first.click()
    expect(e.locator(".rev-citation>span")).to_have_text(
        ["“往后推一天”", "“还是这个点”"]
    )
    for i, (field, rel) in enumerate([("日期", "relative"), ("时刻", "keep")]):
        expect(e.locator(f"[data-ref='{i}']")).to_have_value("m0")
        expect(e.locator(f"[data-ref-field='{i}']")).to_have_value(field)
        expect(e.locator(f"[data-ref-rel='{i}']")).to_have_value(rel)
    fits(e)


def test_s02_long_material_scoped_between_users(logged_page, fdg_url):
    f = logged_page()
    body = dict(request_body(long_sample()), format="dialogue")
    base = "capabilities/imports/"
    preview = request(f, fdg_url, base + "preview", body)
    sample = request(
        f,
        fdg_url,
        base + "commit",
        dict(body, confirmed_mapping=True, preview_digest=preview["preview_digest"]),
    )["first_sample"]
    reviews(f, fdg_url, sample)
    f.locator("[data-inspect]").click()
    expect(f.locator("dialog .rev-scene")).to_contain_text("我选滨江店。")
    f.locator("[data-full]").click()
    expect(f.locator("dialog .rev-message")).to_have_count(252)
    expect(f.locator("dialog .rev-scene")).to_contain_text("最终回访")
    f.locator("dialog [data-close]").click()
    launch(f)
    e = logged_page("expert1")
    payload = claim(e)
    assert "最终回访" not in str(payload) and "确认记录第91次" not in str(payload)
    expect(e.locator(".rev-focused")).to_contain_text("我选滨江店。")
    e.locator(".rev-history summary").click()
    expect(e.locator(".rev-history .rev-message")).to_have_count(181)
    expect(e.locator(".rev-history .rev-message").last).to_contain_text(
        "改到下周，地点保持。"
    )


def test_s06_queue_and_transfer(logged_page, fdg_url):
    f, admin = logged_page(), logged_page("admin")
    reviews(f, fdg_url)
    launch(f)
    request(admin, fdg_url, "members/arbiter", method="DELETE")
    for expert, date in [("expert1", "周日"), ("expert2", "周六")]:
        e = logged_page(expert)
        claim(e)
        fill(e, date)
        seal(e)
    f.locator("[data-refresh]").click()
    expect(f.locator("tbody")).to_contain_text("仲裁员暂缺，已排队")
    f.locator("[data-assign]").click()
    expect(f.locator(".rev-error").first).to_contain_text("争议仍在排队")
    request(
        admin,
        fdg_url,
        "members",
        {"username": "newarb", "name": "替补仲裁", "role": "arbiter"},
    )
    f.locator("[data-assign]").click()
    expect(f.locator("[data-assign]")).to_have_count(0)
    expect(f.locator("tbody")).to_contain_text("待仲裁")
