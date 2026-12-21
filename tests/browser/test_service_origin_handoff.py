"""Check that a second browser cannot mistake another case for the customer's own."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import fits
from tests.browser.test_case_verification_handoff import MODE, OUT, move
from tests.browser.test_service_handoff import open_form, operator_link, submit


@pytest.mark.parametrize("width", [390, 1440])
def test_same_sample_customer_recovery_never_uses_another_cases_progress(
    browser, logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    staff = logged_page(width=width)
    comment = "两次申请均需核实"
    OUT.mkdir(parents=True, exist_ok=True)
    writes = []

    def capture(page, tag):
        fits(page)
        page.screenshot(
            path=OUT / f"round37-service-{MODE}-{tag}-{width}.png",
            full_page=True,
            animations="disabled",
        )

    def lookup(fid):
        return staff.request.get(
            fdg_url + "/api/cases", params={"q": fid}, headers={"X-Tenant": "jc"}
        ).json()

    def swap(a, b):
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    """UPDATE service_followups SET case_id=CASE WHEN case_id=? THEN ? ELSE ? END
                   WHERE tenant='jc' AND case_id IN (?,?)""",
                    (a, b, a, a, b),
                ).rowcount
                == 2
            )

    with (
        browser.new_context(viewport={"width": width, "height": 860}) as first,
        browser.new_context(viewport={"width": 1830 - width, "height": 860}) as second,
    ):
        for context in (first, second):
            context.on(
                "request",
                lambda r: (
                    writes.append(r.method)
                    if r.method == "POST" and "/api/service/" in r.url
                    else None
                ),
            )
        visitor = first.new_page()
        active = operator_link(logged_page(), fdg_url)
        open_form(visitor, active, comment)
        with visitor.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as result:
            submit(visitor)
        primary = result.value.json()["receipt"]
        expect(visitor.locator("body")).to_contain_text(primary)
        [original] = lookup(primary)
        a = original["id"]
        staff.goto(fdg_url + "/#cases/" + a)
        move(staff, a, "转为诊断中", "内部预约核实")
        renewed = operator_link(logged_page(), fdg_url)
        with visitor.expect_response("**/api/service/*") as gone:
            visitor.reload()
        assert gone.value.status == 404
        expect(visitor.locator("body")).to_contain_text("原服务渠道")
        open_form(visitor, renewed, comment, True)
        lost = []

        def interrupt(route):
            if route.request.method == "POST":
                reply = route.fetch()
                assert reply.ok
                lost.append(reply.json()["receipt"])
            route.fulfill(status=503, json={"detail": "合成响应中断"})

        visitor.route("**/api/service/*", interrupt)
        submit(visitor)
        expect(visitor.get_by_role("button", name="核对提交结果")).to_be_visible()
        visitor.close()
        [separate] = lost
        [independent] = lookup(separate)
        b = independent["id"]
        assert a != b
        swap(a, b)
        owner = first.new_page()
        peer = second.new_page()
        unavailable = []
        for page in (owner, peer):
            page.goto(renewed)
            expect(page.locator("body")).to_contain_text(separate)
            body = page.locator("body").inner_text()
            assert all(x not in body for x in (a, b, comment, primary, "内部预约核实"))
            unavailable.append(body)
        assert "无法确认是否为你" in unavailable[1]
        assert "已登记继续跟进的请求" in unavailable[0]
        capture(owner, "blocked")
        assert all("暂时无法核实" in x and "核实中" not in x for x in unavailable)
        assert lookup(separate) == lookup(primary) == []
        swap(a, b)
        for page in (owner, peer):
            page.reload()
            expect(page.locator("body")).to_contain_text("待核实")
            expect(page.locator("body")).to_contain_text(separate)
            expect(page.locator("body")).not_to_contain_text("核实中")
        capture(owner, "recovered")
        expect(peer.locator("body")).to_contain_text("无法确认是否为你")
        for fid, cid, state, version in [
            (primary, a, "diagnosis", 2),
            (separate, b, "new", 1),
        ]:
            [found] = lookup(fid)
            assert (found["id"], found["state"], found["version"]) == (
                cid,
                state,
                version,
            )
        staff.goto(fdg_url + "/#cases/" + b)
        staff.get_by_label("检索问题").fill(separate)
        staff.get_by_role("button", name="搜索", exact=True).click()
        expect(staff.locator("a[data-state]")).to_have_count(1)
        expect(staff.locator("a[data-state]")).to_contain_text(b)
        expect(staff.locator(".wb-view")).to_contain_text(separate)
        staff.reload()
        expect(staff.locator("a[data-state]")).to_have_count(1)
        expect(staff.locator("a[data-state]")).to_contain_text(b)
        expect(staff.locator(".wb-view")).to_contain_text(separate)
        expect(staff.locator(".wb-view")).not_to_contain_text(primary)
        capture(staff, "staff")
        stats = staff.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()
        totals = next(r for r in stats["portfolio"] if r["id"] == "jc")
        assert totals["feedback"] == totals["open"] == len(writes) == 2
        with connect(path) as db:
            pairs = [
                list(row)
                for row in db.execute(
                    """SELECT f.feedback_id,f.case_id,f.separate,c.state,c.version FROM service_followups f
                   JOIN cases c ON c.tenant=f.tenant AND c.id=f.case_id WHERE f.tenant='jc' ORDER BY f.separate"""
                )
            ]
        assert pairs == [[primary, a, 0, "diagnosis", 2], [separate, b, 1, "new", 1]]
        (OUT / f"round37-service-{MODE}-{width}.json").write_text(
            json.dumps(
                {
                    "tenant": "jc",
                    "role": "fde",
                    "sample": "MC-01",
                    "source": "visitor",
                    "old_status": gone.value.status,
                    "writes": len(writes),
                    "lost_replies": len(lost),
                    "blocked": unavailable,
                    "recovered": pairs,
                    "feedback": totals["feedback"],
                    "open": totals["open"],
                    "real_messages": 0,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
