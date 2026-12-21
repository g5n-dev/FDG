"""Follow two lookalike budgets through preflight, dispatch and the local ledger."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.test_model_recovery_closure import API


@pytest.mark.parametrize("width", [1440, 390])
def test_identical_model_plans_keep_distinct_quota_and_receipts(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    name = "合成质检预算"
    budgets = {}
    for quota in (600, 1200):
        go(page, fdg_url, "models/new", "登记模型与额度方案")
        page.get_by_label("资源名称").fill(name)
        page.get_by_label("本期总额").fill(str(quota))
        page.locator("[name=terms_confirmed]").check()
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith(API)
        ) as saved:
            button(page, "保存资源").click()
        assert saved.value.ok
        budgets[quota] = saved.value.json()["id"]
        expect(page.locator(".cap-plan").filter(has_text=name)).to_have_count(
            len(budgets)
        )
    first, second = budgets.values()
    assert first != second

    go(page, fdg_url, "models/try", "单次试判")
    picker = page.locator("select[name=model_id]")
    picker.select_option(first)
    fits(page)
    if output := os.getenv("FDG_PROFILE_TRANSITION_SHOTS"):
        mode = os.getenv("FDG_TEST_FRONTEND", "native")
        assert bool(page.locator('script[src*="/_next/"]').count()) == (mode == "next")
        page.screenshot(
            path=Path(output) / f"plan-{mode}-{width}.png",
            full_page=True,
            animations="disabled",
        )
    options = picker.locator("option").filter(has_text=name).all_text_contents()
    assert len(options) == len(set(options)) == 2, options
    summary = page.locator("#cap-infer [data-plan-summary]")
    for quota, mid in budgets.items():
        option = picker.locator(f'option[value="{mid}"]')
        expect(option).to_contain_text(mid)
        expect(option).to_contain_text(f"{quota:,} 次请求")
        expect(option).to_contain_text("后台批处理")
        picker.select_option(mid)
        expect(summary).to_be_visible()
        expect(summary).to_contain_text(mid)
        expect(summary).to_contain_text(f"{quota:,} 次请求")
    with page.expect_response("**/models/infer") as call:
        button(page, "执行并计量").click()
    result = call.value.json()
    assert call.value.ok and result["model_id"] == second and result["actual"] == 1
    expect(page.locator("#cap-answer")).to_contain_text(second)
    picker.select_option(first)
    expect(summary).to_contain_text(first)
    expect(page.locator("#cap-answer")).to_contain_text(second)
    fits(page)

    go(page, fdg_url, "models", "当前资源")
    button(page, "预检依赖与额度").click()
    for quota, mid in budgets.items():
        card = page.locator(".cap-plan").filter(has_text=mid)
        expect(card).to_contain_text(f"总额 {quota:,}")
        quote = page.locator("#cap-verdict .cap-inset").filter(has_text=mid)
        expect(quote).to_contain_text(f"总额 {quota:,} 次请求")
    fits(page)
    target = page.locator("#cap-verdict .cap-inset").filter(has_text=first)
    with page.expect_response("**/models/reserve") as hold:
        target.get_by_role("button", name="预留额度").click()
    reserved = hold.value.json()
    assert (
        hold.value.ok and reserved["model_id"] == first and reserved["reserved"] == 120
    )
    expect(page.get_by_role("heading", name="预留与结算")).to_be_visible()
    page.reload()
    for receipt, mid in [(reserved, first), (result, second)]:
        row = page.locator("tbody tr").filter(has_text=receipt["reservation"])
        expect(row).to_contain_text(mid)
    fits(page)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT model_id, kind, status, reserved, actual FROM cap_ledger "
                "WHERE tenant='jc' AND actor_id='fde' ORDER BY rowid"
            )
        ] == [
            (second, "inference", "settled", 1, 1),
            (first, "manual", "reserved", 120, None),
        ]


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_amount_basis_visible_from_trial_to_refreshed_ledger(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "models/new", "登记模型与额度方案")
    page.get_by_label("资源名称").fill("合成金额方案")
    page.locator("[name=unit]").select_option("cents")
    page.locator("[name=quota]").fill("500")
    page.locator("[name=max_cents_per_call]").fill("7")
    page.locator("[name=terms_confirmed]").check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(API)
    ) as saved:
        button(page, "保存资源").click()
    assert saved.value.ok
    mid = saved.value.json()["id"]
    card = page.locator(".cap-plan").filter(has_text=mid)
    expect(card).to_contain_text("可用 500")
    go(page, fdg_url, "models/try", "单次试判")
    page.locator("[name=model_id]").select_option(mid)
    with page.expect_response("**/models/infer") as call:
        button(page, "执行并计量").click()
    trial = call.value.json()
    assert call.value.ok and trial["actual"] == 7 and trial["estimated"]
    expect(page.locator("#cap-answer")).to_contain_text("估算用量")
    go(page, fdg_url, "models", "当前资源")
    page.get_by_label("样本数", exact=True).fill("1")
    button(page, "预检依赖与额度").click()
    quote = page.locator("#cap-verdict .cap-inset").filter(has_text=mid)
    with page.expect_response("**/models/reserve") as hold:
        quote.get_by_role("button", name="预留额度").click()
    held = hold.value.json()
    assert hold.value.ok and held["reserved"] == 7
    pending = page.locator("tbody tr").filter(has_text=held["reservation"])
    expect(pending.locator("[data-actual]")).to_have_text("—")
    pending.get_by_label("实际用量").fill("3")
    pending.get_by_role("button", name="结算", exact=True).press("Enter")
    expect(pending).to_contain_text("已结算")
    page.reload()
    expect(page.locator("tbody tr")).to_have_count(2)
    fits(page)
    mode = os.environ.get("FDG_TEST_FRONTEND", "native")
    assert bool(page.locator('script[src*="/_next/"]').count()) == (mode == "next")

    def capture(stage):
        if folder := os.environ.get("FDG_USAGE_BASIS_SHOTS"):
            page.screenshot(
                path=Path(folder) / f"{stage}-{mode}-{width}.png",
                full_page=True,
                animations="disabled",
            )

    capture("ledger")
    estimated = page.locator("tbody tr").filter(has_text=trial["reservation"])
    assert "上限估算" in estimated.inner_text()
    expect(estimated.locator("[data-actual]")).to_have_text("7")
    expect(pending).to_contain_text("人工填报")
    expect(pending.locator("[data-actual]")).to_have_text("3")
    expect(page.locator("thead")).not_to_contain_text("实际")
    assert "实际" not in estimated.locator("td").nth(4).evaluate(
        "el=>getComputedStyle(el,'::before').content"
    )
    go(page, fdg_url, "models", "当前资源")
    page.reload()
    expect(card).to_contain_text("可用 490")
    expect(card).to_contain_text("含估算 7 分")
    fits(page)
    capture("budget")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT actor_id,actual,usage_source FROM cap_ledger WHERE tenant='jc' AND model_id=? ORDER BY rowid",
                (mid,),
            )
        ] == [("fde", 7, "ceiling"), ("fde", 3, "manual")]

    # A zero or manually reported amount is not an estimated receipt.
    go(page, fdg_url, "dashboard", "FDE 大盘")
    chart = page.get_by_role("region", name="指标分析")
    chart.get_by_label("分析指标").select_option(label="模型估算记录")
    chart.get_by_label("分组维度").select_option(label="按行业")
    expect(chart.locator("[data-aggregate], output").first).to_contain_text("1 笔")
    chart.get_by_label("分组维度").select_option(label="按租户")
    if mode == "next":
        chart.locator("[data-group]").filter(has_text="1 笔").click()
        chart.get_by_role("button", name="进入智能客服运营查看明细").click()
    else:
        chart.get_by_role("link", name="查看当前租户估算记录").click()
    expect(page.locator(".cap-ledger")).to_contain_text("估算记录")
    page.reload()
    expect(page.locator("tbody tr")).to_have_count(1)
    expect(page.locator("tbody")).to_contain_text(trial["reservation"])
    expect(page.locator("tbody")).not_to_contain_text(held["reservation"])
    fits(page)
    assert page.url.endswith("#models/ledger/by/jc/estimated/0")
    page.goto(fdg_url + "/#models/ledger/by/hl/estimated/0")
    expect(page.get_by_text("台账链接与当前租户不一致", exact=False)).to_be_visible()
    expect(page.locator(".cap-ledger")).to_have_count(0)
