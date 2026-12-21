"""Test the mounted A2UI Basic renderer in an isolated, real browser."""

import os

import pytest
from playwright.sync_api import expect


@pytest.fixture(autouse=True)
def compare_entry(monkeypatch):
    monkeypatch.setenv(
        "FDG_TEST_FRONTEND",
        os.getenv("FDG_COMPARE_FRONTEND", os.getenv("FDG_TEST_FRONTEND", "native")),
    )


@pytest.mark.parametrize("width", [1440, 390])
def test_nonblind_latest_values_and_reconnect_readonly(logged_page, fdg_url, width):
    p = logged_page(width=width)
    p.goto(fdg_url + "/#samples/MC-01/compare")
    panel = p.locator("[data-compare-surface]")
    panel.get_by_role("button", name="打开非盲对照卡").click()
    expect(panel).to_contain_text("A2u · 参照改写")
    expect(panel).to_contain_text("B2u · 当前原文")
    expect(panel).to_contain_text("[6, 11) 还是这个点")
    panel.get_by_label("期望日期").fill("周六")
    panel.get_by_label("期望时刻").fill("10:00")
    panel.get_by_label("修订依据").fill("初始想法")
    panel.get_by_label("期望日期").fill("周日")
    panel.get_by_label("期望时刻").fill("09:00")
    panel.get_by_label("修订依据").fill("根据第一轮顺延一天，时刻不变。")
    submit = panel.get_by_role("button", name="确认并送审")
    with p.expect_response("**/api/compare-surfaces/MC-01/actions") as sent:
        submit.click()
    response = sent.value
    assert response.status == 200
    ctx = response.request.post_data_json["action"]["context"]
    assert (
        ctx["weekday"] == "周日"
        and ctx["time"] == "09:00"
        and ctx["reason"] == "根据第一轮顺延一天，时刻不变。"
    )
    rid = response.json()["receipt"]["id"]
    expect(panel).to_contain_text(rid)
    expect(panel).to_contain_text("只读回执")
    expect(panel).to_contain_text("周日 09:00")
    expect(submit).to_have_count(0)
    expect(panel.locator("input,textarea")).to_have_count(0)
    p.reload()
    panel.get_by_role("button", name="打开非盲对照卡").click()
    expect(panel).to_contain_text(rid)
    expect(submit).to_have_count(0)
    assert p.evaluate("document.documentElement.scrollWidth <= innerWidth + 1")
    p.goto(fdg_url + "/#samples/MC-02/compare")
    p.locator("[data-trajectory-examples]").wait_for()
    expect(panel).to_have_count(0)


def test_malformed_action_binding_keeps_card_closed(logged_page, fdg_url):
    p = logged_page()

    def corrupt(route):
        response = route.fetch()
        data = response.json()
        components = data["message"]["createSurface"]["components"]
        next(n for n in components if n["id"] == "time")["value"]["@path"] = (
            "/gold/answer"
        )
        route.fulfill(response=response, json=data)

    p.route("**/api/compare-surfaces/MC-01", corrupt)
    p.goto(fdg_url + "/#samples/MC-01/compare")
    panel = p.locator("[data-compare-surface]")
    panel.get_by_role("button", name="打开非盲对照卡").click()
    expect(panel.get_by_role("alert")).to_contain_text("未经授权")
    expect(panel.locator("form")).to_have_count(0)


def test_lost_receipt_replay_and_status_recovery(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#samples/MC-01/compare")
    panel = page.locator("[data-compare-surface]")
    panel.get_by_role("button", name="打开非盲对照卡").click()
    panel.get_by_label("期望日期").fill("周日")
    panel.get_by_label("期望时刻").fill("09:00")
    panel.get_by_label("修订依据").fill("周六顺延一个日历日。")
    captured = []

    def lose_response(route):
        for _ in range(2):
            r = route.fetch()
            assert r.status == 200
            captured.append(r.json())
        route.abort("failed")

    page.route("**/api/compare-surfaces/MC-01/actions", lose_response)
    panel.get_by_role("button", name="确认并送审").click()
    expect(panel.get_by_role("alert")).to_contain_text("送审结果待确认")
    assert len(captured) == 2 and captured[0] == captured[1]
    expect(panel).not_to_contain_text("只读回执")
    expect(panel.get_by_label("修订依据")).to_have_value("周六顺延一个日历日。")
    panel.get_by_role("button", name="重新核对送审状态").click()
    expect(panel).to_contain_text("只读回执")
    expect(panel).to_contain_text(captured[0]["receipt"]["id"])
    expect(panel.locator("form")).to_have_count(0)
