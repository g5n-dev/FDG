"""Exercise the real flow editor on an isolated, loopback-only service."""

import json
from pathlib import Path

import pytest
import yaml
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_opt_browser import click, fits, request, submit
from tests.next.test_optimization_evidence import screenshot
from tests.test_capabilities import request_body, sample

CAP = "/api/capabilities"
TOOL = "booking.evidence_at_reply@1"


def _post(page, url, path, data):
    token = page.request.get(url + "/api/session").json()["csrf"]
    resp = page.request.post(
        url + CAP + path, data=data, headers={"X-Tenant": "jc", "X-CSRF-Token": token}
    )
    assert resp.ok, resp.text()
    return resp.json()


def test_composite_binding_is_visible_frozen_and_revocable(logged_page, fdg_url):
    page = logged_page(width=1440)
    errors = []
    page.on("pageerror", lambda error: errors.append(str(error)))

    def tool(name):
        return _post(
            page,
            fdg_url,
            "/tools",
            {"name": name, "dependencies": ["turns", "receipts", "alignment"]},
        )["id"]

    tool("备用对照")
    selected = tool("答复时点核验")
    source = request_body(sample("CASE-FLOW", user="核验预约"))
    receipt = _post(page, fdg_url, "/imports/preview", source)
    batch = _post(
        page,
        fdg_url,
        "/imports/commit",
        dict(source, preview_digest=receipt["preview_digest"], confirmed_mapping=True),
    )
    page.goto(fdg_url + "/#optimization/flows")
    page.locator("[data-flow-name]").fill("回执复核与调优")
    choices = page.locator("[data-add]")
    assert TOOL in choices.locator("option").evaluate_all(
        "(options)=>options.map(o=>o.value)"
    )
    choices.select_option(TOOL)
    click(page, "add")
    picker = page.get_by_label("组合工具版本", exact=True)
    expect(picker).to_have_value("")
    expect(page.locator("[data-message]")).to_contain_text("选择组合工具")
    picker.select_option(selected)
    expect(page.locator(".opt-config")).to_contain_text("仅回放本地快照")
    expect(page.locator(".opt-config")).to_contain_text("booking")
    click(page, "validate")
    expect(page.locator("[data-message]")).to_contain_text("校验通过")
    with page.expect_response("**/plans/save") as saved:
        click(page, "save")
    flow = saved.value.json()
    assert saved.value.ok and flow["protocol"] == "fdg/optimization@1"
    picked = next(n for n in flow["nodes"] if n["use"] == TOOL)
    assert (
        picked["params"]["tool_id"] == selected and picked["params"]["binding_digest"]
    )
    expect(page.locator("[data-message]")).to_contain_text("已保存 v1")
    expect(picker).to_have_value(selected)
    fits(page)
    expect(page.get_by_text("已锁定流程版本 v1", exact=True)).to_have_count(
        0, timeout=8000
    )
    screenshot(page, "round5-flow-editor")
    page.set_viewport_size({"width": 390, "height": 844})
    fits(page)
    screenshot(page, "round5-flow-mobile")
    click(page, "use")
    expect(page.locator("[data-workflow]")).to_have_value(flow["id"])
    page.locator("[data-filter]").select_option(batch["id"])
    rid = submit(page)
    run = request(page, fdg_url, "/" + rid).json()
    assert run["state"] == "ready" and run["workflow"]["digest"] == flow["digest"]
    assert any(n["use"] == TOOL and n["result"] == "ok" for n in run["node_log"])
    click(page, "replay")
    expect(page.locator("[data-results] tbody tr")).to_have_count(1)
    _post(page, fdg_url, "/plugins/receipts/status", {"active": False})
    page.reload()
    page.get_by_text("节点执行记录", exact=False).click()
    expect(page.locator(".opt-log").filter(has_text="节点执行记录")).to_contain_text(
        "答复时点核验"
    )
    expect(page.locator(".opt-log").filter(has_text="节点执行记录")).to_contain_text(
        "外部调用 0 次"
    )
    click(page, "go:optimization/flows/" + flow["id"])
    expect(page.locator("[data-message]")).to_contain_text("不可用")
    expect(page.locator("[data-opt=use]")).to_be_disabled()
    expect(page.locator(".opt-config")).to_contain_text(selected)
    fits(page)
    screenshot(page, "round5-flow-unavailable")
    blocked = request(
        page,
        fdg_url,
        "",
        {"workflow_id": flow["id"], "sample_ids": [batch["first_sample"]]},
    )
    assert (
        blocked.status in (403, 409, 422)
        and len(request(page, fdg_url, "").json()["runs"]) == 1
    )
    page.goto(fdg_url + "/#optimization/new")
    option = page.locator(f'[data-workflow] option[value="{flow["id"]}"]')
    expect(option).to_be_attached()
    # Playwright's is_disabled() reports the select's state for an option.
    # Check the individual option's native state and CSS match instead.
    assert option.evaluate("(o) => o.disabled && o.matches(':disabled')")
    assert "不可用" in option.inner_text()
    _post(page, fdg_url, "/plugins/receipts/status", {"active": True})
    page.reload()
    expect(option).to_be_attached()
    assert option.evaluate("(o) => !o.disabled && o.matches(':enabled')")
    assert not errors


