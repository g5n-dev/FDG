"""Two independent customer tabs must never be shown the same successful submission."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect


def open_form(page, url, text, separate=False):
    page.goto(url)
    page.get_by_role("textbox").fill(text)
    page.get_by_label("还需要帮助", exact=False).check()
    if separate:
        page.get_by_label("这是另一件事，请单独跟进").check()


def operator_link(operator, base):
    operator.goto(base + "/#samples/MC-01")
    if os.getenv("FDG_TEST_FRONTEND") == "next":
        operator.get_by_text("服务反馈链接", exact=True).click()
        operator.get_by_role("button", name="生成反馈链接").click()
        return operator.get_by_label("服务反馈链接").input_value()
    operator.locator("#link").click()
    operator.get_by_role("button", name="生成链接").click()
    return operator.locator("#promptBox a").get_attribute("href")


def submit(page):
    page.get_by_role("button", name="提交", exact=True).click()


def capture(page, tag, width):
    kind = os.getenv("FDG_TEST_FRONTEND", "native")
    folder = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
    folder.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=folder / f"round10-service-{kind}-{tag}-{width}.png", full_page=True
    )
    assert page.evaluate("document.documentElement.scrollWidth<=window.innerWidth+1")


@pytest.mark.parametrize("width", [390, 1440])
def test_another_followup_is_not_displayed_as_the_customers_own_submission(
    browser, logged_page, fdg_url, tmp_path, width
):
    url = operator_link(logged_page(width=1440), fdg_url)
    with browser.new_context(viewport={"width": width, "height": 840}) as context:
        primary = context.new_page()
        distinct = context.new_page()
        open_form(primary, url, "原预约还未核实")
        open_form(distinct, url, "这一笔退款也未到账", True)
        submit(primary)
        expect(primary.get_by_text("已登记继续跟进的请求", exact=True)).to_be_visible()
        with distinct.expect_response(
            lambda r: r.request.method == "POST" and "/api/service/" in r.url
        ) as conflict:
            submit(distinct)
        assert conflict.value.status == 409
        expect(distinct.get_by_role("alert").filter(has_text="本次")).to_contain_text(
            "本次", timeout=2500
        )
        expect(distinct.get_by_role("textbox")).to_have_value("这一笔退款也未到账")
        expect(distinct.get_by_text("已登记继续跟进的请求", exact=True)).to_have_count(
            0
        )
        expect(distinct.locator("body")).to_contain_text("新链接")
        capture(distinct, "conflict", width)
        primary.reload()
        expect(primary.locator("body")).not_to_contain_text("这一笔退款也未到账")
        with connect(tmp_path / "browser.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 1
            assert tuple(db.execute("SELECT owner,version FROM cases").fetchone()) == (
                "fde",
                1,
            )


@pytest.mark.parametrize("width", [390, 1440])
def test_service_lost_reply_reconciles_current_status_without_reposting(
    browser, logged_page, fdg_url, tmp_path, width
):
    operator = logged_page(width=1440)
    url = operator_link(operator, fdg_url)
    with browser.new_context(viewport={"width": width, "height": 840}) as context:
        page = context.new_page()
        open_form(page, url, "核对另一笔申请", True)
        writes = []

        def intercept(route):
            if route.request.method != "POST":
                route.continue_()
                return
            reply = route.fetch()
            assert reply.ok
            writes.append(reply.json())
            with connect(tmp_path / "browser.sqlite3") as db:
                cid = db.execute("SELECT id FROM cases").fetchone()[0]
            client = operator.context.request
            session = client.get(fdg_url + "/api/session").json()
            moved = client.post(
                fdg_url + "/api/cases/" + cid,
                headers={"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]},
                data={"state": "diagnosis", "version": 1, "note": "内部复核说明"},
            )
            assert moved.ok, moved.text()
            route.fulfill(status=503, json={"detail": "合成回执中断"})

        page.route("**/api/service/*", intercept)
        submit(page)
        expect(page.get_by_text("跟进进度 · 核实中")).to_be_visible(timeout=4000)
        assert len(writes) == 1
        expect(page.locator("body")).to_contain_text(writes[0]["receipt"])
        expect(page.locator("body")).not_to_contain_text("内部复核说明")
        page.reload()
        expect(page.get_by_text("跟进进度 · 核实中")).to_be_visible()
        capture(page, "recovered", width)
        assert len(writes) == 1


def test_feedback_before_write_interruption_requires_one_explicit_identical_retry(
    browser, logged_page, fdg_url, tmp_path
):
    url = operator_link(logged_page(width=1440), fdg_url)
    with browser.new_context(viewport={"width": 390, "height": 840}) as context:
        page = context.new_page()
        open_form(page, url, "保留未提交的跟进说明", True)
        writes = []
        reads = []

        def interrupt(route):
            if route.request.method == "POST":
                writes.append(route.request.post_data_json)
                if len(writes) == 1:
                    route.fulfill(status=503, json={"detail": "合成写前中断"})
                    return
            else:
                reads.append(route.request.headers.get("x-fdg-feedback-operation"))
                if len(reads) == 1:
                    route.fulfill(status=503, json={"detail": "合成回查中断"})
                    return
            route.continue_()

        page.route("**/api/service/*", interrupt)
        submit(page)
        check = page.get_by_role("button", name="核对提交结果")
        retry = page.get_by_role("button", name="按原内容重试")
        expect(check).to_be_visible()
        expect(retry).not_to_be_visible()
        expect(page.get_by_role("textbox")).to_have_attribute("readonly", "")
        expect(page.get_by_role("textbox")).to_have_value("保留未提交的跟进说明")
        assert len(writes) == 1 and reads == [writes[0]["operation"]]
        check.click()
        expect(retry).to_be_visible()
        assert len(writes) == 1
        with connect(tmp_path / "browser.sqlite3") as db:
            assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 0
        retry.click()
        expect(page.get_by_text("已登记继续跟进的请求", exact=True)).to_be_visible()
        assert writes == [writes[0]] * 2 and reads == [writes[0]["operation"]] * 3
        with connect(tmp_path / "browser.sqlite3") as db:
            assert tuple(
                db.execute(
                    "SELECT count(*),sum(separate) FROM service_followups"
                ).fetchone()
            ) == (1, 1)
