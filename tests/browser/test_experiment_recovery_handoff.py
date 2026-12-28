"""A missing baseline and a lost race must not leave a false receipt onscreen."""

import os

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.browser.test_opt_browser import fits, open_run, request
from tests.next.test_optimization_evidence import screenshot
from tests.support import client_for
from tests.test_experiment_recovery_closure import lose_receipt, recover_receipt
from tests.test_experiment_return_closure import past_observations
from tests.test_optimization import act

MODE = os.getenv("FDG_TEST_FRONTEND", "native")


@pytest.mark.parametrize("width", [390, 1440])
def test_experiment_recovery_handoff(logged_page, fdg_url, tmp_path, width):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    rid = run["id"]
    page = logged_page(width=width)
    open_run(page, fdg_url, rid)
    root = page.locator(".opt-root")
    stop = page.locator("[data-opt=stop]")
    expect(page.locator("[data-opt=finish]")).to_be_visible()
    lose_receipt(app)
    with page.expect_response("**/api/optimization/" + rid + "/stop") as missing:
        stop.click()
    assert missing.value.ok
    first = missing.value.json()
    assert first["state"] == "reconcile" and not first["restore"]["verified"]
    for reload in (False, True):
        if reload:
            page.reload()
        expect(root).to_contain_text("无法读取隔离目标")
        expect(root).not_to_contain_text("候选流量归零")
        expect(root).not_to_contain_text("当前未采集请求")
        expect(root).to_contain_text("60 条观测未计入改善结论")
        expect(page.locator("[data-opt=finish],[data-feed]")).to_have_count(0)
        expect(stop).to_have_text("重新核实恢复回执")
        fits(page)
    screenshot(page, f"round14-experiment-{MODE}-missing-{width}")
    recover_receipt(app)
    with page.expect_response("**/api/optimization/" + rid + "/stop") as recovered:
        stop.click()
    result = recovered.value.json()
    assert recovered.value.ok and result["restore"]["verified"]
    assert result["version"] == run["version"] + 2
    assert result["target"]["pct"] == 0 and "proposal" not in result
    expect(root).to_contain_text("候选流量归零")
    page.reload()
    expect(root).to_contain_text("候选流量归零")
    expect(root).to_contain_text("60 条观测未计入改善结论")
    expect(stop).to_have_count(0)
    fits(page)
    assert request(page, fdg_url, "/" + rid).json()["restore"] == result["restore"]
    screenshot(page, f"round14-experiment-{MODE}-recovered-{width}")


@pytest.mark.parametrize("width", [390, 1440])
def test_stale_finish_rereads_stop_instead_of_replaying(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=width)
    rid = run["id"]
    open_run(page, fdg_url, rid)
    finish = page.locator("[data-opt=finish]")
    expect(finish).to_be_visible()
    with client_for(app, "approver") as other:
        stopped = act(other, run, "stop")
    assert stopped["state"] == "restored"
    with page.expect_response("**/api/optimization/" + rid + "/finish") as conflict:
        finish.click()
    assert conflict.value.status == 409
    root = page.locator(".opt-root")
    expect(root).to_contain_text("候选流量归零", timeout=2500)
    expect(root).to_contain_text("已读取最新回执")
    expect(root).to_contain_text("60 条观测未计入改善结论")
    expect(page.locator("[data-opt=finish],[data-opt=stop],[data-feed]")).to_have_count(
        0
    )
    fits(page)
    latest = request(page, fdg_url, "/" + rid).json()
    assert latest["version"] == run["version"] + 1 and "proposal" not in latest
    assert [
        x["action"] for x in latest["history"] if x["action"] in ("stop", "finish")
    ] == ["stop"]
    screenshot(page, f"round14-experiment-{MODE}-conflict-{width}")