def test_editor_explains_unsupported_design_fields_and_retains_draft(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    page.locator("[data-flow-name]").fill("保留本地草案")
    page.get_by_text("协议 JSON", exact=False).click()
    field = page.locator("[data-json]")
    original = json.loads(field.input_value())
    design = yaml.safe_load(
        (
            Path(__file__).resolve().parents[2]
            / "examples/booking-optimization.flow.yaml"
        ).read_text()
    )
    field.fill(json.dumps(design, ensure_ascii=False))
    with page.expect_response("**/plans/validate") as result:
        click(page, "import")
    assert result.value.status == 422
    notice = page.locator("[data-message]")
    for word in ("WorkflowTemplate", "trigger", "pins", "steps", "limits"):
        expect(notice).to_contain_text(word)
    expect(page.locator("[data-flow-name]")).to_have_value("保留本地草案")
    assert original["protocol"] == "fdg/optimization@1"
    fits(page)
    expect(page.locator("#notice .toast")).to_have_count(0, timeout=8000)
    screenshot(page, "round5-flow-protocol")
    field.fill(json.dumps(original, ensure_ascii=False))
    click(page, "import")
    expect(notice).to_contain_text("草稿尚未保存")
    click(page, "validate")
    expect(notice).to_contain_text("校验通过")


@pytest.mark.parametrize("operation", ["validate", "import", "save"])
def test_workflow_delayed_response_preserves_newer_editor_input(
    logged_page, fdg_url, tmp_path, operation
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("回执复核初稿")
    field = page.locator("[data-json]")
    endpoint = "**/plans/" + ("save" if operation == "save" else "validate")
    if operation == "import":
        page.get_by_text("协议 JSON", exact=False).click()
        flow = json.loads(field.input_value())
        field.fill(json.dumps(dict(flow, name="旧版导入"), ensure_ascii=False))
        newer = json.dumps(dict(flow, name="待核实新版"), ensure_ascii=False)

    held = []
    page.route(endpoint, lambda route: held.append(route), times=1)
    with page.expect_request(endpoint):
        click(page, operation)
    assert len(held) == 1
    result = held[0].fetch()
    assert result.ok
    if operation == "import":
        field.fill(newer)
    else:
        name.fill("回执复核二稿" if operation == "save" else "")
    with page.expect_response(endpoint):
        held[0].fulfill(response=result)
    msg = page.locator("[data-message]")
    expect(msg).to_contain_text("已修改", timeout=2000)
    expect(msg).not_to_contain_text("校验通过")
    if operation == "import":
        expect(name).to_have_value("回执复核初稿")
        expect(field).to_have_value(newer)
        click(page, "import")
        expect(name).to_have_value("待核实新版")
    elif operation == "validate":
        expect(name).to_have_value("")
        with page.expect_response(endpoint) as invalid:
            click(page, "validate")
        assert invalid.value.status == 422
        expect(msg).not_to_contain_text("校验通过")
    else:
        expect(name).to_have_value("回执复核二稿")
        expect(msg).to_contain_text("已保存 v1")
        saved = result.json()
        expect(msg.get_by_role("link")).to_have_attribute(
            "href", "#optimization/flows/" + saved["id"]
        )
        with connect(tmp_path / "browser.sqlite3") as db:
            (row,) = db.execute("SELECT data FROM opt_workflows WHERE tenant='jc'")
            assert json.loads(row[0]) == saved and saved["name"] == "回执复核初稿"
            assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 0
        with page.expect_response(endpoint) as saved_again:
            click(page, "save")
        second = saved_again.value.json()
        assert saved_again.value.ok and second["name"] == "回执复核二稿"
        assert second["family"] == saved["family"] and second["revision"] == 2
        expect(msg).to_contain_text("已保存 v2")
        page.reload()
        expect(name).to_have_value("回执复核二稿")
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_workflow_validation_deadline_keeps_draft_and_keyboard_retry(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("回执时点复核")
    page.clock.install()
    endpoint = "**/plans/validate"
    held = []
    page.route(endpoint, lambda route: held.append(route), times=1)
    with page.expect_request(endpoint):
        click(page, "validate")
    assert len(held) == 1 and held[0].fetch().ok
    try:
        with page.expect_event(
            "requestfailed", predicate=lambda req: req.url == held[0].request.url
        ):
            page.clock.fast_forward(16_000)
    finally:
        held[0].abort()
    msg = page.locator("[data-message]")
    expect(msg).to_contain_text("超时", timeout=1800)
    expect(name).to_have_value("回执时点复核")
    check = page.locator("[data-opt=validate]")
    check.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(check).to_be_focused()
    assert check.evaluate(
        "e=>e.getBoundingClientRect().height>=44 && getComputedStyle(e).outlineStyle!=='none'"
    )
    with page.expect_response(endpoint) as validated:
        page.keyboard.press("Enter")
    assert validated.value.ok
    expect(msg).to_contain_text("校验通过")
    with page.expect_response("**/plans/save") as result:
        click(page, "save")
    assert result.value.ok
    saved = result.value.json()
    expect(msg).to_contain_text("已保存 v1")
    page.reload()
    expect(name).to_have_value("回执时点复核")
    expect(page.locator("[data-open-flow]")).to_have_value(saved["id"])
    with connect(tmp_path / "browser.sqlite3") as db:
        (row,) = db.execute("SELECT data FROM opt_workflows WHERE tenant='jc'")
        assert json.loads(row[0]) == saved and saved["revision"] == 1
        assert db.execute(
            "SELECT count(*) FROM events WHERE action='optimization.workflow.save'"
        ).fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 0
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_workflow_save_receipt_preserves_new_draft_on_lost_reply(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("预约回执复核")
    endpoint = "**/plans/save"
    held = []
    page.route(endpoint, lambda route: held.append(route), times=1)
    with page.expect_request(endpoint):
        click(page, "save")
    assert len(held) == 1
    saved = held[0].fetch()
    assert saved.ok and saved.json()["name"] == "预约回执复核"
    name.fill("预约回执复核二稿")
    held[0].abort()
    check = page.get_by_role("button", name="核对保存结果")
    expect(check).to_be_visible(timeout=1800)
    expect(page.locator("[data-opt=save]")).to_be_disabled()
    expect(page.locator("[data-opt=use]")).to_be_disabled()
    expect(name).to_have_value("预约回执复核二稿")
    check.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(check).to_be_focused()
    assert check.evaluate(
        "e=>e.getBoundingClientRect().height>=44 && getComputedStyle(e).outlineStyle!=='none'"
    )
    with page.expect_response("**/plans/receipt/*") as result:
        page.keyboard.press("Enter")
    assert result.value.request.method == "GET"
    assert result.value.json()["workflow"] == saved.json()
    expect(page.locator("[data-message]")).to_contain_text("已保存 v1。草稿已修改")
    expect(name).to_have_value("预约回执复核二稿")
    with page.expect_response(endpoint) as second:
        click(page, "save")
    version = second.value.json()
    assert version["revision"] == 2 and version["family"] == saved.json()["family"]
    expect(page.locator("[data-message]")).to_contain_text("已保存 v2")
    page.reload()
    expect(name).to_have_value("预约回执复核二稿")
    expect(page.locator("[data-open-flow]")).to_have_value(version["id"])
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT data FROM opt_workflows WHERE tenant='jc' ORDER BY revision"
        )
        assert [json.loads(row[0]) for row in rows] == [saved.json(), version]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='optimization.workflow.save'"
            ).fetchone()[0]
            == 2
        )
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 0
    fits(page)


def test_workflow_save_receipt_ignores_same_name_and_reuses_key_after_timeout(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("同名流程")
    page.clock.install()
    held = []
    endpoint = "**/plans/save"
    failed_checks = []

    def interrupt(route):
        if route.request.url.endswith("/plans/save") and not held:
            held.append(route)
        elif "/plans/receipt/" in route.request.url and not failed_checks:
            failed_checks.append(route.request.url)
            route.abort("failed")
        else:
            route.continue_()

    page.route("**/plans/**", interrupt)
    with page.expect_request(endpoint):
        click(page, "save")
    assert len(held) == 1
    first = held[0].request
    # Simultaneous save with identical content but no shared operation key.
    other = page.request.post(
        first.url,
        data=first.post_data_json,
        headers={k: first.headers[k] for k in ["x-tenant", "x-csrf-token"]},
    )
    assert other.ok
    try:
        page.clock.fast_forward(16_000)
        check = page.get_by_role("button", name="核对保存结果")
        expect(check).to_be_visible(timeout=1800)
    finally:
        held[0].abort()
    assert first.headers["idempotency-key"]
    path = "**/plans/receipt/*"
    with page.expect_event(
        "requestfailed", predicate=lambda req: "/plans/receipt/" in req.url
    ):
        check.click()
    expect(page.locator("[data-save-status]")).to_contain_text("核对失败")
    assert len(failed_checks) == 1
    expect(page.locator("[data-opt=save]")).to_be_disabled()
    with page.expect_response(path) as checked:
        check.click()
    assert checked.value.json()["status"] == "missing"
    expect(page.locator("[data-save-status]")).to_contain_text("未查到")
    expect(name).to_have_value("同名流程")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_workflows").fetchone()[0] == 1
    with page.expect_response(endpoint) as retried:
        page.get_by_role("button", name="重新提交当前草稿").click()
    assert (
        retried.value.request.headers["idempotency-key"]
        == first.headers["idempotency-key"]
    )
    assert retried.value.json()["family"] != other.json()["family"]
    expect(page.locator("[data-message]")).to_contain_text("已保存 v1")
    page.reload()
    expect(page.locator("[data-open-flow]")).to_have_value(retried.value.json()["id"])
    assert check.count() == 0
    fits(page)


def test_workflow_save_receipt_recovers_duplicate_after_reload_and_rejects_wrong_scope(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("核对复制版本")
    save = "**/plans/save"
    with page.expect_response(save) as created:
        click(page, "save")
    source = created.value.json()
    expect(page.locator("[data-open-flow]")).to_have_value(source["id"])
    held = []
    page.route(save, lambda route: held.append(route), times=1)
    with page.expect_request(save):
        click(page, "duplicate")
    assert len(held) == 1
    duplicate = held[0].fetch()
    assert duplicate.ok and duplicate.json()["family"] != source["family"]
    held[0].abort()
    check = page.get_by_role("button", name="核对保存结果")
    expect(check).to_be_visible()
    assert "核对复制版本" not in page.evaluate("JSON.stringify(sessionStorage)")
    page.reload()
    expect(page.locator("[data-opt=duplicate]")).to_be_disabled()
    expect(page.locator("[data-opt=save]")).to_be_disabled()
    expect(check).to_be_visible()
    path = "**/plans/receipt/*"
    intercepted = []

    def wrong_actor(route):
        actual = route.fetch()
        intercepted.append(actual.json())
        route.fulfill(response=actual, json=dict(actual.json(), actor="other"))

    page.route(path, wrong_actor, times=1)
    check.click()
    expect(page.locator("[data-save-status]")).to_contain_text("核对失败")
    assert len(intercepted) == 1 and intercepted[0]["workflow"] == duplicate.json()
    expect(page.locator("[data-open-flow]")).to_have_value(source["id"])
    with page.expect_response(path) as confirmed:
        check.click()
    assert confirmed.value.json() == intercepted[0]
    expect(page.locator("[data-open-flow]")).to_have_value(duplicate.json()["id"])
    page.reload()
    expect(page.locator("[data-open-flow]")).to_have_value(duplicate.json()["id"])
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_workflows").fetchone()[0] == 2
        assert db.execute("SELECT count(*) FROM opt_workflow_saves").fetchone()[0] == 2
    fits(page)


def test_workflow_save_receipt_does_not_mask_validation_or_overwrite_a_late_draft(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("预约核验初稿")
    save = "**/plans/save"
    held = []
    page.route(save, lambda route: held.append(route), times=1)
    with page.expect_request(save):
        click(page, "save")
    assert len(held) == 1
    first = held[0].request
    held[0].abort()
    check = page.get_by_role("button", name="核对保存结果")
    expect(check).to_be_visible()
    name.fill("预约核验修订稿")
    with page.expect_response("**/plans/validate") as validated:
        click(page, "validate")
    assert validated.value.ok and validated.value.json()["name"] == "预约核验修订稿"
    expect(page.locator("[data-message]")).to_be_visible(timeout=1000)
    expect(page.locator("[data-message]")).to_contain_text("校验通过")
    expect(check).to_be_visible()
    receipt = "**/plans/receipt/*"
    with page.expect_response(receipt) as missing:
        check.click()
    assert missing.value.json()["status"] == "missing"
    # The first request reaches the server only after the negative lookup.
    late = page.request.post(
        first.url,
        data=first.post_data_json,
        headers={
            k: first.headers[k] for k in ["x-tenant", "x-csrf-token", "idempotency-key"]
        },
    )
    assert late.ok and late.json()["name"] == "预约核验初稿"
    with page.expect_response(save) as retry:
        page.get_by_role("button", name="重新提交当前草稿").click()
    assert retry.value.status == 409
    expect(page.locator("[data-opt=save]")).to_be_disabled()
    with page.expect_response(receipt) as read:
        check.click()
    assert read.value.json()["workflow"] == late.json()
    expect(page.locator("[data-message]")).to_contain_text("已保存 v1。草稿已修改")
    expect(name).to_have_value("预约核验修订稿")
    with connect(tmp_path / "browser.sqlite3") as db:
        (row,) = db.execute("SELECT data FROM opt_workflows WHERE tenant='jc'")
        assert json.loads(row[0]) == late.json()
    fits(page)


def test_workflow_save_receipt_releases_superseded_parent_for_explicit_copy(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#optimization/flows")
    name = page.locator("[data-flow-name]")
    name.fill("待核验版本")
    save = "**/plans/save"
    with page.expect_response(save) as created:
        click(page, "save")
    source = created.value.json()
    expect(page.locator("[data-open-flow]")).to_have_value(source["id"])
    name.fill("候选版本")
    held = []
    page.route(save, lambda route: held.append(route), times=1)
    with page.expect_request(save):
        click(page, "save")
    assert len(held) == 1
    first = held[0].request
    held[0].abort()
    other = page.request.post(
        first.url,
        data=first.post_data_json,
        headers={k: first.headers[k] for k in ["x-tenant", "x-csrf-token"]},
    )
    assert other.ok and other.json()["revision"] == 2
    with page.expect_response("**/plans/receipt/*") as checked:
        click(page, "check-save")
    assert checked.value.json()["status"] == "missing"
    with page.expect_response(save) as rejected:
        click(page, "retry-save")
    assert rejected.value.status == 409
    expect(page.locator("[data-opt=duplicate]")).to_be_enabled(timeout=1000)
    expect(page.locator("[data-message]")).to_contain_text("已有新版本")
    expect(name).to_have_value("候选版本")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_workflows").fetchone()[0] == 2
    with page.expect_response(save) as copied:
        click(page, "duplicate")
    assert copied.value.ok and copied.value.json()["family"] != source["family"]
    assert copied.value.json()["revision"] == 1
    fits(page)
