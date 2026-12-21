"""A definitive validation failure on retry reopens the same draft for correction."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_case_verification_handoff import MODE, OUT
from tests.browser.test_service_handoff import open_form, operator_link, submit


@pytest.mark.parametrize("width", [390, 1440])
def test_customer_can_edit_draft_after_interrupted_then_rejected_retry(
    browser, logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    operator = logged_page()
    original = operator_link(operator, fdg_url)
    with browser.new_context(viewport={"width": width, "height": 860}) as ctx:
        page = ctx.new_page()
        open_form(page, original, "单独核对另一项预约", True)
        submit(page)
        expect(page.locator("body")).to_contain_text("已登记继续跟进的请求")
        with connect(path, write=True) as db:
            [row] = db.execute(
                "SELECT * FROM service_followups WHERE tenant='jc' AND separate=1"
            ).fetchall()
            assert (
                db.execute(
                    "DELETE FROM service_followups WHERE feedback_id=?",
                    (row["feedback_id"],),
                ).rowcount
                == 1
            )
        url = operator_link(logged_page(), fdg_url)
        draft = "补充主单资料"
        open_form(page, url, draft)
        attempts = []

        def interrupted(route):
            if route.request.method == "POST":
                attempts.append(route.request.post_data_json)
                if len(attempts) == 1:
                    route.fulfill(status=503, json={"detail": "合成写前中断"})
                    return
            route.continue_()

        page.route("**/api/service/*", interrupted)
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as interrupted_post:
            submit(page)
        assert interrupted_post.value.status == 503
        expect(button(page, "按原内容重试")).to_be_enabled()
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as blocked:
            button(page, "按原内容重试").click()
        assert (
            blocked.value.status == 422
            and len(attempts) == 2
            and attempts[0] == attempts[1]
        )
        expect(page.get_by_role("alert").filter(has_text="未登记")).to_be_visible()
        text = page.get_by_role("textbox")
        expect(text).to_have_value(draft)
        OUT.mkdir(parents=True, exist_ok=True)
        fits(page)
        page.screenshot(path=OUT / f"round37-retry-{MODE}-{width}.png", full_page=True)
        expect(text).to_be_editable(timeout=1500)
        expect(button(page, "按原内容重试")).not_to_be_visible()
        expect(button(page, "核对提交结果")).not_to_be_visible()
        expect(button(page, "提交")).to_be_enabled()
        with connect(path, write=True) as db:
            assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 1
            db.execute("INSERT INTO service_followups VALUES(?,?,?,?)", tuple(row))
        corrected = draft + "，请复核明天预约"
        text.fill(corrected)
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as written:
            submit(page)
        assert written.value.status == 200
        fid = written.value.json()["receipt"]
        expect(page.locator("body")).to_contain_text(fid)
        page.reload()
        expect(page.locator("body")).to_contain_text(fid)
        expect(page.locator("body")).to_contain_text("已登记继续跟进的请求")
        assert (
            len(attempts) == 3 and attempts[-1]["operation"] != attempts[0]["operation"]
        )
        with connect(path) as db:
            [saved] = db.execute(
                "SELECT f.case_id,f.separate,b.comment FROM service_followups f JOIN feedback b ON b.id=f.feedback_id AND b.tenant=f.tenant WHERE f.feedback_id=?",
                (fid,),
            ).fetchall()
            assert (
                saved["case_id"] != row["case_id"]
                and saved["separate"] == 0
                and saved["comment"] == corrected
            )
            assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 2
        (OUT / f"round37-retry-{MODE}-{width}.json").write_text(
            json.dumps(
                {
                    "sample": "MC-01",
                    "tenant": "jc",
                    "role": "visitor",
                    "first_form": "separate",
                    "retry_form": "primary",
                    "attempts": [503, blocked.value.status, written.value.status],
                    "same_form_retried": True,
                    "draft_editable": True,
                    "new_operation_on_edit": True,
                    "two_distinct_cases": True,
                    "receipt": fid,
                    "case": saved["case_id"],
                    "real_messages": 0,
                },
                ensure_ascii=False,
                indent=2,
            )
        )


@pytest.mark.parametrize("written", [True, False])
def test_validation_reply_with_interrupted_lookup_cannot_unlock_unknown_submission(
    browser, logged_page, fdg_url, tmp_path, written
):
    url = operator_link(logged_page(), fdg_url)
    width = 390 if written else 1440
    with browser.new_context(viewport={"width": width, "height": 860}) as ctx:
        page = ctx.new_page()
        draft = "请核实本次预约"
        open_form(page, url, draft)
        operations = []
        queries = []

        def interrupt(route):
            req = route.request
            if req.method == "POST":
                operations.append(req.post_data_json["operation"])
                if len(operations) == 1:
                    route.fulfill(status=503, json={"detail": "合成写前中断"})
                    return
                if written:
                    assert route.fetch().ok
                route.fulfill(status=422, json={"detail": "本次内容未登记，请核对。"})
            else:
                queries.append(req.headers.get("x-fdg-feedback-operation"))
                if len(queries) == 2:
                    route.fulfill(status=503, json={"detail": "核对暂时中断"})
                else:
                    route.continue_()

        page.route("**/api/service/*", interrupt)
        submit(page)
        button(page, "按原内容重试").click()
        expect(page.get_by_role("alert").filter(has_text="勿重复提交")).to_be_visible(
            timeout=2200
        )
        text = page.get_by_role("textbox")
        expect(text).not_to_be_editable()
        expect(text).to_have_value(draft)
        expect(button(page, "按原内容重试")).not_to_be_visible()
        expect(button(page, "提交")).not_to_be_visible()
        button(page, "核对提交结果").click()
        if written:
            expect(page.locator("body")).to_contain_text("已登记继续跟进的请求")
            expect(text).not_to_be_visible()
        else:
            expect(page.get_by_role("alert").filter(has_text="未登记")).to_be_visible()
            expect(text).to_be_editable()
            expect(button(page, "提交")).to_be_enabled()
        assert len(operations) == 2 and operations[0] == operations[1]
        assert queries == [operations[0]] * 3
        with connect(tmp_path / "browser.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == int(
                written
            )
        fits(page)
