"""Isolated workbench verification of objective scope and original reply evidence."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from tests.browser.test_opt_browser import click, fits, request
from tests.test_capabilities import PENDING, request_body, sample

EVIDENCE = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def screenshot(page, name):
    EVIDENCE.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=EVIDENCE / (name + ".png"), full_page=True, animations="disabled"
    )


def create(page, automated):
    path = "**/api/optimization/automated-runs" if automated else "**/api/optimization"
    button = (
        "核对日期并交接"
        if page.get_by_label("调优目标", exact=True).input_value() == "dialogue.date"
        else ("冻结样本并启动迭代" if automated else "冻结快照并创建任务")
    )
    with page.expect_response(path) as response:
        page.get_by_role("button", name=button, exact=True).click()
    assert response.value.ok, response.value.text()
    return response.value.json()


@pytest.mark.parametrize("automated", [False, True])
def test_date_target_hands_off_without_success_gate(logged_page, fdg_url, automated):
    page = logged_page(width=390)
    page.goto(fdg_url + ("/#automation" if automated else "/#optimization/new"))
    target = page.get_by_label("调优目标", exact=True)
    expect(target).to_have_value("reply.success.condition")
    target.select_option("dialogue.date")
    page.get_by_label("任务名称", exact=True).fill("修正第二轮相对日期未继承")
    expect(page.locator("[data-objective-note]")).to_contain_text("人工")
    fits(page)
    run = create(page, automated)
    assert run["config"]["objective"] == "dialogue.date"
    assert run["state"] == "handoff" and "gate" not in run
    expect(page.locator("[data-objective]")).to_contain_text("日期")
    expect(
        page.locator("[data-opt=gate], [data-opt=search], [data-opt=approve]")
    ).to_have_count(0)
    expect(page.get_by_role("button", name="启动后台迭代")).to_have_count(0)
    expect(page.get_by_text("查看审批与实验", exact=True)).to_have_count(0)
    block = page.locator("[data-objective]")
    expect(block).to_contain_text("MC-01")
    expect(block.get_by_text("不符合", exact=True)).to_have_count(2)
    fits(page)
    if automated:
        screenshot(page, "date-handoff")
        page.get_by_role("link", name="查看交接清单").click()
    expect(page.locator("[data-opt=export]")).to_be_visible()
    with page.expect_download() as download:
        click(page, "export")
    payload = json.loads(download.value.path().read_text())
    assert payload["checks"] == run["objective_checks"]
    block.locator('a[href^="#samples/MC-01/"]').first.click()
    expect(page.locator("[name=gold]")).to_have_value("1")
    page.goto(fdg_url + "/#optimization/copy/" + run["id"])
    expect(page.get_by_label("调优目标", exact=True)).to_have_value("dialogue.date")


def clean_source(page, url):
    session = page.request.get(url + "/api/session").json()
    headers = {"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]}
    payload = request_body(
        *(
            sample(
                "clean-" + state,
                user="核对当前预约",
                reply=text,
                events=[dict(PENDING, status=state)],
            )
            for state, text in [
                ("PENDING", "申请已受理，等待确认。"),
                ("REJECTED", "预约失败。"),
                ("CONFIRMED", "预约成功。"),
            ]
        )
    )
    base = url + "/api/capabilities/imports/"
    result = page.request.post(base + "preview", data=payload, headers=headers)
    assert result.ok, result.text()
    body = dict(
        payload, preview_digest=result.json()["preview_digest"], confirmed_mapping=True
    )
    batch = page.request.post(base + "commit", data=body, headers=headers)
    assert batch.ok, batch.text()
    assert batch.json()["stats"]["false_claims"] == 0
    samples = request(page, url, "").json()["samples"]
    records = [x for x in samples if x["request_id"].startswith("clean-")]
    assert len(records) == 3 and len({x["source"] for x in records}) == 1
    return records[0]["source"]


def test_simulation_only_has_no_approval_entry_on_either_screen(logged_page, fdg_url):
    page = logged_page()
    source = clean_source(page, fdg_url)
    page.goto(fdg_url + "/#optimization/new")
    page.get_by_label("筛选来源").select_option(source)
    run = create(page, False)
    expect(page.locator("[data-observed]")).to_contain_text("0 / 3")
    expect(page.locator("[data-simulation]")).to_contain_text("2 / 3")
    click(page, "search")
    expect(page.locator("[data-candidate]")).to_contain_text("0 / 3")
    click(page, "gate")
    expect(page.locator("[data-historical-check]")).to_contain_text("未通过")
    expect(page.get_by_text("查看审批与实验", exact=True)).to_have_count(0)
    fits(page)
    screenshot(page, "simulation-only")
    page.goto(fdg_url + "/#automation/" + run["id"])
    expect(page.locator("[data-observed]")).to_contain_text("0 / 3")
    expect(page.locator("[data-historical-check]")).to_contain_text("未通过")
    expect(page.get_by_text("验收通过", exact=True)).to_have_count(0)
    expect(page.get_by_text("查看审批与实验", exact=True)).to_have_count(0)
    page.set_viewport_size({"width": 390, "height": 844})
    fits(page)
    approver = logged_page("approver")
    approver.goto(fdg_url + "/#experiments/" + run["id"])
    expect(approver.locator(".opt-root")).to_contain_text("尚未满足实验条件")
    expect(approver.locator("[data-opt=approve]")).to_have_count(0)
