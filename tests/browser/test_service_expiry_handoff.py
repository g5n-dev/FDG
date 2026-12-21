"""A spent customer link must still lead staff to exactly one matching case."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_case_verification_handoff import move
from tests.browser.test_service_handoff import open_form, operator_link, submit
from tests.test_dashboard_review_closure import add_manager

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def record(page, stage, width, report):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    base = OUT / f"round19-service-{MODE}-{stage}-{width}"
    page.screenshot(
        path=base.with_suffix(".png"), full_page=True, animations="disabled"
    )
    base.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )


def expire(path):
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE service_links SET expires='2000-01-01T00:00:00+00:00' WHERE revoked=0"
            ).rowcount
            == 1
        )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("timing", ["before", "accepted", "uncertain"])
def test_service_link_expiry_preserves_draft_and_only_confirmed_receipt(
    browser, logged_page, fdg_url, tmp_path, width, timing
):
    path = tmp_path / "browser.sqlite3"
    url = operator_link(logged_page(width=1440), fdg_url)
    with browser.new_context(viewport={"width": width, "height": 850}) as context:
        visitor = context.new_page()
        visitor.set_default_timeout(5000)
        text = "预约仍未核实，另请核对到账时间"
        open_form(visitor, url, text, True)
        original_outcome = visitor.get_by_role("heading", level=1).inner_text()
        assert original_outcome
        sends = []
        reads = []

        def close_link(route):
            if route.request.method == "POST":
                if timing == "before":
                    expire(path)
                response = route.fetch()
                sends.append(response.status)
                if timing != "before":
                    assert response.ok
                    expire(path)
                if timing == "uncertain":
                    route.fulfill(status=503, json={"detail": "合成回执中断"})
                else:
                    route.fulfill(response=response)
            else:
                response = route.fetch()
                reads.append(response.status)
                route.fulfill(response=response)

        visitor.route("**/api/service/*", close_link)
        with visitor.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as delivered:
            submit(visitor)
        alert = visitor.get_by_role("alert").filter(has_text="原服务渠道")
        expect(alert).to_be_visible(timeout=2400)
        assert sends == ([404] if timing == "before" else [200])
        assert delivered.value.status == (503 if timing == "uncertain" else sends[0])
        assert reads == ([] if timing == "before" else [404])
        with connect(path) as db:
            rows = db.execute(
                "SELECT r.feedback_id,f.case_id FROM service_receipts r JOIN service_followups f ON r.feedback_id=f.feedback_id"
            ).fetchall()
            assert len(rows) == int(timing != "before")
            assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == len(rows)
        expect(visitor.get_by_role("textbox")).to_have_value(text)
        expect(visitor.get_by_role("textbox")).to_have_attribute(
            "readonly", "", timeout=1200
        )
        expect(button(visitor, "提交")).not_to_be_visible()
        expect(button(visitor, "核对提交结果")).not_to_be_visible(timeout=1200)
        expect(button(visitor, "按原内容重试")).not_to_be_visible()
        if timing == "accepted":
            expect(alert).to_contain_text(rows[0][0])
            expect(alert).to_contain_text("无法核对最新进度")
        elif timing == "before":
            expect(alert).to_contain_text("本次内容未登记")
        else:
            expect(alert).to_contain_text("登记结果尚未确认")
            expect(visitor.locator("body")).not_to_contain_text(rows[0][0])
        expect(visitor.get_by_role("heading", level=1)).to_have_text(
            "反馈链接已失效", timeout=900
        )
        expect(visitor.locator("body")).not_to_contain_text(original_outcome)
        expect(visitor.locator("body")).not_to_contain_text("跳过评价直接请求帮助")
        expect(visitor.locator("body")).not_to_contain_text("跟进进度")
        expect(visitor.locator("body")).not_to_contain_text("已登记继续跟进的请求")
        record(
            visitor,
            timing,
            width,
            {
                "post": sends,
                "browser_post": delivered.value.status,
                "read": reads,
                "saved": len(rows),
                "receipt_displayed": timing == "accepted",
                "resubmit": False,
            },
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_departed_issuer_hands_off_the_right_same_title_case_by_receipt(
    browser, logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        add_manager(db)
    peer = logged_page("second-fde", width=width)
    issuer = logged_page(width=1440)
    admin = logged_page("admin")
    with browser.new_context(viewport={"width": width, "height": 850}) as ctx:
        visitor = ctx.new_page()
        note = "客户请求核对预约"
        registered = []
        for operator, separate in ((peer, False), (issuer, True)):
            url = operator_link(operator, fdg_url)
            open_form(visitor, url, note, separate)
            if separate:
                session = admin.request.get(fdg_url + "/api/session").json()
                result = admin.request.delete(
                    fdg_url + "/api/members/fde",
                    headers={"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]},
                )
                assert result.ok, result.text()
            with visitor.expect_response(
                lambda r: r.request.method == "POST" and "/api/service/" in r.url
            ) as response:
                submit(visitor)
            assert response.value.ok
            fid = response.value.json()["receipt"]
            expect(visitor.locator("body")).to_contain_text(fid)
            registered.append(fid)
        with connect(path) as db:
            entries = [
                tuple(row)
                for row in db.execute(
                    "SELECT f.feedback_id,f.case_id,c.owner,c.version FROM service_followups f JOIN cases c ON c.id=f.case_id AND c.tenant=f.tenant WHERE f.tenant='jc' ORDER BY f.separate"
                )
            ]
            assert len(entries) == 2 and [r[0] for r in entries] == registered
            assert entries[0][2:] == ("second-fde", 1) and entries[1][2:] == (
                "服务跟进队列",
                1,
            )
        cid = entries[1][1]
        go(peer, fdg_url, "cases", "问题跟进")
        rows = peer.locator("a[data-state]")
        expect(rows).to_have_count(2)
        for row in entries:
            link = rows.filter(has_text=row[0])
            expect(link).to_have_count(1, timeout=1500)
            expect(link).to_contain_text(row[1])
        expect(rows.filter(has_text=registered[1])).to_contain_text("单独跟进")
        query = peer.get_by_label("检索问题")
        query.fill(registered[1])
        with peer.expect_response("**/api/cases?*") as response:
            button(peer, "搜索").click()
        assert [row["id"] for row in response.value.json()] == [cid]
        expect(rows).to_have_count(1)
        peer.reload()
        expect(query).to_have_value(registered[1])
        expect(rows).to_have_count(1)
        expect(peer.locator(".wb-view")).to_contain_text("服务跟进队列")
        record(
            peer,
            "queue",
            width,
            {"receipts": registered, "rows": entries, "selected": cid},
        )
        move(peer, cid, "转为诊断中", "由值班同事核实第二件事")
        peer.reload()
        expect(peer.locator(".wb-view")).to_contain_text("由值班同事核实第二件事")
        visitor.reload()
        expect(visitor.locator("body")).to_contain_text("跟进进度 · 核实中")
        expect(visitor.locator("body")).to_contain_text(registered[1])
        for forbidden in [
            registered[0],
            cid,
            "second-fde",
            "由值班同事核实第二件事",
            "服务跟进队列",
        ]:
            expect(visitor.locator("body")).not_to_contain_text(forbidden)
        with connect(path) as db:
            final = [
                tuple(row)
                for row in db.execute(
                    "SELECT c.id,c.version,c.state,c.owner FROM service_followups f JOIN cases c ON c.id=f.case_id AND c.tenant=f.tenant WHERE f.tenant='jc' ORDER BY f.separate"
                )
            ]
            assert final == [
                (entries[0][1], 1, "new", "second-fde"),
                (cid, 2, "diagnosis", "second-fde"),
            ]
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='case.diagnosis' AND resource=?",
                    (cid,),
                ).fetchone()[0]
                == 1
            )
        summary = peer.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()
        counts = next(r for r in summary["portfolio"] if r["id"] == "jc")
        assert counts["open"] == counts["feedback"] == 2
        record(
            visitor,
            "handoff",
            width,
            {
                "tenant": "jc",
                "sample": "MC-01",
                "receipts": registered,
                "final": final,
                "feedback": counts["feedback"],
                "open": counts["open"],
                "progress": "核实中",
            },
        )
