"""Verify v3 on a second desk while the customer follows an interrupted v4 close."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_case_verification_handoff import MODE, OUT, move, run
from tests.browser.test_service_handoff import open_form, operator_link, submit
from tests.test_dashboard_review_closure import add_manager


@pytest.mark.parametrize("width", [390, 1440])
def test_departed_handler_handoff_rechecks_closing_report_and_customer_reopen(
    browser, logged_page, fdg_url, tmp_path, width
):
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        add_manager(db)
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")
    first = logged_page(width=width)
    next_fde = logged_page("second-fde", width=width)
    admin = logged_page("admin")
    headers = {"X-Tenant": "jc"}

    def feedback(tab, issuer, reason):
        url = operator_link(issuer, fdg_url)
        open_form(tab, url, reason)
        with tab.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as posted:
            submit(tab)
        assert posted.value.ok
        rid = posted.value.json()["receipt"]
        expect(tab.locator("body")).to_contain_text(rid)
        return rid

    with browser.new_context(viewport={"width": width, "height": 880}) as guests:
        visitor = guests.new_page()
        original = feedback(visitor, first, "请核对周日的改期")
        [case] = first.request.get(
            fdg_url + "/api/cases?q=" + original, headers=headers
        ).json()
        cid = case["id"]
        assert case["owner"] == "fde" and case["version"] == 1
        issue_url = fdg_url + "/#cases/" + cid
        path = fdg_url + "/api/cases/" + cid
        first.goto(issue_url)
        move(first, cid, "转为诊断中", "定位原始改期轮次")
        move(first, cid, "转为待验证", "已补原始凭证")
        first.get_by_role("link", name="运行复验").click()
        old = run(first).json()["id"]
        first.get_by_role("link", name="返回原问题单").click()
        expect(first.locator("[data-verification]")).to_contain_text(old)
        sesame = admin.request.get(fdg_url + "/api/session").json()
        assert admin.request.delete(
            fdg_url + "/api/members/fde",
            headers={**headers, "X-CSRF-Token": sesame["csrf"]},
        ).ok
        assert first.request.get(fdg_url + "/api/cases", headers=headers).status == 401
        go(next_fde, fdg_url, "cases", "问题跟进")
        with next_fde.expect_response("**/api/cases?*handoff=true*") as queue:
            next_fde.get_by_label("只看待接手").check()
        [waiting] = queue.value.json()
        assert (
            waiting["needs_handoff"]
            and waiting["id"] == cid
            and waiting["verification"]["id"] == old
        )
        expect(next_fde.locator("[data-verification]")).to_contain_text(old)
        button(next_fde, "验证并关闭").click()
        modal = next_fde.get_by_role("dialog")
        modal.get_by_label("本次处理依据").fill("核对旧单的确认框")
        peer = next_fde.context.new_page()
        peer.set_default_timeout(6000)
        peer.goto(issue_url)
        peer.get_by_role("link", name="运行复验").click()
        latest = run(peer)
        assert latest.request.post_data_json["issue"] == {"id": cid, "version": 3}
        new = latest.json()["id"]
        assert old != new
        with next_fde.expect_response(path) as stale:
            modal.get_by_role("button", name="记录并继续").click()
        assert (
            stale.value.status == 409
            and stale.value.request.post_data_json["evaluation_id"] == old
        )
        expect(modal).to_contain_text("评测依据已变化")
        next_fde.reload()
        expect(next_fde.locator("[data-verification]")).to_contain_text(new)
        button(next_fde, "验证并关闭").click()
        modal.get_by_label("本次处理依据").fill("接手并核对更新后的报告")
        writes = []

        def lose(route):
            writes.append(route.request.post_data_json)
            assert route.fetch().status == 200
            route.abort()

        next_fde.route(path, lose)
        next_fde.route(
            path + "/receipt",
            lambda route: route.fulfill(status=503, json={"detail": "模拟核对中断"}),
            times=1,
        )
        modal.get_by_role("button", name="记录并继续").click()
        check = modal.get_by_role("button", name="核对提交结果")
        expect(check).to_be_visible()
        visitor.reload()
        expect(visitor.locator("body")).to_contain_text(
            "本次核查已结束，办理结果请以业务回执为准"
        )
        addition = feedback(visitor, peer, "仍需核实另一轮改期信息")
        assert addition != original
        visitor.reload()
        expect(visitor.locator("body")).to_contain_text("跟进进度 · 核实中")
        with next_fde.expect_response(path + "/receipt") as checked:
            check.click()
        receipt = checked.value.json()
        assert len(writes) == 1 and writes[0]["evaluation_id"] == new
        assert receipt == dict(
            recorded=True,
            operation_id=writes[0]["operation_id"],
            version=4,
            current_version=5,
            current_state="diagnosis",
        )
        expect(next_fde.locator("[data-closure]")).to_contain_text(new)
        next_fde.reload()
        expect(next_fde.locator("[data-closure]")).to_contain_text(new)
        expect(next_fde.locator(".wb-view")).to_contain_text(addition)
        expect(next_fde.locator(".wb-view")).to_contain_text(original)
        expect(button(next_fde, "转为待验证")).to_be_visible()
        assert (
            next_fde.request.get(
                fdg_url + "/api/cases?handoff=true", headers=headers
            ).json()
            == []
        )
        portfolio = next_fde.request.get(
            fdg_url + "/api/dashboard", headers=headers
        ).json()["portfolio"]
        jc = next(t for t in portfolio if t["id"] == "jc")
        assert (jc["open"], jc["feedback"], jc["evaluations"]) == (1, 2, 2)
        for hidden in [old, new, cid, "second-fde", "接手并核对"]:
            expect(visitor.locator("body")).not_to_contain_text(hidden)
        with connect(dbfile) as db:
            row = db.execute(
                "SELECT version,state,owner FROM cases WHERE tenant='jc' AND id=?",
                (cid,),
            ).fetchone()
            assert tuple(row) == (5, "diagnosis", "second-fde")
            history = [
                list(r)
                for r in db.execute(
                    "SELECT version,state,actor FROM case_updates WHERE tenant='jc' AND case_id=? ORDER BY version",
                    (cid,),
                )
            ]
            assert history == [
                [1, "new", "visitor"],
                [2, "diagnosis", "fde"],
                [3, "verification", "fde"],
                [4, "closed", "second-fde"],
                [5, "diagnosis", "visitor"],
            ]
            assert [
                r[0]
                for r in db.execute(
                    "SELECT json_extract(detail,'$.evaluation_id') FROM events WHERE tenant='jc' AND resource=? AND action='case.closed'",
                    (cid,),
                )
            ] == [new]
        OUT.mkdir(exist_ok=True, parents=True)
        base = OUT / f"round24-departed-{MODE}-{width}"
        for tab in [next_fde, visitor]:
            fits(tab)
        next_fde.screenshot(
            path=base.with_suffix(".png"), full_page=True, animations="disabled"
        )
        visitor.screenshot(
            path=OUT / f"round24-departed-{MODE}-customer-{width}.png",
            animations="disabled",
        )
        base.with_suffix(".json").write_text(
            json.dumps(
                dict(
                    case=cid,
                    tenant="jc",
                    sample="MC-01",
                    departed=401,
                    previous=old,
                    stale=409,
                    latest=new,
                    history=history,
                    feedback=2,
                    open=1,
                    evaluations=2,
                    close_writes=len(writes),
                    closure=receipt["version"],
                    current=receipt["current_version"],
                    progress="核实中",
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
