"""Another tab's interrupted receipt cannot replace an independently drafted case."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_manual_case_handoff import MODE, OUT, compose


def interrupted_drafts(logged_page, fdg_url, width):
    first = logged_page(width=width)
    second = first.context.new_page()
    second.set_default_timeout(5500)
    path = fdg_url + "/api/cases"
    titles = ["核实日期改期", "核实退款进度"]
    for tab, title in zip((first, second), titles):
        compose(tab, fdg_url)
        tab.locator("input[name=title]").fill(title)
        tab.locator("textarea[name=reason]").fill("独立核对" + title)
        expect(button(tab, "创建问题单")).to_be_enabled()
    writes = []

    def delayed(route):
        if route.request.method != "POST":
            return route.continue_()
        posted = route.fetch()
        assert posted.ok
        writes.append(posted.json())
        route.fulfill(status=408, json={"detail": "合成请求已落库但未收到响应"})

    for tab in (first, second):
        tab.route(path, delayed)
        tab.route(
            path + "/creation-receipt",
            lambda route: route.fulfill(status=503, json={"detail": "读回执中断"}),
            times=1,
        )
        button(tab, "创建问题单").click()
        expect(button(tab, "核对建单回执")).to_be_visible()
    assert len(writes) == 2, "两个独立草稿必须分别提交，不能回查另一标签页的操作"
    assert (
        writes[0]["id"] != writes[1]["id"]
        and writes[0]["operation_id"] != writes[1]["operation_id"]
    )
    return first, second, titles, writes


@pytest.mark.parametrize("width", [390, 1440])
def test_another_pending_manual_case_cannot_replace_this_tabs_draft(
    logged_page, fdg_url, tmp_path, width
):
    first, second, titles, writes = interrupted_drafts(logged_page, fdg_url, width)
    unbound = first.context.new_page()
    compose(unbound, fdg_url)
    expect(
        unbound.locator("form .err").filter(has_text="有多笔建单结果待核对")
    ).to_be_visible()
    expect(unbound.locator("textarea[name=reason]")).to_have_value("")
    unbound.close()
    for tab, title, receipt in zip((second, first), reversed(titles), reversed(writes)):
        tab.reload()
        if MODE == "native":
            tab.locator("#issue").click()
        expect(tab.get_by_role("heading", name=title, exact=True)).to_be_visible()
        assert tab.url.endswith("#cases/" + receipt["id"])
        fits(tab)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert dict(db.execute("SELECT title,id FROM cases WHERE tenant='jc'")) == dict(
            zip(titles, [r["id"] for r in writes])
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.create' AND tenant='jc'"
            ).fetchone()[0]
            == 2
        )

    evidence = OUT / f"round24-parallel-{MODE}-{width}"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    evidence.with_suffix(".json").write_text(
        json.dumps(
            dict(
                distinct_operations=2,
                distinct_cases=2,
                same_source=True,
                restored_in_reverse_order=True,
                ambiguous_tab_did_not_select=True,
                cases=[r["id"] for r in writes],
            ),
            indent=2,
        )
    )
    second.screenshot(path=evidence.with_suffix(".png"), animations="disabled")


@pytest.mark.parametrize("width", [390, 1440])
def test_closed_tabs_offer_only_confirmed_receipts_and_clear_them_individually(
    logged_page, fdg_url, tmp_path, width
):
    first, second, titles, writes = interrupted_drafts(logged_page, fdg_url, width)
    page = first.context.new_page()
    page.set_default_timeout(5500)
    first.close()
    second.close()
    reads = []
    path = fdg_url + "/api/cases"
    attempts = []
    page.on(
        "request",
        lambda req: (
            attempts.append(req.url)
            if req.method == "POST" and req.url == path
            else None
        ),
    )

    def partial(route):
        op = route.request.post_data_json["operation_id"]
        reads.append(op)
        if op == writes[0]["operation_id"]:
            return route.fulfill(status=503, json={"detail": "暂时无法读取"})
        route.continue_()

    page.route(path + "/creation-receipt", partial)
    compose(page, fdg_url)
    error = page.locator("form .err")
    expect(error).to_contain_text("有多笔建单结果待核对")
    assert sorted(reads) == sorted(row["operation_id"] for row in writes)
    expect(error).to_contain_text("1 笔未核实")
    buttons = [button(page, "查看问题单 " + r["id"]) for r in writes]
    expect(buttons[0]).to_have_count(0)
    expect(buttons[1]).to_be_visible()
    page.unroute(path + "/creation-receipt", partial)
    page.reload()
    if MODE == "native":
        page.locator("#issue").click()
    for choice in buttons:
        expect(choice).to_be_visible()
    fits(page)
    evidence = OUT / f"round24-receipts-{MODE}-{width}"
    evidence.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=evidence.with_suffix(".png"), animations="disabled")
    for i in (1, 0):
        if i == 1:
            buttons[i].click()
        else:
            compose(page, fdg_url)
        expect(page.get_by_role("heading", name=titles[i], exact=True)).to_be_visible()
        assert page.url.endswith("#cases/" + writes[i]["id"])
    compose(page, fdg_url)
    expect(button(page, "创建问题单")).to_be_enabled()
    expect(page.locator("textarea[name=reason]")).to_have_value("")
    expect(page.locator("form").filter(has_text="有多笔建单结果待核对")).to_have_count(
        0
    )
    for choice in buttons:
        expect(choice).to_have_count(0)
    assert page.evaluate(
        """() => [localStorage, sessionStorage].every(store =>
            Object.keys(store).every(key => !key.startsWith('fdg.case.')))"""
    )
    assert not attempts
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute("SELECT count(*) FROM cases WHERE tenant='jc'").fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.create' AND tenant='jc'"
            ).fetchone()[0]
            == 2
        )
    evidence.with_suffix(".json").write_text(
        json.dumps(
            dict(
                checked=len(reads),
                temporarily_unavailable=1,
                chosen_then_restored=[writes[i]["id"] for i in (1, 0)],
                extra_posts=len(attempts),
                pending_after=0,
                cases=2,
                audits=2,
            ),
            indent=2,
        )
    )
