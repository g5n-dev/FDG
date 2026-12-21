"""Real case recheck, stale confirmation, audit and tenant roll-up in both UIs."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_issue_optimization import new_issue

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def capture(page, label, width):
    OUT.mkdir(parents=True, exist_ok=True)
    fits(page)
    page.screenshot(
        path=OUT / f"round13-case-{MODE}-{label}-{width}.png",
        full_page=True,
        animations="disabled",
    )


def move(page, cid, label, note, expected=200):
    button(page, label).click()
    modal = page.get_by_role("dialog")
    modal.get_by_label("本次处理依据").fill(note)
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/cases/" + cid)
    ) as res:
        modal.get_by_role("button", name="记录并继续").click()
    assert res.value.status == expected, res.value.text()
    if expected == 200:
        expect(modal).not_to_be_visible()
        expect(page.locator(".wb-view")).to_contain_text(note)
    return res.value


def run(page):
    with page.expect_response("**/samples/MC-01/evaluate") as reply:
        button(page, "运行评测").click()
    assert reply.value.ok, reply.value.text()
    assert reply.value.json()["report"]["passed"] == 3
    return reply.value


@pytest.mark.parametrize("width", [390, 1440])
def test_recheck_returns_to_exact_case_and_pins_confirmation_across_two_tabs(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")
    other = new_issue(page, fdg_url, "同样本另一诉求")
    cid = new_issue(page, fdg_url, "需复验预约日期")
    move(page, cid, "转为诊断中", "排查日期问题")
    move(page, cid, "转为待验证", "已核对目标轮")
    page.get_by_role("link", name="运行复验").click()
    first = run(page)
    ref = {"id": cid, "version": 3}
    assert first.request.post_data_json.get("issue") == ref, "复验请求丢失问题单和版本"
    one = first.json()["id"]
    expect(page.locator("#result")).to_contain_text(one)
    capture(page, "report", width)
    page.get_by_role("link", name="返回原问题单").click()
    expect(
        page.get_by_role("heading", name="需复验预约日期", exact=True)
    ).to_be_visible()
    expect(page.locator("[data-verification]")).to_contain_text(one)
    button(page, "验证并关闭").click()
    dialog = page.get_by_role("dialog")
    expect(dialog).to_contain_text(one)
    dialog.get_by_label("本次处理依据").fill("核对首份报告")
    later = page.context.new_page()
    later.goto(fdg_url + "/#cases/" + cid)
    later.get_by_role("link", name="运行复验").click()
    with later.expect_response("**/evaluate/preview") as preview:
        button(later, "预览判定").click()
    assert preview.value.json()["draft"]
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 1
    second = run(later)
    two = second.json()["id"]
    assert two != one
    with page.expect_response("**/cases/" + cid) as stale:
        dialog.get_by_role("button", name="记录并继续").click()
    assert (
        stale.value.status == 409
        and stale.value.request.post_data_json["evaluation_id"] == one
    )
    expect(dialog.get_by_role("alert")).to_contain_text("评测依据已变化")
    capture(page, "stale", width)
    with connect(dbfile) as db:
        assert tuple(
            db.execute(
                "SELECT state,version FROM cases WHERE tenant='jc' AND id=?", (cid,)
            ).fetchone()
        ) == ("verification", 3)
    page.reload()
    expect(page.locator("[data-verification]")).to_contain_text(two)
    closed = move(page, cid, "验证并关闭", "已核对更新后的评测")
    assert closed.request.post_data_json["evaluation_id"] == two
    page.reload()
    expect(page.locator("[data-closure]")).to_contain_text(two)
    expect(page.locator("[data-closure]")).not_to_contain_text(one)
    capture(page, "closed", width)
    dashboard = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    jc = next(r for r in dashboard["portfolio"] if r["id"] == "jc")
    assert jc["open"] == 1 and jc["evaluations"] == 2
    assert [c["id"] for c in dashboard["cases"]] == [other]
    with connect(dbfile) as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT resource,json_extract(detail,'$.evaluation_id') FROM events WHERE tenant='jc' AND action='case.closed'"
            )
        ] == [(cid, two)]
        assert (
            db.execute(
                "SELECT count(*) FROM case_updates WHERE tenant='jc' AND case_id=? AND state='closed'",
                (cid,),
            ).fetchone()[0]
            == 1
        )
    later.reload()
    with later.expect_response("**/samples/MC-01/evaluate") as outdated:
        button(later, "运行评测").click()
    assert outdated.value.status == 409
    later.get_by_role("link", name="返回原问题单").click()
    expect(later.locator("[data-closure]")).to_contain_text(two)


@pytest.mark.parametrize("width", [390, 1440])
def test_gold_and_rule_changes_block_confirmation_until_a_new_formal_report(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")
    cid = new_issue(page, fdg_url, "切换金标与复算")
    move(page, cid, "转为诊断中", "核对合成样本当前版本")
    move(page, cid, "转为待验证", "等待完整报告")
    page.get_by_role("link", name="运行复验").click()
    old = run(page).json()["id"]
    other = page.context.new_page()
    other.goto(fdg_url + "/#cases/" + cid)
    expect(other.locator("[data-verification]")).to_contain_text(old)
    # Simulate a new frozen revision without performing an approval or publication.
    with connect(dbfile, write=True) as db:
        db.execute("""INSERT INTO gold SELECT 'r13-ui-v2',tenant,sample_id,2,expectation,evidence,source,created_at
                    FROM gold WHERE tenant='jc' AND sample_id='MC-01' AND revision=1""")
    with page.expect_response("**/samples/MC-01/evaluate") as obsolete:
        button(page, "运行评测").click()
    assert obsolete.value.status == 409
    expect(page.locator(".wb-view")).to_contain_text("最新冻结金标")
    assert (
        move(other, cid, "验证并关闭", "失效金标不应关单", 409).request.post_data_json[
            "evaluation_id"
        ]
        == old
    )
    page.reload()
    current = run(page)
    assert current.request.post_data_json["gold_version"] == 2
    other.reload()
    expect(other.locator("[data-verification]")).to_contain_text(current.json()["id"])
    # A new comparator can give the same score. The rule revision must still be pinned.
    with connect(dbfile, write=True) as db:
        db.execute("""INSERT INTO series VALUES('jc','rubric:日期','rubric','owner',1,
                   '{"field":"日期","method":"normalize"}','2026-12-19T16:00:00+00:00')""")
    with page.expect_response("**/evaluate/preview") as preview:
        button(page, "预览判定").click()
    assert preview.value.json()["report"]["rules"]["日期"]["revision"] == 1
    move(other, cid, "验证并关闭", "试算不能代替正式报告", 409)
    expect(other.get_by_role("dialog").get_by_role("alert")).to_contain_text("判定规则")
    capture(other, "rule", width)
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 2
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.closed'"
            ).fetchone()[0]
            == 0
        )
    final = run(page)
    assert final.json()["report"]["rules"]["日期"]["revision"] == 1
    page.get_by_role("link", name="返回原问题单").click()
    expect(page.locator("[data-verification]")).to_contain_text(final.json()["id"])
    move(page, cid, "验证并关闭", "核对金标二和判分一")
    page.reload()
    expect(page.locator("[data-closure]")).to_contain_text(final.json()["id"])
    with connect(dbfile) as db:
        assert [
            tuple(r)
            for r in db.execute("""SELECT gold_version,json_extract(report,'$.rules.日期.revision')
                FROM evaluations WHERE tenant='jc' AND sample_id='MC-01' ORDER BY rowid""")
        ] == [(1, 0), (2, 0), (2, 1)]
