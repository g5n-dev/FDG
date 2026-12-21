"""Close a visitor tab with an unknown result, then reconcile the exact case in both desks."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import fits, go
from tests.browser.test_case_verification_handoff import move
from tests.browser.test_service_handoff import open_form, operator_link, submit
from tests.test_dashboard_review_closure import add_manager

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
NOTE = "另一个预约尚未确认，保留这笔单独跟进"


def record(page, stage, width, **report):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    base = OUT / f"round22-service-{MODE}-{stage}-{width}"
    page.screenshot(
        path=base.with_suffix(".png"), full_page=True, animations="disabled"
    )
    base.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )


def check_storage(page, url):
    saved = page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    for text in [NOTE, url.split("/")[-1], "MC-01", "fb_", "BC_"]:
        assert text not in saved


def visit(ctx, url):
    page = ctx.new_page()
    page.set_default_timeout(4500)
    page.goto(url)
    return page


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("timing", ["before", "saved", "other"])
def test_reopened_link_correlates_interrupted_feedback_without_draft_or_automatic_post(
    browser, logged_page, fdg_url, tmp_path, width, timing
):
    path = tmp_path / "browser.sqlite3"
    url = operator_link(logged_page(width=1440), fdg_url)
    sends, checks = [], []
    with browser.new_context(viewport={"width": width, "height": 860}) as ctx:
        visitor = ctx.new_page()
        open_form(visitor, url, NOTE, True)
        if timing == "other":
            with browser.new_context() as independent:
                winner = independent.new_page()
                open_form(winner, url, "核对原来的申请")
                submit(winner)
                expect(
                    winner.get_by_role("heading", name="已登记继续跟进的请求")
                ).to_be_visible()

        def interrupt(route):
            if route.request.method == "POST":
                assert not sends, "不能在回读或恢复时重新发送"
                sends.append(route.request.post_data_json)
                if timing != "before":
                    assert route.fetch().status == (409 if timing == "other" else 200)
                route.fulfill(status=503, json={"detail": "模拟写入回执中断"})
            else:
                checks.append(route.request.headers.get("x-fdg-feedback-operation"))
                if len(checks) == 1:
                    route.fulfill(status=503, json={"detail": "模拟只读核对中断"})
                else:
                    route.continue_()

        ctx.route("**/api/service/*", interrupt)
        submit(visitor)
        expect(visitor.get_by_role("button", name="核对提交结果")).to_be_visible()
        check_storage(visitor, url)
        visitor.close()
        with connect(path) as db:
            rows = db.execute(
                "SELECT f.feedback_id,f.case_id,f.separate,c.state FROM service_followups f JOIN cases c ON c.id=f.case_id AND c.tenant=f.tenant"
            ).fetchall()
            assert len(rows) == int(timing != "before")
            assert not rows or tuple(rows[0][2:]) == (int(timing == "saved"), "new")
        restored = visit(ctx, url)
        expect(restored.locator("body")).to_contain_text(
            "回执" if rows else "上次提交", timeout=2200
        )
        assert checks == [sends[0]["operation"]] * 2, "关页重新进入未核对原操作号"
        assert len(sends) == 1
        expect(restored.locator("body")).not_to_contain_text(NOTE)
        check_storage(restored, url)
        if rows:
            expect(restored.locator("body")).to_contain_text(rows[0][0])
            expect(
                restored.get_by_role("button", name="提交", exact=True)
            ).to_have_count(0)
        if timing == "other":
            expect(restored.locator("p.err[role=alert]")).to_contain_text(
                "本次内容未登记"
            )
            expect(restored.locator("body")).not_to_contain_text("已登记继续跟进的请求")
            expect(restored.locator("body")).to_contain_text(
                "此前反馈回执", timeout=1200
            )
            expect(restored.locator("body")).to_contain_text("此前反馈进度 · 待核实")
        elif timing == "saved":
            expect(
                restored.get_by_role("heading", name="已登记继续跟进的请求")
            ).to_be_visible()
            expect(restored.locator("body")).to_contain_text("跟进进度 · 待核实")
        else:
            expect(restored.get_by_role("textbox")).to_have_value("")
            expect(restored.locator("p.err[role=alert]")).to_contain_text("尚未查到")
            expect(restored.get_by_role("button", name="按原内容重试")).to_have_count(0)
        restored.reload()
        expect(restored.locator("body")).to_contain_text(
            {
                "before": "上次提交",
                "other": "本次内容未登记",
                "saved": "跟进进度 · 待核实",
            }[timing]
        )
        assert len(sends) == 1 and checks == [sends[0]["operation"]] * 3
        record(
            restored,
            timing,
            width,
            submissions=len(sends),
            matched_lookups=len(checks),
            stored=len(rows),
            mode=timing,
            receipt=rows[0][0] if rows else None,
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_staff_can_find_already_open_case_after_issuer_leaves_and_continue_once(
    browser, logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    issuer = logged_page()
    peer = logged_page("second-fde", width=width)
    admin = logged_page("admin")
    with browser.new_context(viewport={"width": width, "height": 860}) as ctx:
        visitor = ctx.new_page()
        url = operator_link(issuer, fdg_url)
        open_form(visitor, url, NOTE, True)
        with visitor.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as posted:
            submit(visitor)
        fid = posted.value.json()["receipt"]
        expect(visitor.locator("body")).to_contain_text(fid)
        visitor.close()
        with connect(path) as db:
            cid = db.execute(
                "SELECT case_id FROM service_followups WHERE tenant='jc' AND feedback_id=? AND separate=1",
                (fid,),
            ).fetchone()[0]
        ses = admin.request.get(fdg_url + "/api/session").json()
        assert admin.request.delete(
            fdg_url + "/api/members/fde",
            headers={"X-Tenant": "jc", "X-CSRF-Token": ses["csrf"]},
        ).ok
        go(peer, fdg_url, "cases", "问题跟进")
        row = peer.locator("a[data-state]").filter(has_text=fid)
        expect(row).to_have_count(1)
        expect(row).to_contain_text("待接手", timeout=1500)
        with peer.expect_response("**/api/cases?*handoff=true*") as response:
            peer.get_by_label("只看待接手").check()
        [item] = response.value.json()
        assert (item["id"], item["owner"], item["needs_handoff"], item["version"]) == (
            cid,
            "fde",
            True,
            1,
        )
        peer.reload()
        expect(peer.get_by_label("只看待接手")).to_be_checked()
        expect(row).to_contain_text(cid)
        record(
            peer,
            "queue",
            width,
            tenant="jc",
            sample="MC-01",
            receipt=fid,
            case=cid,
            owner=item["owner"],
            version=item["version"],
            handoff=item["needs_handoff"],
        )
        move(peer, cid, "转为诊断中", "由在岗人员核实预约")
        peer.reload()
        expect(peer.locator(".wb-view")).to_contain_text("由在岗人员核实预约")
        headers = {"X-Tenant": "jc"}
        assert (
            peer.request.get(
                fdg_url + "/api/cases?handoff=true", headers=headers
            ).json()
            == []
        )
        portfolio = peer.request.get(
            fdg_url + "/api/dashboard", headers=headers
        ).json()["portfolio"]
        stats = next(t for t in portfolio if t["id"] == "jc")
        assert stats["open"] == stats["feedback"] == 1
        with connect(path) as db:
            result = db.execute(
                "SELECT owner,version,state FROM cases WHERE tenant='jc' AND id=?",
                (cid,),
            ).fetchone()
            assert tuple(result) == ("second-fde", 2, "diagnosis")
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE tenant='jc' AND resource=? AND action='case.diagnosis'",
                    (cid,),
                ).fetchone()[0]
                == 1
            )
        customer = visit(ctx, url)
        expect(customer.locator("body")).to_contain_text("跟进进度 · 核实中")
        expect(customer.locator("body")).to_contain_text(fid)
        for hidden in (NOTE, cid, "由在岗人员", "second-fde", "待接手"):
            expect(customer.locator("body")).not_to_contain_text(hidden)
        record(
            customer,
            "taken",
            width,
            tenant="jc",
            receipt=fid,
            case=cid,
            owner=result[0],
            version=result[1],
            state=result[2],
            open=stats["open"],
            feedback=stats["feedback"],
            progress="核实中",
        )


@pytest.mark.parametrize("storage", ["competing", "blocked", "expired"])
def test_reopening_competing_or_unknown_feedback_never_infers_an_individual_receipt(
    browser, logged_page, fdg_url, tmp_path, storage
):
    operator = logged_page()
    url = operator_link(operator, fdg_url)
    with browser.new_context(viewport={"width": 390, "height": 840}) as ctx:
        if storage == "blocked":
            ctx.add_init_script("""for(const key of ['localStorage','sessionStorage'])
                Object.defineProperty(window,key,{get(){throw new DOMException('storage disabled','SecurityError')}})""")
        winner = ctx.new_page()
        open_form(winner, url, "原预约仍需确认")
        if storage == "competing":
            other = ctx.new_page()
            open_form(other, url, NOTE, True)
        with winner.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as saved:
            submit(winner)
        fid = saved.value.json()["receipt"]
        expect(
            winner.get_by_role("heading", name="已登记继续跟进的请求")
        ).to_be_visible()
        if storage == "competing":
            submit(other)
            expect(other.locator("p.err[role=alert]")).to_contain_text("本次内容未登记")
            for tab, text in [
                (winner, "已登记继续跟进的请求"),
                (other, "本次内容未登记"),
            ]:
                tab.reload()
                expect(tab.locator("body")).to_contain_text(text)
                check_storage(tab, url)
            other.close()
        if storage == "expired":
            assert (
                winner.evaluate("""() => {
              const keys=Object.keys(localStorage).filter(k=>k.startsWith('fdg:feedback:'))
              for(const k of keys) localStorage.setItem(k,'1')
              return keys.length
            }""")
                == 1
            )
        winner.close()
        unknown = visit(ctx, url)
        expect(unknown.locator("p.err[role=alert]")).to_contain_text(
            "无法确认是否为你上次填写的内容"
        )
        expect(unknown.get_by_role("heading", name="此链接已有反馈")).to_be_visible()
        expect(unknown.locator("body")).to_contain_text(fid)
        expect(unknown.locator("body")).not_to_contain_text("已登记继续跟进的请求")
        expect(unknown.get_by_role("button", name="提交", exact=True)).to_have_count(0)
        if storage == "expired":
            assert not unknown.evaluate(
                "Object.keys(localStorage).some(k=>k.startsWith('fdg:feedback:'))"
            )
        with connect(tmp_path / "browser.sqlite3") as db:
            assert tuple(
                db.execute(
                    "SELECT count(*),sum(separate) FROM service_followups"
                ).fetchone()
            ) == (1, 0)
        record(unknown, storage, 390, receipt=fid, attributed=False, stored=1)
        # A replacement link on the same sample has no inherited attempt.
        operator.reload()
        fresh = operator_link(operator, fdg_url)
        assert fresh != url
        unknown.goto(fresh)
        expect(unknown.get_by_role("textbox")).to_have_value("")
        expect(unknown.locator("body")).not_to_contain_text(fid)
        expect(unknown.locator("body")).not_to_contain_text("上次提交")
