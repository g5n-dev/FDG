"""Check that FDEs can trace a failed goal to the affected replay sample."""

import re

import pytest
from playwright.sync_api import expect

from .test_opt_browser import click, fits, submit


@pytest.fixture
def run_page(logged_page, fdg_url):
    page = logged_page("fde", width=390, height=844)
    page.goto(fdg_url + "/#optimization/new")
    submit(page)
    return page


def test_search_retains_earlier_misses_and_filters_out_passing_candidate(run_page):
    page = run_page
    report = page.locator("[data-intent-report]")
    click(page, "step")
    expect(report).to_contain_text("待处理 2 个")
    expect(report.locator("[data-intent-repair]")).to_have_count(0)
    click(page, "search")
    expect(report).to_be_visible()
    expect(report).to_contain_text("待处理 0 个")
    expect(report).to_contain_text("开发集已修复 2 个")
    expect(page.locator("[data-opt=gate]")).to_be_visible()
    expect(page.locator("[data-open] option:checked")).to_contain_text(
        "R1 有未达标候选"
    )
    rows = report.locator("[data-intent-row]")
    expect(rows).to_have_count(3)

    # The first changed sample is the fix. The other false claim is still present.
    for number, sample, status in [(1, "MC-02", "已拒绝"), (2, "MC-01", "待确认")]:
        row = rows.filter(has_text=f"R1 · {number}")
        expect(row).to_be_visible()
        for summary in row.locator("details:not([open]) > summary").all():
            summary.click()
        expect(row).to_contain_text("误报", use_inner_text=True)
        expect(row).to_contain_text(sample, use_inner_text=True)
        repair = row.locator("[data-intent-repair]")
        expect(repair).to_contain_text("R2·1")
        expect(repair).to_contain_text(f"「{status}」不再回复成功")
        expect(repair).to_contain_text("误报 1 → 0")
    winner = rows.filter(has_text="R2 · 1")
    expect(winner).to_contain_text(re.compile("达标|可验收|符合|通过"))
    page.locator("[data-intent-only]").check()
    expect(winner).to_be_hidden()
    expect(rows.filter(has_text="R1 · 1")).to_be_visible()
    expect(rows.filter(has_text="R1 · 2")).to_be_visible()
    fits(page)

    page.reload()
    expect(report).to_be_visible()
    expect(page.locator("[data-open] option:checked")).to_contain_text(
        "R1 有未达标候选"
    )
    expect(page.locator("[data-open] option:checked")).to_contain_text("待处理 0 个")
    expect(report.locator("[data-intent-repair]")).to_have_count(2)
    page.locator("[data-intent-only]").uncheck()
    expect(winner).to_be_visible()
    expect(rows.filter(has_text="R1 · 1")).to_contain_text("MC-02")
    fits(page)


def test_sandbox_flags_lost_confirmation_even_when_false_claims_reach_zero(run_page):
    page = run_page
    page.locator('[name=opt-allow][value="CONFIRMED"]').uncheck()
    click(page, "replay")
    trial = page.locator("[data-results] [data-intent-trial]")
    expect(trial).to_be_visible()
    expect(trial).to_contain_text(re.compile("正确确认|漏报"))
    expect(trial).to_contain_text("MC-03")
    expect(trial).not_to_contain_text("LC-07")
    fits(page)
