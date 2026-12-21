"""Real Chromium sessions against a fresh, isolated FDG service per test."""

import json

import pytest
from playwright.sync_api import expect


@pytest.fixture
def operator(logged_page, fdg_url):
    """Isolate credentials per role. A renderer exception fails the test."""
    errors = []

    def login(name="fde", width=1440):
        page = logged_page(name, width=width, height=900)
        page.on("pageerror", lambda error: errors.append((name, str(error))))
        if name == "fde":
            page.goto(fdg_url + "/#optimization/new")
            expect(page.locator("[data-plan]")).to_be_visible()
        else:
            expect(page.locator(".opt-root")).to_be_visible()
        return page

    yield login
    assert not errors


def click(page, key):
    page.locator(f'[data-opt="{key}"]').click()


def fits(page):
    """The page fits the viewport. Wide tables may scroll inside their wrapper."""
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def submit(page, twice=False):
    button = page.locator("[data-plan] button[type=submit]")
    if twice:
        button.evaluate("(b) => {b.click(); b.click()}")
    else:
        button.click()
    expect(page.locator(".opt-kicker").first).to_contain_text("opt_")
    return page.url.rsplit("/", 1)[-1]


def open_run(page, url, run_id):
    page.goto(f"{url}/#experiments/{run_id}")
    expect(page.locator(".opt-kicker").first).to_contain_text(run_id)


def request(page, url, path, body=None):
    """Use the current browser context to check server enforcement behind UI controls."""
    session = page.request.get(url + "/api/session").json()
    headers = {"X-Tenant": session["user"]["tenant"], "X-CSRF-Token": session["csrf"]}
    endpoint = url + "/api/optimization" + path
    if body is not None:
        return page.request.post(endpoint, headers=headers, data=body)
    return page.request.get(endpoint, headers=headers)


def pending(fde, *, twice=False):
    run_id = submit(fde, twice=twice)
    click(fde, "search")
    click(fde, "gate")
    expect(fde.get_by_text("查看审批与实验", exact=True)).to_be_visible()
    return run_id


def approve_and_start(fde, approver, fdg_url, run_id):
    open_run(approver, fdg_url, run_id)
    expect(approver.locator("[data-opt=stage]")).to_have_count(0)
    approver.locator("[name=opt-note]").fill("已核对候选、流量与到期时间")
    click(approver, "approve")
    expect(approver.get_by_text("等待 FDE 暂存已批准的版本。")).to_be_visible()
    open_run(fde, fdg_url, run_id)
    click(fde, "stage")
    expect(fde.locator(".opt-root")).to_contain_text("目标实际候选比例 0%")
    click(fde, "verify")
    expect(fde.locator("[data-feed]")).to_be_visible()


def test_typed_plan_replay_and_local_experiment(operator, fdg_url):
    fde = operator()
    fits(fde)
    click(fde, "go:optimization/flows")
    fde.locator("[data-flow-name]").fill("证据优先 · 状态规则")
    fde.locator("[data-add]").select_option("evidence.coverage@1")
    click(fde, "add")
    fde.locator("[data-param=min_pct]").fill("70")
    click(fde, "up")
    with fde.expect_response("**/plans/validate") as invalid:
        click(fde, "validate")
    assert invalid.value.status == 422
    expect(fde.locator("[data-message]")).to_contain_text(
        "节点 1「要求证据覆盖率」需要"
    )
    click(fde, "down")
    click(fde, "validate")
    expect(fde.locator("[data-message]")).to_contain_text("校验通过")
    click(fde, "save")
    expect(fde.locator("[data-message]")).to_contain_text("已保存 v1")
    click(fde, "use")
    workflow = fde.locator("[data-workflow]").input_value()
    assert workflow.startswith("recipe_")
    run_id = submit(fde)
    click(fde, "replay")
    output = fde.locator("[data-results]")
    expect(output).to_contain_text("满足开发条件")
    expect(output.locator("tbody tr")).to_have_count(4)
    expect(output).to_contain_text("不能回放")
    fde.locator('[name=opt-allow][value="CONFIRMED"]').uncheck()
    click(fde, "replay")
    expect(output).to_contain_text("未达到开发条件")
    expect(output).to_contain_text("漏报")
    click(fde, "step")
    expect(fde.get_by_text("R1 · 1", exact=True)).to_be_visible()
    click(fde, "search")
    click(fde, "gate")
    expect(fde.get_by_text("查看审批与实验", exact=True)).to_be_visible()
    run = request(fde, fdg_url, "/" + run_id).json()
    assert len(run["rounds"]) == 2 and run["workflow"]["id"] == workflow
    assert run["gate"]["total"] == 200 and run["gate"]["passed"]
    assert run["state"] == "approval"
    approver = operator("approver")
    approve_and_start(fde, approver, fdg_url, run_id)
    fde.locator("[data-feed] button").click()
    click(fde, "obs:treatment:0")
    expect(fde.locator("[data-observations] tbody tr")).to_have_count(30)
    click(fde, "obs:treatment:30")
    expect(fde.locator("[data-observations]")).to_contain_text("第 2 页")
    click(fde, "finish")
    expect(fde.locator(".opt-root")).to_contain_text("已核实基线")
    run = request(fde, fdg_url, "/" + run_id).json()
    assert sum(m["total"] for m in run["metrics"].values()) == 2000
    assert run["state"] == "pending_promotion" and not run["proposal"]["published"]
    assert run["approved_by"] != run["created_by"]
    assert run["restore"]["verified"] and run["target"]["pct"] == 0
    fits(fde)
    fde.set_viewport_size({"width": 390, "height": 844})
    fits(fde)