def test_lost_stop_reply_and_read_failure_can_retry_without_a_write(
    logged_page, fdg_url, tmp_path
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=390)
    rid = run["id"]
    open_run(page, fdg_url, rid)
    path = "**/api/optimization/" + rid
    writes = []

    def lose_response(route):
        reply = route.fetch()
        assert reply.ok
        writes.append(reply.json()["version"])
        route.abort("failed")

    page.route(path + "/stop", lose_response)
    page.route(
        path,
        lambda route: route.fulfill(status=503, json={"detail": "临时不可读"}),
        times=1,
    )
    page.locator("[data-opt=stop]").click()
    root = page.locator(".opt-root")
    expect(root).to_contain_text("暂时无法核实最新回执", timeout=2500)
    expect(root).not_to_contain_text("分流中")
    expect(page.locator("[data-opt=finish],[data-opt=stop],[data-feed]")).to_have_count(
        0
    )
    page.get_by_role("button", name="重新读取回执").click()
    expect(root).to_contain_text("候选流量归零")
    expect(root).to_contain_text("60 条观测未计入改善结论")
    fits(page)
    assert writes == [run["version"] + 1]
    assert request(page, fdg_url, "/" + rid).json()["version"] == writes[0]
    screenshot(page, f"round14-experiment-{MODE}-read-retry-390")


@pytest.mark.parametrize("width", [390, 1440])
def test_finish_cannot_credit_observation_outside_verified_window(
    logged_page, fdg_url, tmp_path, width
):
    from fdg.opt_target import deadline

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    page = logged_page(width=width)
    rid = run["id"]
    open_run(page, fdg_url, rid)
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_exposures SET at=? WHERE tenant='jc' AND run_id=? AND request_id='control-1'",
                (deadline(-300 if width == 390 else 300), rid),
            ).rowcount
            == 1
        )
    with page.expect_response("**/api/optimization/" + rid + "/finish") as reply:
        page.locator("[data-opt=finish]").click()
    assert reply.value.ok
    result = reply.value.json()
    assert result["outcome"] == "interrupted" and "proposal" not in result
    assert result["restore"]["verified"] and result["target"]["pct"] == 0
    root = page.locator(".opt-root")
    for reload in (False, True):
        if reload:
            page.reload()
        expect(root).to_contain_text("60 条观测未计入改善结论")
        expect(root).to_contain_text("未生成改善提案")
        expect(root).not_to_contain_text("本地误报率下降")
        fits(page)
    screenshot(page, f"round14-experiment-{MODE}-time-{width}")


@pytest.mark.parametrize("width", [390, 1440])
def test_experiment_requires_current_target_before_displaying_traffic(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        run = past_observations(app, c, source="generated")
    rid = run["id"]
    with app.state.connect(write=True) as db:
        original = db.execute(
            "SELECT operation_id FROM opt_targets WHERE tenant='jc'"
        ).fetchone()[0]
        assert (
            db.execute(
                "UPDATE opt_targets SET operation_id='unconfirmed' WHERE tenant='jc'"
            ).rowcount
            == 1
        )
    page = logged_page(width=width)
    writes = []
    page.on(
        "request", lambda req: writes.append(req.url) if req.method != "GET" else None
    )
    open_run(page, fdg_url, rid)
    root = page.locator(".opt-root")
    expect(root).not_to_contain_text("目标实际候选比例")
    expect(root.locator("[data-opt=finish],[data-feed]")).to_have_count(0)
    expect(root.locator("[data-open] option:checked")).to_contain_text("回执待核对")
    expect(root.locator("[data-opt=stop]")).to_be_visible()
    expect(root.locator("[data-traffic]")).to_contain_text("无法确认当前分流")
    fits(page)
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE opt_targets SET operation_id=? WHERE tenant='jc'", (original,)
            ).rowcount
            == 1
        )
    check = root.get_by_role("button", name="重新核对目标", exact=True)
    assert check.bounding_box()["height"] >= 44
    check.press("Enter")
    expect(root.locator("[data-traffic]")).to_contain_text("目标实际候选比例 50%")
    expect(root.locator("[data-feed]")).to_be_visible()
    expect(root.locator("[data-opt=finish]")).to_be_visible()
    expect(root.locator("[data-open] option:checked")).to_contain_text("分流中")
    assert request(page, fdg_url, "/" + rid).json()["version"] == run["version"]
    fits(page)
    assert writes == []
