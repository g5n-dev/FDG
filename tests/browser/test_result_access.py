"""A15. Only scoped, independently authorized results may reach the graph."""

import json
import re
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save
from tests.next.test_optimization_evidence import screenshot


def tenant(page, url):
    session = page.request.get(url + "/api/session").json()
    res = page.request.post(
        url + "/api/switch",
        headers={
            "X-CSRF-Token": session["csrf"],
            "X-Tenant": session["user"]["tenant"],
        },
        data={"tenant": "hl"},
    )
    assert res.ok and res.json()["user"]["tenant"] == "hl"
    page.reload()


def grant(tmp_path):
    from fdg.result_access import set_access

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        set_access(db, "hl", True)


def setup(admin, url):
    go(admin, url, "connections/tools", "目标实例")
    admin.get_by_label("新实例名称").fill("合成结果来源")
    admin.get_by_label("接入类型").select_option("result")
    with admin.expect_response("**/api/capabilities/targets") as result:
        button(admin, "绑定本地文件来源").click()
    assert result.value.ok, result.value.text()
    expect(button(admin, "停用结果读取")).to_be_visible()
    fits(admin)
    return result.value.json()["id"]


def test_result_access_requires_independent_grant(logged_page, fdg_url, tmp_path):
    admin = logged_page("admin", width=390)
    tenant(admin, fdg_url)
    go(admin, fdg_url, "connections/tools", "目标实例")
    expect(admin.locator("select[name=kind] option[value=result]")).to_have_count(0)
    expect(admin.locator("#cap-main")).to_contain_text(
        "未获独立结果读取授权", timeout=1000
    )
    expect(button(admin, "恢复结果读取")).to_have_count(0)
    fits(admin)


