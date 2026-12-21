"""Close after a lost reply. The link, receipt and current case can expire independently."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import fits
from tests.browser.test_service_expiry_handoff import expire
from tests.browser.test_service_handoff import open_form, operator_link, submit

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
NOTE = "核实这笔独立预约，不是上一笔诉求"


@pytest.mark.parametrize("width", [390, 1440])
def test_service_reopen_rechecks_actual_progress_and_stops_on_reissued_or_expired_link(
    browser, logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    operator = logged_page()
    url = operator_link(operator, fdg_url)
    OUT.mkdir(parents=True, exist_ok=True)

    def capture(page, stage):
        fits(page)
        page.screenshot(
            path=OUT / f"round29-service-{MODE}-{stage}-{width}.png",
            full_page=True,
            animations="disabled",
        )

    writes = []
    with (
        browser.new_context(viewport={"width": width, "height": 850}) as first,
        browser.new_context(
            viewport={"width": 1440 if width == 390 else 390, "height": 850}
        ) as second,
    ):
        for ctx in (first, second):
            ctx.on(
                "request",
                lambda r: (
                    writes.append(r.post_data_json)
                    if r.method == "POST" and "/api/service/" in r.url
                    else None
                ),
            )
        page = first.new_page()
        open_form(page, url, NOTE, True)
        responses = []

        def interrupt(route):
            if route.request.method == "POST":
                reply = route.fetch()
                assert reply.ok
                responses.append(reply.json())
            route.fulfill(status=503, json={"detail": "模拟回执和初次核对中断"})

        page.route("**/api/service/*", interrupt)
        submit(page)
        expect(page.get_by_role("button", name="核对提交结果")).to_be_visible()
        page.close()
        [reply] = responses
        fid = reply["receipt"]
        with connect(path) as db:
            [row] = db.execute(
                "SELECT case_id,separate FROM service_followups WHERE tenant='jc' AND feedback_id=?",
                (fid,),
            ).fetchall()
            cid, separate = row
            assert separate == 1
        api = operator.request
        session = api.get(fdg_url + "/api/session").json()
        headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
        assert api.post(
            fdg_url + "/api/cases/" + cid,
            headers=headers,
            data={"state": "diagnosis", "version": 1, "note": "内部核实记录"},
        ).ok
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    "DELETE FROM service_followups WHERE tenant='jc' AND feedback_id=?",
                    (fid,),
                ).rowcount
                == 1
            )
        own = first.new_page()
        peer = second.new_page()
        missing = []
        for visitor in (own, peer):
            visitor.goto(url)
            expect(visitor.locator("body")).to_contain_text(fid)
            missing.append(visitor.locator("body").inner_text())
            assert all(s not in missing[-1] for s in (cid, NOTE, "内部核实记录"))
            assert fid not in visitor.evaluate(
                "JSON.stringify([localStorage,sessionStorage])"
            )
        capture(own, "missing")
        assert "无法确认是否为你" in missing[1]
        with connect(path, write=True) as db:
            db.execute("INSERT INTO service_followups VALUES('jc',?,?,1)", (fid, cid))
        for visitor in (own, peer):
            visitor.reload()
            expect(visitor.locator("body")).to_contain_text("核实中")
            expect(visitor.locator("body")).to_contain_text(fid)
        expect(own.locator("body")).to_contain_text("已登记继续跟进的请求")
        expect(peer.locator("body")).not_to_contain_text("已登记继续跟进的请求")
        own.close()
        peer.close()
        if width == 390:
            expire(path)
        else:
            assert api.post(
                fdg_url + "/api/samples/MC-01/service-link", headers=headers
            ).ok
        expired = []
        for ctx in (first, second):
            visitor = ctx.new_page()
            with visitor.expect_response("**/api/service/*") as response:
                visitor.goto(url)
            assert response.value.status == 404
            expect(visitor.locator("body")).to_contain_text("原服务渠道")
            expired.append(visitor.locator("body").inner_text())
            if ctx == first:
                capture(visitor, "expired")
            assert all(
                s not in expired[-1] for s in (cid, fid, NOTE, "核实中", "内部核实记录")
            )
            expect(
                visitor.get_by_role("button", name="提交", exact=True)
            ).to_have_count(0)
            assert "已登记" not in expired[-1] and "未登记" not in expired[-1]
            with visitor.expect_response("**/api/service/*") as retried:
                visitor.get_by_role("button", name="重试", exact=True).click()
            assert retried.value.status == 404 and retried.value.request.method == "GET"
            expect(visitor.locator("body")).to_contain_text("原服务渠道")
        [case] = api.get(
            fdg_url + "/api/cases", headers=headers, params={"q": fid}
        ).json()
        assert (
            case["id"] == cid and case["version"] == 2 and case["state"] == "diagnosis"
        )
        totals = next(
            r
            for r in api.get(fdg_url + "/api/dashboard", headers=headers).json()[
                "portfolio"
            ]
            if r["id"] == "jc"
        )
        assert totals["feedback"] == totals["open"] == len(writes) == 1
        report = {
            "tenant": "jc",
            "role": "fde",
            "sample": "MC-01",
            "case": cid,
            "receipt": fid,
            "version": 2,
            "source": "visitor",
            "separate": True,
            "submissions": len(writes),
            "feedback": totals["feedback"],
            "open": totals["open"],
            "restored": case["state"],
            "mode": "expired" if width == 390 else "reissued",
            "missing": missing,
            "after": expired,
            "real_messages": 0,
        }
        (OUT / f"round29-service-{MODE}-{width}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2)
        )
        assert all("暂时无法核实" in v and "待核实" not in v for v in missing)
        assert all("勿重复提交" in v and "核实" in v for v in expired)


@pytest.mark.parametrize("width", [390, 1440])
def test_returning_customer_rechecks_reopened_case_without_another_submission(
    browser, logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_case_verification_handoff import move

    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                """UPDATE samples SET trace=replace(trace,'周六','周日'),
            meta=replace(meta,'周六','周日') WHERE tenant='jc' AND id='MC-01'"""
            ).rowcount
            == 1
        )
    staff = logged_page(width=width)
    url = operator_link(staff, fdg_url)
    auth = {
        "X-Tenant": "jc",
        "X-CSRF-Token": staff.request.get(fdg_url + "/api/session").json()["csrf"],
    }

    def post(route, data):
        response = staff.request.post(fdg_url + route, headers=auth, data=data)
        assert response.ok, response.text()
        return response.json()

    def counters():
        portfolio = staff.request.get(fdg_url + "/api/dashboard", headers=auth).json()[
            "portfolio"
        ]
        entry = next(v for v in portfolio if v["id"] == "jc")
        return [entry["feedback"], entry["open"], entry["evaluations"]]

    writes = []
    stage = Path(os.environ.get("FDG_PROGRESS_SHOTS", OUT))
    stage.mkdir(parents=True, exist_ok=True)
    dest = stage / f"round40-{MODE}-{width}"
    with browser.new_context(viewport={"width": width, "height": 870}) as ctx:
        page = ctx.new_page()
        page.on(
            "request",
            lambda r: (
                writes.append(r.method)
                if r.method == "POST" and "/api/service/" in r.url
                else None
            ),
        )
        body = page.locator("body")

        def capture(tag):
            fits(page)
            page.screenshot(
                path=str(dest) + "-" + tag + ".png",
                animations="disabled",
                full_page=True,
            )

        open_form(page, url, "改期后需要再次核对，请保持原时刻")
        follow = page.locator("input[name=followup]")
        label = follow.locator("..")
        follow.focus()
        page.keyboard.press("Shift+Tab")
        page.keyboard.press("Tab")
        expect(follow).to_be_focused()
        touch = label.bounding_box()
        capture("form")
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as created:
            submit(page)
        assert created.value.ok
        fid = created.value.json()["receipt"]
        expect(body).to_contain_text(fid)
        expect(body).to_contain_text("跟进进度 · 待核实")
        capture("receipt")
        [case] = staff.request.get(
            fdg_url + "/api/cases", headers=auth, params={"q": fid}
        ).json()
        cid = case["id"]
        assert case["version"] == 1 and case["state"] == "new"
        assert counters() == [1, 1, 0]
        for version, state in [(1, "diagnosis"), (2, "verification")]:
            post(
                "/api/cases/" + cid,
                {"version": version, "state": state, "note": "内部核实备注"},
            )
        report = post(
            "/api/samples/MC-01/evaluate",
            {
                "sample_revision": 1,
                "gold_version": 1,
                "issue": {"id": cid, "version": 3},
            },
        )
        assert report["report"]["passed"] == 3
        post(
            "/api/cases/" + cid,
            {"version": 3, "state": "closed", "note": "已完成三项复核"},
        )
        assert counters() == [1, 0, 1]
        page.reload()
        expect(body).to_contain_text("本次核查已结束")
        capture("closed")
        staff.goto(fdg_url + "/#cases/" + cid)
        move(staff, cid, "重新打开", "原项需再次核对")
        assert counters() == [1, 1, 1]
        latest = page.request.get(created.value.url).json()
        assert latest["progress"] == "核实中" and latest["receipt"]["receipt"] == fid
        # Deterministic tab resume. The independent read above proves the new state exists.
        page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
        expect(body).to_contain_text("跟进进度 · 核实中", timeout=2400)
        expect(body).not_to_contain_text("本次核查已结束")
        expect(body).to_contain_text(fid)
        refresh = page.get_by_role("button", name="刷新进度", exact=True)
        expect(refresh).to_be_visible()
        assert touch and touch["height"] >= 44
        assert refresh.bounding_box()["height"] >= 44
        capture("reopened")
        for fault in ("offline", "unrelated"):

            def fail(route, fault=fault):
                if fault == "offline":
                    route.fulfill(status=503, json={"detail": "模拟核对中断"})
                else:
                    route.fulfill(
                        json={
                            **latest,
                            "receipt": {**latest["receipt"], "receipt": "fb_other"},
                            "progress": "复核中",
                        }
                    )

            page.route("**/api/service/*", fail, times=1)
            with page.expect_response("**/api/service/*") as unavailable:
                refresh.click()
            assert unavailable.value.request.method == "GET"
            expect(body).to_contain_text("暂时无法核实最新进度")
            expect(body).not_to_contain_text("核实中")
            expect(body).not_to_contain_text("复核中")
            expect(body).not_to_contain_text("fb_other")
            expect(body).to_contain_text(fid)
            capture(fault)
            refresh.focus()
            with page.expect_response("**/api/service/*") as restored:
                page.keyboard.press("Enter")
            assert restored.value.ok and restored.value.request.method == "GET"
            expect(body).to_contain_text("跟进进度 · 核实中")
        page.reload()
        expect(body).to_contain_text("跟进进度 · 核实中")
        assert all(
            text not in body.inner_text()
            for text in (cid, "内部核实备注", "原项需再次核对")
        )
        expire(path)
        with page.expect_response("**/api/service/*") as ended:
            refresh.click()
        assert ended.value.status == 404
        expect(body).to_contain_text("反馈链接已失效")
        for text in (fid, "核实中", "本次核查已结束"):
            expect(body).not_to_contain_text(text)
        expect(page.get_by_role("button", name="提交", exact=True)).to_have_count(0)
        capture("expired")
        assert writes == ["POST"] and counters() == [1, 1, 1]
        with connect(path) as db:
            history = [
                tuple(x)
                for x in db.execute(
                    "SELECT version,state FROM case_updates WHERE tenant='jc' AND case_id=? ORDER BY version",
                    (cid,),
                )
            ]
            assert history == [
                (1, "new"),
                (2, "diagnosis"),
                (3, "verification"),
                (4, "closed"),
                (5, "diagnosis"),
            ]
            assert (
                db.execute(
                    "SELECT count(*) FROM service_followups WHERE tenant='jc' AND feedback_id=? AND case_id=?",
                    (fid, cid),
                ).fetchone()[0]
                == 1
            )
        dest.with_suffix(".json").write_text(
            json.dumps(
                {
                    "tenant": "jc",
                    "actor": "visitor",
                    "handler": "fde",
                    "sample": "MC-01",
                    "receipt": fid,
                    "case": cid,
                    "report": report["id"],
                    "history": history,
                    "feedback": 1,
                    "posts": len(writes),
                    "open": [1, 0, 1],
                    "mode": MODE,
                    "width": width,
                    "touch": touch["height"],
                    "expired": ended.value.status,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


def test_stalled_customer_progress_read_can_recover_without_reposting(
    browser, logged_page, fdg_url
):
    url = operator_link(logged_page(), fdg_url)
    with browser.new_context(viewport={"width": 320, "height": 760}) as context:
        page = context.new_page()
        page.clock.install()
        writes = []
        page.on(
            "request",
            lambda r: (
                writes.append(r.method)
                if r.method == "POST" and "/api/service/" in r.url
                else None
            ),
        )
        open_form(page, url, "核对原始时刻")
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as received:
            submit(page)
        fid = received.value.json()["receipt"]
        body = page.locator("body")
        expect(body).to_contain_text(fid)
        expect(body).to_contain_text("跟进进度 · 待核实")
        refresh = page.get_by_role("button", name="刷新进度", exact=True)
        requests = []
        page.route("**/api/service/*", lambda route: requests.append(route), times=1)
        with page.expect_request("**/api/service/*") as blocked:
            refresh.click()
        expect(refresh).to_be_disabled()
        expect(body).to_contain_text("正在核对最新进度")
        assert len(requests) == 1 and blocked.value.method == "GET"
        page.clock.fast_forward(20000)
        expect(refresh).to_be_enabled(timeout=1500)
        expect(body).to_contain_text("暂时无法核实最新进度")
        expect(body).not_to_contain_text("待核实")
        expect(body).to_contain_text(fid)
        with page.expect_response("**/api/service/*") as retried:
            refresh.click()
        assert retried.value.ok and retried.value.request.method == "GET"
        expect(body).to_contain_text("跟进进度 · 待核实")
        expect(body).to_contain_text(fid)
        assert writes == ["POST"]
        fits(page)
