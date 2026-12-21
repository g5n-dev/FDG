"""A confirmed transition is historical if the customer has already followed up."""

import json
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_case_receipt_handoff import capture
from tests.browser.test_case_verification_handoff import MODE, OUT, move, run
from tests.browser.test_service_handoff import open_form, operator_link, submit


@pytest.mark.parametrize("width", [390, 1440])
def test_customer_reopens_between_close_commit_and_receipt_read(
    browser, logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),meta=replace(meta,'周六','周日')
                      WHERE tenant='jc' AND id='MC-01'""")

    def customer_request(visitor, text):
        url = operator_link(logged_page(width=width), fdg_url)
        open_form(visitor, url, text)
        with visitor.expect_response(
            lambda r: "/api/service/" in r.url and r.request.method == "POST"
        ) as res:
            submit(visitor)
        assert res.value.ok
        expect(visitor.get_by_text("已登记继续跟进的请求", exact=True)).to_be_visible()
        return res.value.json()["receipt"]

    with browser.new_context(viewport={"width": width, "height": 850}) as guest:
        visitor = guest.new_page()
        first = customer_request(visitor, "改期后的回访仍需核实")
        [case] = page.request.get(
            fdg_url + "/api/cases", headers={"X-Tenant": "jc"}
        ).json()
        cid = case["id"]
        page.goto(fdg_url + "/#cases/" + cid)
        move(page, cid, "转为诊断中", "核实当前问题")
        move(page, cid, "转为待验证", "补齐证据")
        page.get_by_role("link", name="运行复验").click()
        eid = run(page).json()["id"]
        page.get_by_role("link", name="返回原问题单").click()
        expect(page.locator("[data-verification]")).to_contain_text(eid)
        page.get_by_role("button", name="验证并关闭", exact=True).click()
        dialog = page.get_by_role("dialog")
        dialog.get_by_label("本次处理依据").fill("仅限内部复核的记录")
        path_url = fdg_url + "/api/cases/" + cid
        writes = []

        def drop_response(route):
            writes.append(route.request.post_data_json)
            assert route.fetch().status == 200
            route.abort()

        page.route(path_url, drop_response)
        page.route(
            path_url + "/receipt",
            lambda route: route.fulfill(status=503, json={"detail": "合成中断"}),
            times=1,
        )
        dialog.get_by_role("button", name="记录并继续").click()
        check = dialog.get_by_role("button", name="核对提交结果")
        expect(check).to_be_visible()
        visitor.reload()
        expect(visitor.locator("body")).to_contain_text(
            "本次核查已结束，办理结果请以业务回执为准"
        )
        for internal in (eid, cid, "仅限内部复核的记录"):
            expect(visitor.locator("body")).not_to_contain_text(internal)
        capture(visitor, "customer-closed", width)
        later = guest.new_page()
        second = customer_request(later, "仍未收到回访，请继续核实")
        assert first != second
        later.reload()
        expect(later.locator("body")).to_contain_text("核实中")
        capture(later, "customer-reopened", width)
        with page.expect_response(path_url + "/receipt") as reply:
            check.click()
        ack = reply.value.json()
        assert ack == dict(
            recorded=True,
            version=4,
            current_version=5,
            current_state="diagnosis",
            operation_id=writes[0]["operation_id"],
        )
        expect(page.locator(".wb-view")).to_contain_text("仍未收到回访，请继续核实")
        page.reload()
        expect(page.locator("[data-move=verification]")).to_be_visible()
        expect(page.locator("[data-closure]")).to_contain_text(eid)
        assert len(writes) == 1
        capture(page, "resumed", width)
        stats = page.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()
        tenant = next(t for t in stats["portfolio"] if t["id"] == "jc")
        assert tenant["open"] == tenant["evaluations"] == 1
        assert [r["id"] for r in stats["cases"]] == [cid]
        with connect(path) as db:
            history = [
                list(r)
                for r in db.execute(
                    "SELECT version,state FROM case_updates WHERE tenant='jc' AND case_id=? ORDER BY version",
                    (cid,),
                )
            ]
            assert history == [
                [1, "new"],
                [2, "diagnosis"],
                [3, "verification"],
                [4, "closed"],
                [5, "diagnosis"],
            ]
            assert (
                db.execute(
                    "SELECT count(*) FROM service_followups WHERE tenant='jc' AND case_id=?",
                    (cid,),
                ).fetchone()[0]
                == 2
            )
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='case.closed' AND resource=?",
                    (cid,),
                ).fetchone()[0]
                == 1
            )
        ack.pop("operation_id")
        (OUT / f"round15-case-{MODE}-flow-{width}.json").write_text(
            json.dumps(
                dict(
                    tenant="jc",
                    case=cid,
                    evaluation=eid,
                    history=history,
                    ack=ack,
                    feedback=2,
                    open_cases=tenant["open"],
                    writes=len(writes),
                ),
                ensure_ascii=False,
                indent=2,
            )
        )
