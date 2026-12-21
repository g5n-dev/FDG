"""Replay both sides of a dropped manual creation reply without another case."""

import json
import os
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_case_verification_handoff import MODE, OUT

TITLE = "核对第二轮预约改期"
NOTE = "改期后的日期仍显示为周六"


def compose(page, base):
    if MODE == "next":
        page.goto(base + "/#cases/new/MC-01")
    else:
        page.goto(base + "/#samples/MC-01")
        page.locator("#issue").click()


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("timing", ["missing", "saved", "reopened"])
def test_manual_creation_survives_missing_reply_and_reopen(
    logged_page, fdg_url, tmp_path, width, timing
):
    page = logged_page(width=width)
    dbfile = tmp_path / "browser.sqlite3"
    api = fdg_url + "/api/cases"
    writes, lookups, committed = [], [], []
    compose(page, fdg_url)
    title = page.locator("input[name=title]")
    reason = page.locator("textarea[name=reason]")
    title.fill(TITLE)
    reason.fill(NOTE)

    def send(route):
        if route.request.method != "POST":
            return route.continue_()
        writes.append(route.request.post_data_json)
        if len(writes) == 1 and timing == "missing":
            return route.fulfill(status=503, json={"detail": "模拟写前中断"})
        result = route.fetch()
        assert result.ok
        committed.append(result.json()["id"])
        if len(writes) == 1:
            return route.fulfill(status=408, json={"detail": "模拟回执丢失"})
        route.fulfill(response=result)

    def lookup(route):
        lookups.append(route.request.post_data_json)
        if len(lookups) == 1:
            return route.fulfill(status=503, json={"detail": "模拟核对中断"})
        route.continue_()

    page.context.route(api, send)
    page.context.route(api + "/creation-receipt", lookup)
    button(page, "创建问题单").click()
    alert = page.locator("form .err").filter(has_text=re.compile(".+")).first
    expect(alert).to_be_visible()
    fits(page)
    storage = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    assert all(value not in storage for value in (TITLE, NOTE, "MC-01"))
    if timing == "reopened":
        ctx = page.context
        page.close()
        page = ctx.new_page()
        page.set_default_timeout(5000)
        compose(page, fdg_url)
    else:
        page.get_by_role(
            "button", name=re.compile("^(创建问题单|核对建单回执)$")
        ).click()
        if timing == "missing":
            retry = button(page, "按原内容重试")
            expect(retry).to_be_visible(timeout=1800)
            expect(reason).not_to_be_editable()
            expect(title).not_to_be_editable()
            assert len(writes) == 1 and not committed
            retry.click()
    expect(page.get_by_role("heading", name=TITLE, exact=True)).to_be_visible(
        timeout=2700
    )
    with connect(dbfile) as db:
        rows = db.execute(
            "SELECT id,owner,state,version FROM cases WHERE tenant='jc' AND sample_id='MC-01'"
        ).fetchall()
        assert len(rows) == 1, "同一笔人工登记在回执中断后生成多张单"
        cid = rows[0]["id"]
        assert tuple(rows[0]) == (cid, "fde", "new", 1)
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.create'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM case_updates WHERE case_id=?", (cid,)
            ).fetchone()[0]
            == 1
        )
    assert committed == [cid] and len(writes) == (2 if timing == "missing" else 1)
    assert (
        len(lookups) == 2
        and writes[0] == writes[-1]
        and writes[0]["sample_revision"] == 1
    )
    assert (
        lookups[0]
        == lookups[1]
        == {"sample_id": "MC-01", "operation_id": writes[0]["operation_id"]}
    )
    page.reload()
    expect(page.locator(".wb-view")).to_contain_text(cid)
    expect(page.locator(".wb-view")).to_contain_text(NOTE)
    tenant = next(
        t
        for t in page.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()["portfolio"]
        if t["id"] == "jc"
    )
    assert tenant["open"] == 1
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / f"round24-case-{MODE}-{timing}-{width}"
    page.screenshot(path=target.with_suffix(".png"), animations="disabled")
    target.with_suffix(".json").write_text(
        json.dumps(
            dict(
                case=cid,
                tenant="jc",
                actor="fde",
                version=1,
                state="new",
                open=tenant["open"],
                sample="MC-01",
                revision=1,
                requests=len(writes),
                lookups=len(lookups),
                commits=len(committed),
                history=1,
                audits=1,
                mode=timing,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_manual_case_rejects_stale_sample_and_rechecks_unrelated_reply(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    api = fdg_url + "/api/cases"
    dbfile = tmp_path / "browser.sqlite3"
    compose(page, fdg_url)
    page.locator("textarea[name=reason]").fill(NOTE)
    with connect(dbfile, write=True) as db:
        db.execute("UPDATE samples SET revision=2 WHERE tenant='jc' AND id='MC-01'")
    with page.expect_response(
        lambda r: r.url == api and r.request.method == "POST"
    ) as stale:
        button(page, "创建问题单").click()
    assert (
        stale.value.status == 409
        and stale.value.request.post_data_json["sample_revision"] == 1
    )
    expect(page.locator("form .err").filter(has_text="样本已更新")).to_be_visible()
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 0
    page.reload()
    if MODE == "native":
        page.locator("#issue").click()
    page.locator("input[name=title]").fill(TITLE)
    page.locator("textarea[name=reason]").fill(NOTE)
    written = []

    def mismatch(route):
        if route.request.method != "POST":
            return route.continue_()
        actual = route.fetch().json()
        written.append(actual)
        route.fulfill(
            status=200,
            json={**actual, "operation_id": "old-reply-24", "id": "BC_wrong"},
        )

    page.route(api, mismatch)
    with page.expect_response(api + "/creation-receipt") as read:
        button(page, "创建问题单").click()
    assert len(written) == 1 and read.value.json() == written[0]
    assert written[0]["sample_revision"] == 2
    expect(page.get_by_role("heading", name=TITLE, exact=True)).to_be_visible()
    assert page.url.endswith("#cases/" + written[0]["id"])
    fits(page)
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 1


@pytest.mark.parametrize("width", [390, 1440])
def test_sample_return(logged_page, fdg_url, tmp_path, width):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#samples")
    is_next = MODE == "next"
    search = page.get_by_label("检索样本" if is_next else "搜索样本", exact=True)
    search.fill("MC-01")
    if is_next:
        search.press("Enter")
        expect(page.get_by_text("搜索 “MC-01” 的结果")).to_be_visible()
    matches = page.locator("tbody tr" if is_next else "#matches a")
    expect(matches).to_have_count(1)

    def capture(stage):
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        if folder := os.getenv("FDG_SAMPLE_SHOTS"):
            page.screenshot(
                path=Path(folder) / f"{MODE}-{stage}-{width}.png", animations="disabled"
            )

    capture("catalog")
    if is_next:
        page.get_by_role("link", name="MC-01 详情").click()
    else:
        with page.expect_response(fdg_url + "/api/samples/MC-01") as detail:
            matches.first.click()
        assert detail.value.ok
    expect(page).to_have_url(fdg_url + "/#samples/MC-01")
    issue = page.get_by_role(
        "link" if is_next else "button", name="新建问题单", exact=True
    )
    expect(issue).to_be_visible()
    target = issue.bounding_box()
    assert target is not None
    issue.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(issue).to_be_focused()
    capture("sample")
    issue.press("Enter")
    page.locator("input[name=title]").fill(TITLE)
    page.locator("textarea[name=reason]").fill(NOTE)
    with page.expect_response(
        lambda r: r.url.endswith("/api/cases") and r.request.method == "POST"
    ) as reply:
        page.get_by_role("button", name="创建问题单", exact=True).click()
    assert reply.value.ok
    expect(page.get_by_role("heading", name=TITLE, exact=True)).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT id,owner,state,version FROM cases WHERE tenant='jc' AND sample_id='MC-01'"
        ).fetchall()
        assert [tuple(row) for row in rows] == [
            (reply.value.json()["id"], "fde", "new", 1)
        ]
    page.get_by_role("link", name="查看原始证据", exact=True).click()
    expect(issue).to_be_visible()
    if is_next:
        page.get_by_role("link", name="全部样本", exact=True).click()
    expect(search).to_be_visible()
    capture("return")
    expect(search).to_have_value("MC-01", timeout=1000)
    expect(matches).to_have_count(1)
    assert "MC-01" not in page.evaluate(
        "JSON.stringify([localStorage, sessionStorage])"
    )
    assert target["height"] >= 44
    if is_next:
        page.get_by_role("button", name="清除筛选", exact=True).click()
    else:
        search.clear()
    expect(matches.nth(1)).to_be_visible()
    search.fill("MC-01")
    if is_next:
        search.press("Enter")
    expect(matches).to_have_count(1)
    page.reload()
    expect(search).to_have_value("")


def test_excluded_sample_cannot_be_mistaken_for_match(logged_page, fdg_url):
    page = logged_page(width=390)
    if MODE == "next":
        page.goto(fdg_url + "/#samples")
        page.get_by_role("button", name="待补证", exact=True).click()
        page.get_by_role("link", name="LC-07 详情").click()
        page.get_by_role("link", name="全部样本", exact=True).click()
        expect(page.get_by_role("button", name="待补证", exact=True)).to_have_attribute(
            "aria-pressed", "true"
        )
        expect(page.locator("tbody tr")).to_have_count(1)
        expect(page.get_by_role("link", name="MC-01 详情")).to_have_count(0)
        page.get_by_role("button", name="清除筛选", exact=True).click()
        expect(page.get_by_role("link", name="MC-01 详情")).to_be_visible()
        return
    page.goto(fdg_url + "/#samples/MC-01")
    search = page.get_by_label("搜索样本", exact=True)
    issue = page.get_by_role("button", name="新建问题单", exact=True)
    expect(issue).to_be_visible()
    search.fill("LC-07")
    match = page.locator("#matches a")
    expect(match).to_have_count(1)
    expect(match).to_contain_text("LC-07")
    expect(issue).not_to_be_visible(timeout=800)
    search.fill("未匹配的样本")
    expect(page.get_by_text("没有匹配样本", exact=True)).to_be_visible()
    expect(issue).not_to_be_visible()
    page.get_by_role("button", name="清除筛选", exact=True).click()
    expect(search).to_have_value("")
    expect(issue).to_be_visible()
    search.fill("LC-07")
    match.click()
    expect(
        page.get_by_role("heading", name="客服长对话 · 跨 88 轮的门店核对")
    ).to_be_visible()
    expect(search).to_have_value("LC-07")
    issue.click()
    expect(page.get_by_role("dialog")).to_contain_text("LC-07")


def case_demo(logged_page, fdg_url, width, monkeypatch):
    from fdg import workbench
    from tests.browser.test_issue_optimization import new_issue

    # Identical synthetic issue keys across desktop, mobile and both renderers.
    ids = iter(["BC_filter_40_date", "BC_filter_40_hour"])
    uid = workbench.uid
    monkeypatch.setattr(
        workbench, "uid", lambda prefix: next(ids) if prefix == "BC_" else uid(prefix)
    )
    page = logged_page(width=width)
    first = new_issue(page, fdg_url, "改期后原预约日期未更新")
    second = new_issue(page, fdg_url, "改期后回访时刻待核实")
    assert first != second
    return page, first, second


@pytest.mark.parametrize("width", [390, 1440])
def test_case_filter_keeps_typed_query_and_correct_issue(
    logged_page, fdg_url, tmp_path, width, monkeypatch
):
    from urllib.parse import parse_qs, urlsplit

    from tests.browser.test_case_verification_handoff import move

    page, first, second = case_demo(logged_page, fdg_url, width, monkeypatch)
    search = page.get_by_label("检索问题", exact=True)
    state = page.get_by_label("问题状态", exact=True)
    handoff = page.get_by_label("只看待接手", exact=True)
    choices = page.locator("a[data-state]")
    search.fill("日期未更新")
    with page.expect_response(
        lambda r: "/api/cases?" in r.url and "state=new" in r.url
    ) as response:
        state.select_option("new")
    assert parse_qs(urlsplit(response.value.url).query).get("q") == ["日期未更新"]
    assert [x["id"] for x in response.value.json()] == [first]
    expect(choices).to_have_count(1)
    expect(search).to_have_value("日期未更新")
    expect(page.get_by_role("heading", name="改期后原预约日期未更新")).to_be_visible()
    search.fill("回访时刻")
    handoff.check()
    expect(page.get_by_text("没有匹配的问题单", exact=True).first).to_be_visible()
    expect(search).to_have_value("回访时刻")
    expect(page.locator("[data-move]")).to_have_count(0)
    handoff.uncheck()
    expect(choices).to_have_count(1)
    expect(page.get_by_role("heading", name="改期后回访时刻待核实")).to_be_visible()
    page.reload()
    expect(search).to_have_value("回访时刻")
    expect(choices).to_have_count(1)
    move(page, second, "转为诊断中", "核对原回访时刻")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT id,state,version FROM cases WHERE tenant='jc' ORDER BY id"
            )
        ] == [(first, "new", 1), (second, "diagnosis", 2)]
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_case_controls_remain_reachable(logged_page, fdg_url, width, monkeypatch):
    page, first, second = case_demo(logged_page, fdg_url, width, monkeypatch)
    page.goto(fdg_url + "/#cases/" + first)
    page.reload()
    expect(page.get_by_role("heading", name="改期后原预约日期未更新")).to_be_visible()

    def capture(stage):
        if folder := os.getenv("FDG_CASE_SHOTS"):
            page.screenshot(
                path=Path(folder) / f"{MODE}-{stage}-{width}.png",
                animations="disabled",
                full_page=True,
            )

    controls = [
        page.get_by_role("button", name="搜索", exact=True),
        page.get_by_label("检索问题", exact=True),
        page.get_by_label("问题状态", exact=True),
        page.get_by_role("link", name="查看原始证据", exact=True),
        page.get_by_role("link", name="运行复验", exact=True),
        page.get_by_role("link", name="创建调优任务", exact=True),
        page.get_by_role("button", name="转为诊断中", exact=True),
    ]
    links = page.locator("a[data-state]")
    expect(links).to_have_count(2)
    capture("list")
    selected = page.locator(f'a[data-state][href="#cases/{first}"]')
    visible = selected.evaluate("""link => {
      const box = link.getBoundingClientRect(), list = link.closest("nav,aside").getBoundingClientRect();
      return box.top >= list.top - 1 && box.bottom <= list.bottom + 1
    }""")
    assert controls[3].get_attribute("href") == "#samples/MC-01"
    assert first in controls[4].get_attribute("href") and first in controls[
        5
    ].get_attribute("href")
    target = controls[-1]
    target.focus()
    page.keyboard.press("Shift+Tab")
    page.keyboard.press("Tab")
    expect(target).to_be_focused()
    capture("focus")
    page.keyboard.press("Enter")
    dialog = page.get_by_role("dialog")
    expect(dialog).to_be_visible()
    dialog.get_by_label("本次处理依据").fill("核对原日期和目标时刻")
    capture("dialog")
    page.keyboard.press("Escape")
    expect(dialog).not_to_be_visible()
    expect(target).to_be_focused()
    fits(page)
    measurements = [c.bounding_box() for c in controls]
    if folder := os.getenv("FDG_CASE_SHOTS"):
        (Path(folder) / f"{MODE}-{width}.json").write_text(
            json.dumps(
                {
                    "case": first,
                    "other": second,
                    "width": width,
                    "mode": MODE,
                    "controls": measurements,
                },
                indent=2,
            )
        )
    assert visible, "当前选中的问题单被列表裁切"
    assert all(r and min(r["width"], r["height"]) >= 44 for r in measurements), (
        measurements
    )