def test_mobile_manual_rule_obeys_minimum_gain(operator):
    fde = operator(width=390)
    fits(fde)
    click(fde, "go:optimization/flows")
    fde.locator(".opt-node").filter(has_text="按反馈生成候选").click()
    fde.locator("[data-source-mode]").select_option("manual")
    expect(fde.locator("[data-rule=CONFIRMED]")).to_have_value("success")
    expect(fde.locator("[data-rule=REJECTED]")).to_have_value("withhold")
    fde.locator("[data-add]").select_option("replay.require_gain@1")
    click(fde, "add")
    fde.locator("[data-param=min_count]").fill("3")
    fits(fde)
    click(fde, "save")
    expect(fde.locator("[data-message]")).to_contain_text("已保存 v1")
    click(fde, "use")
    expect(fde.locator("[name=strategy]")).to_be_disabled()
    submit(fde)
    click(fde, "replay")
    expect(fde.locator("[data-results]")).to_contain_text("未达到开发条件")
    click(fde, "search")
    expect(fde.locator(".opt-root")).to_contain_text("需人工复查")
    expect(fde.locator("[data-opt=gate]")).to_have_count(0)
    fits(fde)


def test_handoff_only_tenant_download_and_no_editor(operator, fdg_url):
    fde = operator()
    with fde.expect_response("**/api/switch"):
        fde.locator("#tenant").select_option("hl")
    fde.wait_for_url("**/#dashboard")
    fde.goto(fdg_url + "/#optimization/new")
    expect(fde.get_by_text("只读核验", exact=True)).to_be_visible()
    run_id = submit(fde)
    expect(fde.locator("[data-opt=replay]")).to_have_count(0)
    with fde.expect_download() as result:
        click(fde, "export")
    bundle = json.loads(result.value.path().read_text())
    assert bundle["task"] == run_id
    assert bundle["requests"][0]["sample_id"] == "MC-01"
    assert set(bundle["requests"][0]) == {"sample_id", "request_id", "need"}
    expect(fde.locator('[data-opt^="go:optimization/flows"]')).to_have_count(0)


def test_approval_separation_stale_tab_and_double_submit(operator, fdg_url):
    fde = operator()
    run_id = pending(fde, twice=True)
    assert request(fde, fdg_url, "").json()["summary"]["runs"] == 1
    open_run(fde, fdg_url, run_id)
    expect(fde.locator("[data-opt=approve]")).to_have_count(0)
    path = "/" + run_id
    run = request(fde, fdg_url, path).json()
    body = {"version": run["version"]}
    assert request(fde, fdg_url, path + "/approve", body).status == 403
    assert request(fde, fdg_url, path + "/stage", body).status == 409
    first = operator("approver")
    stale = operator("approver")
    for page in (first, stale):
        expect(page.locator("[data-opt=approve]")).to_be_visible()
    assert "snapshot" not in request(first, fdg_url, path).json()
    assert request(first, fdg_url, path + "/stage", body).status == 403
    first.locator("[name=opt-note]").fill("请先补齐业务回执")
    click(first, "reject")
    expect(first.locator(".opt-root")).to_contain_text("申请已被驳回")
    with stale.expect_response("**/approve") as conflict:
        click(stale, "approve")
    assert conflict.value.status == 409
    expect(stale.locator("[data-opt-error]")).to_contain_text("请刷新核对")
    fde.reload()
    expect(fde.locator(".opt-root")).to_contain_text("请先补齐业务回执")
    expect(fde.locator("[data-opt=stage]")).to_have_count(0)
    run = request(fde, fdg_url, path).json()
    assert run["state"] == "rejected" and run["target"]["owner_run"] is None
    assert run["version"] == body["version"] + 1