@pytest.mark.parametrize("width", [390, 1440])
def test_read_only_result_graph_and_revocation_handoff(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    screenshot(admin, "round6-result-admin-" + str(width))
    fde = logged_page(width=width)
    tenant(fde, fdg_url)
    go(fde, fdg_url, "connections", "数据接入与工具")
    fde.locator("#cap-source select[name=target]").select_option(ident)
    expect(button(fde, "多轮示例")).to_be_disabled()
    expect(fde.locator("#cap-source")).to_contain_text("独立结果")
    button(fde, "填入示例").click()
    rows = json.loads(fde.locator("[name=content]").input_value())
    assert len(rows) == 3 and all(
        "events" in row and "rule_id" not in row for row in rows
    )
    with fde.expect_response("**/imports/preview") as check:
        button(fde, "探测字段").click()
    assert check.value.ok, check.value.text()
    assert check.value.json()["mode"] == "result"
    expect(fde.locator("#cap-mapping [name=rule_id]")).to_have_count(0)
    expect(fde.locator("#cap-preview")).to_contain_text("1 条误报")
    fits(fde)
    save(fde)
    result = fde.locator("[data-result-check]")
    select = fde.locator("[name=selected]")
    for rid, state in (("A-1003", "未知"), ("A-1002", "已确认"), ("A-1001", "待确认")):
        select.select_option(label="预约 · " + rid)
        expect(result).to_contain_text(state)
        expect(fde.locator("#cap-result")).not_to_contain_text("事件明细")
        expect(fde.locator("#cap-result")).not_to_contain_text("内部检查点")
        expect(fde.locator("[data-node=rule]")).to_have_count(0)
        fits(fde)
    expect(result).to_contain_text("误报")
    selected_before_revocation = select.input_value()
    screenshot(fde, "round6-result-graph-" + str(width))
    button(admin, "停用结果读取").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    fde.reload()
    expect(result).to_have_count(0)
    expect(fde.locator("#cap-result")).not_to_contain_text("待确认")
    handoff = fde.get_by_role("button", name="下载补证清单", exact=True)
    expect(handoff).to_be_visible()
    expect(select).to_have_value(selected_before_revocation, timeout=1000)
    with fde.expect_download() as dl:
        handoff.click()
    content = json.loads(dl.value.path().read_text())
    assert (
        len(content) == 1
        and content[0]["request_id"] == "A-1001"
        and content[0]["sample_id"] == selected_before_revocation
    )
    assert (
        content[0]["sample_revision"]
        and content[0]["replied_at"]
        and content[0]["events"] == []
    )
    assert all(
        x not in str(content)
        for x in ["PENDING", "A-1001-REPLY", "trace", "false_claim"]
    )
    screenshot(fde, "round6-result-revoked-" + str(width))
    go(fde, fdg_url, "connections", "数据接入与工具")
    expect(
        fde.locator("#cap-source select[name=target] option[value='" + ident + "']")
    ).to_have_count(0)
    button(admin, "恢复结果读取").click()
    expect(button(admin, "停用结果读取")).to_be_visible()
    fde.reload()
    expect(
        fde.locator("#cap-source select[name=target] option[value='" + ident + "']")
    ).to_have_count(1)


@pytest.mark.parametrize("example", ["page", "manual"])
def test_downloaded_result_template_updates_original_sample(
    logged_page, fdg_url, tmp_path, example
):
    admin = logged_page("admin")
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    fde = logged_page(width=390)
    tenant(fde, fdg_url)
    go(fde, fdg_url, "connections", "数据接入与工具")
    fde.locator("#cap-source select[name=target]").select_option(ident)
    if example == "manual":
        manual = Path(__file__).resolve().parents[2] / "manual/result-access.md"
        inputs = re.findall(r"```json(.*?)```", manual.read_text(), re.DOTALL)
        original, supplemental = (json.loads(text)[0] for text in inputs)
        record = original
        pending = supplemental["events"][0]
    else:
        button(fde, "填入示例").click()
        record = json.loads(fde.locator("[name=content]").input_value())[0]
        pending = record.pop("events")[0]
        record["events"] = []
    fde.locator("[name=content]").fill(json.dumps([record], ensure_ascii=False))
    button(fde, "探测字段").click()
    expect(fde.locator("#cap-preview")).to_contain_text("待核验")
    save(fde)
    expect(fde.locator("[data-result-check]")).to_contain_text("未知")
    with fde.expect_download() as dl:
        button(fde, "下载补证清单").click()
    rows = json.loads(dl.value.path().read_text())
    assert (
        len(rows) == 1
        and rows[0]["events"] == []
        and rows[0]["request_id"] == record["request_id"]
    )
    assert rows[0]["environment"] == record.get("environment", "")
    rows[0]["events"] = [pending]
    if example == "manual":
        assert rows[0] == dict(supplemental, sample_id=rows[0]["sample_id"])
    go(fde, fdg_url, "connections", "数据接入与工具")
    fde.locator("#cap-source select[name=target]").select_option(ident)
    expect(fde.locator("#cap-source")).to_contain_text("原样本号不变")
    file = tmp_path / "补交结果.json"
    payload = json.dumps(rows, ensure_ascii=False)
    file.write_text(payload)
    fde.locator("[name=upload]").set_input_files(file)
    expect(fde.locator("[name=content]")).to_have_value(payload)
    with fde.expect_response("**/imports/preview") as preview:
        button(fde, "探测字段").click()
    assert preview.value.ok, preview.value.text()
    expect(fde.locator("#cap-mapping")).to_contain_text("核对补交结果")
    expect(fde.locator("#cap-preview")).to_contain_text("1 条误报")
    with fde.expect_response("**/imports/commit") as commit:
        save(fde)
    saved = commit.value.json()
    assert saved["supplement"] and saved["first_sample"] == rows[0]["sample_id"]
    expect(fde.locator("[data-result-check]")).to_contain_text("待确认")
    expect(fde.locator("[name=selected]")).to_have_value(rows[0]["sample_id"])
    fits(fde)
    screenshot(fde, "round6-result-supplement-" + example + "-390")


def test_result_preview_recheck_clears_stale_decision(logged_page, fdg_url, tmp_path):
    admin = logged_page("admin")
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    fde = logged_page(width=390)
    tenant(fde, fdg_url)
    go(fde, fdg_url, "connections", "数据接入与工具")
    fde.locator("#cap-source select[name=target]").select_option(ident)
    button(fde, "填入示例").click()
    button(fde, "探测字段").click()
    expect(fde.locator("#cap-preview")).to_contain_text("1 条误报")
    fde.locator("#cap-confirm").check()
    button(admin, "停用结果读取").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    with fde.expect_response("**/imports/preview") as response:
        button(fde, "探测字段").click()
    assert response.value.status == 403
    expect(fde.locator("[data-cap-errors]")).not_to_be_empty()
    expect(fde.locator("#cap-preview")).to_be_empty()
    expect(button(fde, "保存到样本库")).to_have_count(0)


def test_failed_recheck_never_keeps_an_earlier_preview(logged_page, fdg_url):
    page = logged_page()
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    page.locator("#cap-confirm").check()
    page.route(
        "**/imports/preview",
        lambda route: route.fulfill(status=503, json={"detail": "合成中断"}),
    )
    with page.expect_response("**/imports/preview") as response:
        button(page, "探测字段").click()
    assert response.value.status == 503
    expect(page.locator("[data-cap-errors]")).not_to_be_empty()
    expect(page.locator("#cap-preview")).to_be_empty(timeout=1000)
    expect(button(page, "保存到样本库")).to_have_count(0)


def test_result_selection_rejects_io_preview_from_an_older_service(
    logged_page, fdg_url, tmp_path
):
    admin = logged_page("admin")
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    fde = logged_page(width=390)
    tenant(fde, fdg_url)
    go(fde, fdg_url, "connections", "数据接入与工具")
    button(fde, "多轮示例").click()
    expect(fde.locator("#cap-source [name=format]")).to_have_value("dialogue")
    fde.locator("#cap-source select[name=target]").select_option(ident)
    expect(fde.locator("#cap-source [name=format]")).to_have_value("json")
    expect(fde.locator("#cap-source option[value=dialogue]")).to_have_js_property(
        "disabled", True
    )
    button(fde, "填入示例").click()
    fde.route(
        "**/imports/preview",
        lambda route: route.fulfill(json={"mode": "io", "preview_digest": "a" * 64}),
    )
    with fde.expect_response("**/imports/preview") as response:
        button(fde, "探测字段").click()
    assert response.value.json()["mode"] == "io"
    expect(fde.locator("[data-cap-errors]")).to_contain_text("未能核实独立结果读取授权")
    expect(button(fde, "保存到样本库")).to_have_count(0)
    fits(fde)


def test_result_mapping_error_can_be_corrected_without_losing_the_order(
    logged_page, fdg_url, tmp_path
):
    admin = logged_page("admin")
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    page = logged_page(width=390)
    tenant(page, fdg_url)
    go(page, fdg_url, "connections", "数据接入与工具")
    page.locator("#cap-source select[name=target]").select_option(ident)
    button(page, "填入示例").click()
    record = json.loads(page.locator("[name=content]").input_value())[0]
    record["events"][0]["status"] = "WAITING_LOCAL"
    source = json.dumps([record], ensure_ascii=False)
    page.locator("[name=content]").fill(source)
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text("未映射")
    expect(button(page, "保存到样本库")).to_have_count(0)
    details = page.locator("#cap-mapping summary")
    expect(details).to_be_visible(timeout=1200)
    details.click()
    mapping = page.locator("#cap-mapping textarea[name=states]")
    wrong = '{"PENDING":"CONFIRMED","WAITING_LOCAL":"PENDING"}'
    mapping.fill(wrong)
    button(page, "更新预览").click()
    expect(page.locator("#cap-preview")).to_contain_text("不能改变已有业务状态")
    expect(mapping).to_have_value(wrong)
    expect(page.locator("[name=content]")).to_have_value(source)
    expect(button(page, "保存到样本库")).to_have_count(0)
    mapping.fill('{"WAITING_LOCAL":"PENDING"}')
    button(page, "更新预览").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    expect(page.locator("#cap-adjust")).to_contain_text("已重新校验", timeout=1200)
    fits(page)
    screenshot(page, "round6-mapping-recovered-390")
    save(page)
    expect(page.locator("[data-result-check]")).to_contain_text("待确认")
    expect(page.locator("[data-node=request]")).to_contain_text(record["request_id"])


@pytest.mark.parametrize("width", [390, 1440])
def test_recovery_rechecks_result_installation_instead_of_enabling_replacement(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)

    def replace(stamp):
        with connect(tmp_path / "browser.sqlite3", write=True) as db:
            assert (
                db.execute(
                    "UPDATE targets SET created_at=? WHERE tenant='hl' AND id=?",
                    (stamp, ident),
                ).rowcount
                == 1
            )
        result = admin.request.get(
            fdg_url + "/api/capabilities/catalog", headers={"X-Tenant": "hl"}
        ).json()
        return result["result_access"]["sources"][0]

    initial = replace("2031-01-01")
    admin.reload()
    restore = button(admin, "恢复结果读取")
    expect(restore).to_be_visible()
    current = replace("2032-01-01")
    path = "**/targets/" + ident + "/result-access"
    with admin.expect_response(path) as stale:
        restore.press("Enter")
    assert stale.value.status == 409
    assert (
        stale.value.request.post_data_json["grant_version"] == initial["grant_version"]
    )
    expect(admin.locator("[data-cap-errors]")).to_contain_text("版本已变化")
    refresh = button(admin, "重新核对来源")
    expect(refresh).to_be_visible()
    with admin.expect_response("**/api/capabilities/catalog") as readback:
        refresh.press("Enter")
    assert readback.value.json()["result_access"]["sources"] == [current]
    expect(restore).to_be_visible()
    expect(admin.locator("#cap-main")).to_contain_text(current["grant_version"][:8])
    assert restore.bounding_box()["height"] >= 44
    fits(admin)
    with admin.expect_response(path) as enabled:
        restore.press("Enter")
    assert enabled.value.status == 200 and enabled.value.json()["active"] is True
    assert (
        enabled.value.request.post_data_json["grant_version"]
        == current["grant_version"]
    )
    expect(button(admin, "停用结果读取")).to_be_visible()
    fits(admin)


@pytest.mark.parametrize("missing", [True, False])
def test_result_source_with_incomplete_version_requires_read_only_refresh(
    logged_page, fdg_url, tmp_path, missing
):
    admin = logged_page("admin", width=390)
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    button(admin, "停用结果读取").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    writes = []
    admin.on(
        "request",
        lambda r: writes.append(r.url) if r.url.endswith("/result-access") else None,
    )

    def incomplete(route):
        response = route.fetch()
        catalog = response.json()
        source = catalog["result_access"]["sources"][0]
        assert source["id"] == ident and not source["active"]
        version = source.pop("grant_version")
        if not missing:
            source["grant_version"] = version[:8]
        route.fulfill(response=response, json=catalog)

    catalog_path = "**/api/capabilities/catalog"
    admin.route(catalog_path, incomplete, times=1)
    with admin.expect_response(catalog_path) as damaged:
        admin.reload()
    shown = damaged.value.json()["result_access"]["sources"][0]
    assert len(shown.get("grant_version", "")) == (0 if missing else 8)
    expect(admin.locator("#cap-main")).to_contain_text("授权标识不完整", timeout=1500)
    expect(button(admin, "恢复结果读取")).to_have_count(0)
    expect(admin.get_by_label("新实例名称")).to_be_visible()
    fits(admin)
    with admin.expect_response(catalog_path) as checked:
        button(admin, "重新核对来源").press("Enter")
    assert not checked.value.json()["result_access"]["sources"][0]["active"]
    expect(button(admin, "恢复结果读取")).to_be_visible()
    assert writes == []


@pytest.mark.parametrize("width", [390, 1440])
def test_result_graph_disambiguates_same_request_and_discards_stale_origin(
    logged_page, fdg_url, tmp_path, width
):
    from tests.test_capabilities import PENDING, TIME

    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    ident = setup(admin, fdg_url)
    fde = logged_page(width=width)
    tenant(fde, fdg_url)
    result = fde.locator("[data-result-check]")
    scope = result.locator("[data-result-scope]")
    samples = []
    for env, status, expected in (
        ("test", "PENDING", "待确认"),
        ("production", "CONFIRMED", "已确认"),
        ("", None, "未知"),
    ):
        record = {
            "request_id": "R60-SAME",
            "replied_at": TIME,
            "reply": "已预约成功。",
            "user": "合成预约",
            "events": [],
        }
        if env:
            record["environment"] = env
            record["events"] = [
                dict(PENDING, source_event_id="E60", source_revision=1, status=status)
            ]
        go(fde, fdg_url, "connections", "数据接入与工具")
        fde.locator("#cap-source [name=target]").select_option(ident)
        fde.get_by_label("数据内容").fill(json.dumps([record], ensure_ascii=False))
        button(fde, "探测字段").click()
        with fde.expect_response("**/imports/commit") as response:
            save(fde)
        samples.append((response.value.json()["first_sample"], env, expected))
    assert len({sid for sid, _, _ in samples}) == 3
    fde.goto(fdg_url + "/#ontology/" + samples[0][0])
    chooser = fde.locator("[name=selected]")
    for sid, env, expected in samples:
        chooser.select_option(sid)
        expect(result).to_contain_text(expected)
        expect(scope).to_contain_text(ident, timeout=1600)
        expect(scope).to_contain_text(env or "未声明")
        if width < 700:
            expect(fde.locator(".graph-quick")).to_contain_text(env or "未声明")
        fde.reload()
        expect(chooser).to_have_value(sid)
        expect(scope).to_contain_text(env or "未声明")
        expect(result).to_contain_text(expected)
        expect(fde.locator("[data-node=rule]")).to_have_count(0)
        fits(fde)

    def no_origin():
        with fde.expect_response("**/ontology?**") as current:
            fde.reload()
        view = current.value.json()["evidence"]
        assert "result_target_id" not in view and "result_check" not in view
        expect(fde.locator("#cap-result")).to_contain_text("当前无可用的结果授权")
        expect(fde.locator("[data-result-scope]")).to_have_count(0)
        expect(fde.locator("#cap-result")).not_to_contain_text(ident)

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='hl' AND id=?",
                (samples[-1][0],),
            ).rowcount
            == 1
        )
    no_origin()
    chooser.select_option(samples[1][0])
    expect(scope).to_contain_text("production")
    button(admin, "停用结果读取").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    no_origin()
    expect(fde.locator("#cap-result")).not_to_contain_text("production")

    # The same disabled source must stay disabled on the modeling page, even
    # though the registered target still exists in the tenant's directory.
    box = fde.get_by_role("region", name="企业与业务系统")
    entry = box.get_by_text(ident, exact=True).locator("../..")

    def check_model(authorized):
        with fde.expect_response("**/api/capabilities/catalog") as response:
            if fde.url.endswith("#modeling"):
                fde.reload()
            else:
                fde.goto(fdg_url + "/#modeling")
        catalog = response.value.json()
        source = next(
            x for x in catalog["result_access"]["sources"] if x["id"] == ident
        )
        assert source["active"] is authorized
        expect(entry).to_contain_text("合成结果来源")
        expect(entry).to_contain_text(
            "结果只读" if authorized else "结果未授权", timeout=1600
        )
        expect(entry).not_to_contain_text("结果未授权" if authorized else "结果只读")
        expect(button(box, "生成模型草稿")).to_have_count(0)
        fits(fde)

    check_model(False)
    button(admin, "恢复结果读取").click()
    expect(button(admin, "停用结果读取")).to_be_visible()
    check_model(True)
