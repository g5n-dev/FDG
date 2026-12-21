"""Cross-renderer case writes. Lose the response either side of the SQLite commit."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_case_verification_handoff import MODE, OUT, move, run
from tests.browser.test_issue_optimization import new_issue
from tests.test_sample_access_closure import bind


def capture(page, stage, width):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=OUT / f"round15-case-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


def prepare(page, base, path):
    with connect(path, write=True) as db:
        bind(db)
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")
    cid = new_issue(page, base, "复验响应中断")
    move(page, cid, "转为诊断中", "核实当前问题")
    move(page, cid, "转为待验证", "原证据核对完成")
    page.get_by_role("link", name="运行复验").click()
    reply = run(page)
    assert reply.request.post_data_json["issue"] == dict(id=cid, version=3)
    page.get_by_role("link", name="返回原问题单").click()
    expect(page.locator("[data-verification]")).to_contain_text(reply.json()["id"])
    return cid, reply.json()["id"]


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("failure", ["before", "after", "peer"])
def test_case_lost_write_reconciles_by_receipt_and_never_substitutes_peer(
    logged_page, fdg_url, tmp_path, width, failure
):
    path = tmp_path / "browser.sqlite3"
    page = logged_page(width=width)
    cid, eid = prepare(page, fdg_url, path)
    button(page, "验证并关闭").click()
    modal = page.get_by_role("dialog")
    note = "同样内容的核查说明"
    field = modal.get_by_label("本次处理依据")
    field.fill(note)
    writes = []
    reads = []
    url = fdg_url + "/api/cases/" + cid

    def intercept(route):
        writes.append(route.request.post_data_json)
        if len(writes) > 1:
            return route.continue_()
        if failure == "after":
            assert route.fetch().status == 200
        elif failure == "peer":
            data = (
                {**writes[0], "operation_id": "other-tab-close"}
                if "operation_id" in writes[0]
                else writes[0]
            )
            assert route.fetch(post_data=data).status == 200
        route.abort("failed")

    def lookup(route):
        reads.append(route.request.post_data_json)
        if failure == "after" and len(reads) == 1:
            return route.fulfill(status=503, json={"detail": "合成首读中断"})
        route.continue_()

    page.route(url, intercept)
    page.route(url + "/receipt", lookup)
    modal.get_by_role("button", name="记录并继续").click()
    action = {"before": "按原内容重试", "after": "核对提交结果", "peer": "刷新记录"}[
        failure
    ]
    action_button = modal.get_by_role("button", name=action, exact=True)
    expect(action_button).to_be_visible(timeout=2500)
    assert len(writes) == 1 and reads == writes and writes[0]["evaluation_id"] == eid
    assert writes[0]["operation_id"]
    assert not field.is_editable()
    if failure == "peer":
        expect(modal.get_by_role("alert")).to_contain_text("已变化")
    capture(page, failure, width)
    action_button.click()
    expect(modal).not_to_be_visible()
    expect(page.locator("[data-closure]")).to_contain_text(eid)
    assert len(reads) == (2 if failure == "after" else 1)
    assert len(writes) == (2 if failure == "before" else 1)
    assert all(r == writes[0] for r in reads + writes)
    page.reload()
    expect(page.locator("[data-closure]")).to_contain_text(eid)
    stats = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(t for t in stats["portfolio"] if t["id"] == "jc")["open"] == 0
    with connect(path) as db:
        assert tuple(
            db.execute(
                "SELECT state,version FROM cases WHERE tenant='jc' AND id=?", (cid,)
            ).fetchone()
        ) == ("closed", 4)
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='case.closed' AND resource=?",
                (cid,),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM case_updates WHERE tenant='jc' AND case_id=? AND state='closed'",
                (cid,),
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_exact_closure_report_remains_readable_beyond_recent_history_and_disappears_on_scope_change(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    page = logged_page(width=width)
    cid, eid = prepare(page, fdg_url, path)
    move(page, cid, "验证并关闭", "核实当次依据")
    with connect(path, write=True) as db:
        for i in range(26):
            db.execute(
                """INSERT INTO evaluations SELECT ?,tenant,sample_id,revision,gold_id,gold_version,
            report,created_at,actor FROM evaluations WHERE tenant='jc' AND id=?""",
                (f"later-{i}", eid),
            )
    page.reload()
    expect(page.locator("[data-closure]")).to_contain_text(eid)
    link = page.get_by_role("button", name="查看关闭报告", exact=True)
    expect(link).to_be_visible(timeout=1600)
    with page.expect_response("**/cases/" + cid + "/history/4/evaluation") as saved:
        link.click()
    assert saved.value.json()["id"] == eid
    modal = page.get_by_role("dialog")
    expect(modal).to_contain_text(eid)
    expect(modal).to_contain_text("金标 v1")
    expect(modal).to_contain_text("检查点")
    assert modal.locator("tbody tr td:last-child").first.evaluate(
        """cell => cell.getBoundingClientRect().right <= cell.closest('dialog').getBoundingClientRect().right"""
    ), "核查结论在弹窗外，手机端看不全"
    capture(page, "report", width)
    modal.get_by_role("button", name="关闭", exact=True).first.click()
    with connect(path, write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    with page.expect_response("**/cases/" + cid + "/history/4/evaluation") as denied:
        link.click()
    assert denied.value.status == 404
    expect(page.locator("body")).not_to_contain_text(eid)
    expect(link).to_have_count(0)
    page.reload()
    expect(page.get_by_role("heading", name="复验响应中断", exact=True)).to_be_visible()
    expect(page.locator("body")).not_to_contain_text(eid)
    capture(page, "restricted", width)