@pytest.mark.parametrize("automatic", [True, False], ids=["guardrail", "approver-stop"])
def test_protect_and_restore(operator, fdg_url, automatic):
    fde = operator()
    run_id = pending(fde)
    approver = operator("approver", width=390)
    approve_and_start(fde, approver, fdg_url, run_id)
    if automatic:
        fde.locator("[name=missing_pct]").fill("100")
        fde.locator("[data-feed] button").click()
        expect(fde.locator(".opt-root")).to_contain_text("触发保护")
        outcome = "guardrail_breached"
    else:
        approver.reload()
        expect(approver.get_by_text("立即止流并恢复", exact=True)).to_be_visible()
        fits(approver)
        click(approver, "stop")
        expect(approver.locator(".opt-root")).to_contain_text("已核实基线")
        with fde.expect_response("**/feed") as stale:
            fde.locator("[data-feed] button").click()
        assert stale.value.status == 409
        fde.reload()
        outcome = "interrupted"
    expect(fde.locator(".opt-root")).to_contain_text("已核实基线")
    expect(fde.locator("[data-feed]")).to_have_count(0)
    run = request(fde, fdg_url, "/" + run_id).json()
    assert run["state"] == "restored" and run["restore"]["verified"]
    assert run["outcome"] == outcome and "proposal" not in run
    assert run["target"]["pct"] == 0 and run["target"]["owner_run"] is None


def test_imported_pause_branch_blocks_partial_replay(operator, fdg_url):
    fde = operator()
    click(fde, "go:optimization/flows")
    fde.get_by_text("协议 JSON", exact=False).click()
    field = fde.locator("[data-json]")
    flow = json.loads(field.input_value())
    flow["name"] = "每条记录都必须可判"
    flow["nodes"][1]["params"]["missing"] = "pause"
    field.fill(json.dumps({**flow, "nodes": flow["nodes"][:-1]}, ensure_ascii=False))
    with fde.expect_response("**/plans/validate") as invalid:
        click(fde, "import")
    assert invalid.value.status == 422
    expect(fde.locator("[data-message]")).to_contain_text("不能跳过保护节点")
    field.fill(json.dumps(flow, ensure_ascii=False))
    click(fde, "import")
    expect(fde.locator("[data-flow-name]")).to_have_value(flow["name"])
    click(fde, "use")
    expect(fde.locator("[data-message]")).to_contain_text("请先保存草稿")
    click(fde, "save")
    expect(fde.locator("[data-message]")).to_contain_text("已保存 v1")
    click(fde, "use")
    run_id = submit(fde)
    expect(fde.get_by_text("补证清单", exact=True)).to_be_visible()
    expect(fde.locator("[data-opt=search], [data-opt=replay]")).to_have_count(0)
    run = request(fde, fdg_url, "/" + run_id).json()
    assert run["state"] == "handoff" and not run["used"]
    assert [r["sample_id"] for r in run["evidence_requests"]] == ["LC-07"]
    assert (
        request(fde, fdg_url, f"/{run_id}/replay", {"allow": ["CONFIRMED"]}).status
        == 409
    )


def test_expiry_before_browser_feed_stops_immediately(operator, fdg_url, monkeypatch):
    """Advance only the local adapter's clock. The API, page and SQLite remain real."""
    from fdg import opt_target

    fde = operator()
    run_id = pending(fde)
    approve_and_start(fde, operator("approver"), fdg_url, run_id)
    monkeypatch.setattr(opt_target, "now", lambda: "2100-01-01T00:00:00+00:00")
    fde.locator("[data-feed] button").click()
    expect(fde.locator(".opt-root")).to_contain_text("已核实基线")
    expect(fde.locator("[data-feed]")).to_have_count(0)
    run = request(fde, fdg_url, "/" + run_id).json()
    assert run["state"] == "restored" and run["outcome"] == "interrupted"
    assert run["target"]["pct"] == 0 and not run["metrics"]
