"""Browser checks for session rotation, scoped audit history and local target bindings."""

import sqlite3
from contextlib import closing

import pytest
from playwright.sync_api import expect

from fdg.core import now

OBSERVE_MODEL_SESSION = True


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_password_rotation_keeps_current_session_only(logged_page, fdg_url):
    current = logged_page(width=390)
    old = logged_page()
    current.goto(fdg_url + "/#account")
    previous = current.get_by_label("当前密码")
    new = current.get_by_label("新密码", exact=False)
    previous.fill("incorrect")
    new.fill("New-FDG-example-2026!")
    button(current, "保存密码").click()
    expect(current.get_by_role("main").get_by_role("alert")).to_contain_text(
        "当前密码不匹配"
    )
    previous.fill("Fdg-test-2026!")
    button(current, "保存密码").click()
    expect(current.get_by_text("密码已更新，本次会话仍可使用。")).to_be_visible()
    expect(previous).to_have_value("")
    expect(new).to_have_value("")
    fits(current)

    old.reload()
    expect(old.get_by_role("heading", name="登录 FDG")).to_be_visible()
    # A second write requires the rotated CSRF token as well as the new cookie.
    current.locator("#out").click()
    expect(current.get_by_role("heading", name="登录 FDG")).to_be_visible()
    current.get_by_label("账号", exact=True).fill("fde")
    current.get_by_label("密码", exact=True).fill("New-FDG-example-2026!")
    button(current, "登录").click()
    expect(current.get_by_role("heading", name="FDE 大盘")).to_be_visible()


def test_audit_search_and_cursor_pages_are_tenant_scoped(logged_page, tmp_path):
    # Populate more than a page without performing 100 unrelated business actions.
    with closing(sqlite3.connect(tmp_path / "browser.sqlite3")) as db, db:
        for tenant, count in (("jc", 102), ("hl", 1)):
            db.executemany(
                "INSERT INTO events(tenant,actor,role,action,resource,detail,created_at) VALUES(?,?,?,?,?,?,?)",
                [
                    (
                        tenant,
                        "fde",
                        "fde",
                        "evaluation.run",
                        f"{tenant}-{i:03}",
                        '{"memo":"private-note"}',
                        now(),
                    )
                    for i in range(count)
                ],
            )
    page = logged_page("auditor")
    audit = page.locator("#auditRows")
    expect(audit.locator("tbody tr")).to_have_count(100)
    expect(audit).not_to_contain_text("private-note")
    expect(audit).not_to_contain_text("hl-000")
    query = page.get_by_label("检索审计记录")
    query.fill("执行金标评测")
    button(page, "搜索").click()
    expect(audit.locator("tbody tr").first).to_contain_text("jc-101")
    expect(audit.locator("tbody tr").last).to_contain_text("jc-002")
    button(page, "下一页").click()
    expect(audit.locator("tbody tr")).to_have_count(2)
    expect(audit.locator("tbody tr").first).to_contain_text("jc-001")
    expect(button(page, "下一页")).to_be_disabled()
    page.set_viewport_size({"width": 360, "height": 800})
    fits(page)
    button(page, "上一页").click()
    expect(audit.locator("tbody tr")).to_have_count(100)
    query.fill("no-such-entry")
    button(page, "搜索").click()
    expect(audit).to_contain_text("没有匹配的审计记录")
    button(page, "清除").click()
    expect(audit).to_contain_text("session.login")
    expect(button(page, "上一页")).to_be_disabled()
    fits(page)


def test_target_binding_and_fde_read_only_view(logged_page, fdg_url):
    admin = logged_page("admin", width=390)
    admin.locator("#newTarget").click()
    admin.get_by_label("系统名称").fill("接诊回执")
    admin.get_by_label("系统类型").select_option("business")
    button(admin, "确认绑定").click()
    expect(admin.get_by_text("接诊回执", exact=True)).to_be_visible()
    fits(admin)
    admin.get_by_label("切换租户").select_option("hl")
    expect(admin.locator(".wb-top")).to_contain_text("仅输入输出")
    admin.locator("#newTarget").click()
    expect(admin.get_by_label("系统类型").locator("option")).to_have_count(1)
    expect(admin.get_by_label("系统类型")).to_have_value("service")
    button(admin, "取消").click()
    expect(admin.get_by_role("dialog")).to_have_count(0)
    expect(admin.locator(".wb-view")).not_to_contain_text("接诊回执")

    fde = logged_page()
    fde.goto(fdg_url + "/#workspace")
    expect(fde.get_by_text("接诊回执", exact=True)).to_be_visible()
    expect(
        fde.locator("#newMember, #newTarget, #newWorkspace, [data-remove]")
    ).to_have_count(0)
    expect(fde.get_by_role("heading", name="成员与角色")).to_have_count(0)


def test_dashboard_tenant_switch_fits_and_persists_on_mobile(logged_page):
    page = logged_page(width=320, height=844)
    panel = page.locator("section").filter(
        has=page.get_by_role("heading", name="租户概览", exact=True)
    )
    target = panel.locator("tbody tr").filter(has_text="智能质检中心")
    switch = button(target, "进入工作区")
    expect(switch).to_be_visible()
    for width in (320, 390, 768, 1440):
        page.set_viewport_size({"width": width, "height": 844})
        assert panel.locator("table").evaluate(
            "table => table.parentElement.scrollWidth <= table.parentElement.clientWidth"
        )
        bounds = switch.bounding_box()
        assert 0 <= bounds["x"] and bounds["x"] + bounds["width"] <= width
        fits(page)

    page.set_viewport_size({"width": 320, "height": 844})
    switch.click()
    expect(target.get_by_text("当前租户", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_label("切换租户")).to_have_value("hl")
    expect(target.get_by_text("当前租户", exact=True)).to_be_visible()
    expect(panel.get_by_text("当前租户", exact=True)).to_have_count(1)
    fits(page)


def open_enterprise(page):
    main = page.locator("main")
    main.get_by_role("link", name="业务建模", exact=True).click()
    enterprise = main.get_by_role("region", name="企业与业务系统")
    expect(enterprise).to_be_visible()
    return enterprise


@pytest.mark.parametrize("width", [320, 1440])
def test_model_discovery_uses_only_current_enterprise_and_system(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin")
    admin.locator("#newTarget").click()
    admin.get_by_label("系统名称").fill("售后处理系统")
    admin.get_by_label("系统类型").select_option("business")
    button(admin, "确认绑定").click()
    expect(admin.get_by_text("售后处理系统", exact=True)).to_be_visible()

    page = logged_page(width=width)
    page.goto(fdg_url + "/#connections")
    page.locator("#cap-source select[name=target]").select_option("booking")
    path = tmp_path / "预约系统建模.csv"
    path.write_text(
        "编号,用户输入,回复,回复时间,业务状态,发生时间,可见时间,规则版本\n"
        "CSV-01,帮我预约,预约成功,2026-12-19T10:00:00Z,待确认,2026-12-19T09:50:00Z,2026-12-19T09:59:00Z,R1\n"
        "CSV-02,预约,处理中,2026-12-19T10:01:00Z,,,,R1\n",
        encoding="utf-8-sig",
    )
    page.get_by_label("选择文件", exact=True).set_input_files(path)
    button(page, "探测字段").click()
    page.locator("select[name=request_id]").select_option("编号")
    button(page, "更新预览").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    page.locator("#cap-confirm").check()
    button(page, "保存到样本库").click()
    expect(page.get_by_role("heading", name="证据关系")).to_be_visible()
    page.goto(fdg_url + "/#dashboard")
    reads = []
    page.on("request", lambda r: reads.append((r.method, r.url)))
    enterprise = open_enterprise(page)
    expect(enterprise).to_contain_text("智能客服运营")
    expect(enterprise).to_contain_text("3 套业务系统")
    expect(enterprise).to_contain_text("售后处理系统")
    generate = button(enterprise, "生成模型草稿")
    expect(generate).to_be_in_viewport()
    assert generate.bounding_box()["height"] >= 44
    assert not any(url.endswith("/discovery") for _, url in reads)
    generate.focus()
    with page.expect_response("**/api/capabilities/discovery") as response:
        page.keyboard.press("Enter")
    report = response.value.json()
    systems = {row["name"]: row for row in report["systems"]}
    first = systems["业务工单与预约结果"]
    assert first["id"] == "booking" and first["samples"] == 2 and first["evidence"] == 1
    assert report["unassigned"] > 0
    expect(enterprise).to_contain_text(f"{report['unassigned']} 条样本未归属")
    draft = enterprise.get_by_role("region", name="只读模型草稿")
    expect(draft).to_contain_text("业务工单与预约结果")
    expect(draft).to_contain_text("回复时点可核对的回执 1 / 2")
    expect(draft).to_contain_text("候选步骤")
    for field in first["fields"] + first["steps"]:
        expect(
            draft.get_by_role("listitem").filter(has_text=field["label"]).first
        ).to_contain_text(f"{field['count']} / 2")
    expect(draft).to_contain_text(first["gaps"][0])
    fits(page)
    empty = enterprise.get_by_role("button", name="售后处理系统")
    assert empty.bounding_box()["height"] >= 44
    empty.click()
    expect(empty).to_have_attribute("aria-pressed", "true")
    expect(draft).to_contain_text(systems["售后处理系统"]["gaps"][0])
    expect(draft).not_to_contain_text("1 / 2")
    expect(draft).not_to_contain_text("0 / 0")
    fits(page)
    assert [method for method, url in reads if url.endswith("/discovery")] == ["GET"]
    assert not [method for method, url in reads if "/api/" in url and method != "GET"]
    enterprise.get_by_role("link", name="查看系统配置").click()
    expect(
        page.get_by_role("heading", name="租户与目标系统", exact=True)
    ).to_be_visible()
    expect(page.locator("main")).to_contain_text("售后处理系统")
    expect(page.locator("#newTarget")).to_have_count(0)
    page.go_back()
    expect(generate).to_be_visible()
    expect(draft).to_have_count(0)
    page.get_by_label("切换租户", exact=True).select_option("hl")
    enterprise = open_enterprise(page)
    expect(enterprise).to_contain_text("智能质检中心")
    expect(enterprise).not_to_contain_text("售后处理系统")
    expect(generate).to_have_count(0)
    expect(draft).to_have_count(0)
    assert [method for method, url in reads if url.endswith("/discovery")] == ["GET"]


def test_model_discovery_recovers_and_drops_stale_results(logged_page):
    page = logged_page()
    enterprise = open_enterprise(page)
    draft = enterprise.get_by_role("region", name="只读模型草稿")
    button(enterprise, "生成模型草稿").click()
    expect(draft).to_be_visible()
    page.route(
        "**/api/capabilities/discovery",
        lambda route: route.fulfill(status=503, json={"detail": "自动建模暂不可用"}),
        times=1,
    )
    button(enterprise, "重新生成").click()
    expect(enterprise.get_by_role("alert")).to_contain_text("自动建模暂不可用")
    expect(draft).to_have_count(0)
    expect(
        page.locator("main").get_by_role("link", name="语音客服", exact=True)
    ).to_be_visible()
    button(enterprise, "重试").click()
    expect(draft).to_be_visible()
    page.reload()
    expect(button(enterprise, "生成模型草稿")).to_be_visible()
    expect(draft).to_have_count(0)


@pytest.mark.parametrize("width", [320, 1440])
def test_simulated_platform_discovery_needs_no_import_or_real_grant(logged_page, width):
    page = logged_page(width=width)
    calls = []
    page.on("request", lambda r: calls.append(r) if "/discovery" in r.url else None)
    enterprise = open_enterprise(page)
    scope = enterprise.get_by_label("模拟授权范围")
    discover = button(enterprise, "模拟授权并发现系统")
    expect(discover).to_be_in_viewport()
    assert not calls
    assert discover.bounding_box()["height"] >= 44
    discover.focus()
    with page.expect_response("**/api/capabilities/discovery/preview") as response:
        page.keyboard.press("Enter")
    assert response.value.ok
    assert calls[0].method == "POST"
    assert calls[0].post_data_json == {"tenant": "jc", "platform": "suite"}
    report = response.value.json()
    assert report["complete"] and report["simulated"] and not report["external_calls"]
    assert len(report["systems"]) == 3 and len(report["candidates"]) == 2
    assert {item["name"] for item in report["systems"]} == {
        "智能客服",
        "智能质检",
        "工单中心",
    }
    assert {item["field"] for item in report["candidates"]} == {
        "conversation_id",
        "ticket_id",
    }
    preview = enterprise.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("3 套系统")
    expect(preview).to_contain_text("2 个域名")
    expect(preview).to_contain_text("候选关系")
    expect(preview).to_contain_text("待核对")
    expect(preview).not_to_contain_text("业务工单与预约结果")
    for system in report["systems"]:
        card = preview.get_by_role("region", name=system["name"], exact=True)
        for value in [
            system["id"],
            system["domain"],
            *system["paths"],
            *system["basis"],
        ]:
            expect(card).to_contain_text(value)
        for field in system["fields"]:
            expect(card).to_contain_text(field["label"])
            expect(card).to_contain_text(field["key"])
    for link in report["candidates"]:
        expect(preview).to_contain_text(link["basis"])
    fits(page)
    scope.select_option("partial")
    expect(preview).to_have_count(0)
    assert len(calls) == 1
    with page.expect_response("**/api/capabilities/discovery/preview") as second:
        discover.click()
    partial = second.value.json()
    assert len(calls) == 2 and calls[1].post_data_json == {
        "tenant": "jc",
        "platform": "partial",
    }
    assert not partial["complete"] and partial["gaps"]
    expect(preview).to_contain_text("2 套系统")
    expect(preview).to_contain_text("部分目录")
    for reason in partial["gaps"]:
        expect(preview).to_contain_text(reason)
    for hidden in {s["id"] for s in report["systems"]} - {
        s["id"] for s in partial["systems"]
    }:
        expect(
            preview.get_by_role(
                "region",
                name=next(s["name"] for s in report["systems"] if s["id"] == hidden),
                exact=True,
            )
        ).to_have_count(0)
    fits(page)
    page.reload()
    expect(discover).to_be_visible()
    expect(preview).to_have_count(0)
    page.get_by_label("切换租户", exact=True).select_option("hl")
    open_enterprise(page)
    expect(discover).to_have_count(0)
    assert len(calls) == 2


@pytest.mark.parametrize(
    "flaw",
    ["missing_page", "wrong_field", "duplicate_app", "same_endpoint", "stale_tenant"],
)
def test_model_refuses_inconsistent_discovery_and_recovers(logged_page, flaw):
    page = logged_page(width=390)
    enterprise = open_enterprise(page)
    preview = enterprise.get_by_role("region", name="模拟平台模型草稿")
    path = "**/api/capabilities/discovery/preview"
    injected = []

    def change(route):
        original = route.fetch()
        data = original.json()
        if flaw == "missing_page":
            data["pages"] = {"expected": 2, "received": [1]}
        elif flaw == "wrong_field":
            data["candidates"][0]["field"] = "missing_key"
        elif flaw == "duplicate_app":
            data["systems"].append(data["systems"][0])
        elif flaw == "same_endpoint":
            link = data["candidates"][0]
            link.update(to=link["from"], to_domain=link.get("from_domain"))
        else:
            data["tenant"] = "hl"
        injected.append(flaw)
        route.fulfill(response=original, json=data)

    page.route(path, change, times=1)
    button(enterprise, "模拟授权并发现系统").click()
    alert = enterprise.get_by_role("alert")
    expect(alert.or_(preview).first).to_be_visible()
    assert injected == [flaw]
    expect(preview).to_have_count(0, timeout=1200)
    expect(alert).to_contain_text("目录与当前模拟授权不一致")
    button(alert, "重试").click()
    expect(preview).to_contain_text("3 套系统")
    expect(preview).to_contain_text("已读取 2 / 2 页")
    fits(page)


@pytest.mark.parametrize("width", [320, 1440])
def test_model_uses_domain_and_application_for_each_relationship(logged_page, width):
    page = logged_page(width=width)
    errors = []
    page.on("pageerror", lambda e: errors.append(str(e)))
    enterprise = open_enterprise(page)
    scope = enterprise.get_by_label("模拟授权范围")
    expect(scope.locator('[value="branches"]')).to_have_count(1, timeout=1200)
    scope.select_option("branches")
    with page.expect_response("**/api/capabilities/discovery/preview") as received:
        button(enterprise, "模拟授权并发现系统").press("Enter")
    report = received.value.json()
    preview = enterprise.get_by_role("region", name="模拟平台模型草稿")
    expect(preview).to_contain_text("4 套系统")
    expect(preview).to_contain_text("3 个域名")
    expect(preview).to_contain_text("AI 类型建议")
    links = preview.locator("[data-relation]")
    expect(links).to_have_count(len(report["candidates"]))
    names = {(s["domain"], s["id"]): s["name"] for s in report["systems"]}
    for i, link in enumerate(report["candidates"]):
        for side in ("from", "to"):
            domain = link[side + "_domain"]
            expect(links.nth(i)).to_contain_text(names[domain, link[side]])
            expect(links.nth(i)).to_contain_text(domain)
    fits(page)
    scope.select_option("partial")
    expect(preview).to_have_count(0)
    button(enterprise, "模拟授权并发现系统").click()
    expect(preview).to_contain_text("已读取 1 / 2 页")
    expect(preview).not_to_contain_text("分部客服")
    assert not errors


@pytest.mark.parametrize(
    "flaw", ["wrong_tenant", "invalid_count", "unknown_system", "wrong_mode"]
)
def test_enterprise_draft_requires_current_tenant_and_catalog(logged_page, flaw):
    page = logged_page(width=390)
    enterprise = open_enterprise(page)
    calls = []

    def drift(route):
        reply = route.fetch()
        data = reply.json()
        if flaw == "wrong_tenant":
            data["tenant"] = "hl"
        elif flaw == "unknown_system":
            data["systems"][0]["id"] = "unbound"
        elif flaw == "wrong_mode":
            data["systems"][0]["mode"] = (
                "full" if data["systems"][0]["mode"] == "io" else "io"
            )
        else:
            data["systems"][0]["evidence"] = data["systems"][0]["samples"] + 1
        calls.append(flaw)
        route.fulfill(response=reply, json=data)

    page.route("**/api/capabilities/discovery", drift, times=1)
    button(enterprise, "生成模型草稿").click()
    draft = enterprise.get_by_role("region", name="只读模型草稿")
    alert = enterprise.get_by_role("alert")
    expect(alert.or_(draft).first).to_be_visible()
    assert calls == [flaw]
    expect(draft).to_have_count(0, timeout=1200)
    expect(alert).to_contain_text("草稿与当前租户、系统或统计口径不一致")
    button(alert, "重试").click()
    expect(draft).to_be_visible()
    fits(page)


@pytest.mark.parametrize(
    "fault", ["lost_systems", "lost_relationship", "mixed_version", "cross_instance"]
)
def test_model_scope_and_returned_directory_must_reconcile(logged_page, fault):
    page = logged_page(width=390)
    enterprise = open_enterprise(page)
    preview = enterprise.get_by_role("region", name="模拟平台模型草稿")
    probe = []

    def change(route):
        raw = route.fetch()
        report = raw.json()
        if fault == "lost_systems":
            report.update(systems=[], candidates=[])
        elif fault == "lost_relationship":
            assert report["candidates"].pop()
        elif fault == "mixed_version":
            for row in report.get("manifest", []):
                row["version"] = "000000000000"
        else:
            report["candidates"][0]["to_instance"] = "unrelated"
        probe.append(fault)
        route.fulfill(response=raw, json=report)

    page.route("**/api/capabilities/discovery/preview", change, times=1)
    button(enterprise, "模拟授权并发现系统").click()
    alert = enterprise.get_by_role("alert")
    expect(alert.or_(preview).first).to_be_visible()
    assert probe == [fault]
    expect(preview).to_have_count(0, timeout=900)
    expect(alert).to_contain_text("目录与当前模拟授权不一致")
    button(alert, "重试").click()
    expect(preview).to_contain_text("3 套系统")
    fits(page)


@pytest.mark.parametrize("width", [1440, 320])
def test_shared_directory_uses_instance_for_drill_and_recovers_after_revocation(
    logged_page, width
):
    page = logged_page(width=width)
    area = open_enterprise(page)
    scope = area.get_by_label("模拟授权范围")
    expect(scope.locator('[value="shared"]')).to_have_count(1, timeout=1200)
    scope.select_option("shared")
    path = "**/api/capabilities/discovery/preview"
    start = button(area, "模拟授权并发现系统")
    with page.expect_response(path) as first:
        start.press("Enter")
    data = first.value.json()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    expect(draft).to_contain_text(data["model_version"])
    expect(draft).to_contain_text("4 套系统")
    expect(draft.locator("[data-relation]")).to_have_count(2)
    for name in ("北区", "南区"):
        picker = button(draft, name)
        assert picker.bounding_box()["height"] >= 44
        picker.press("Enter")
        expect(picker).to_have_attribute("aria-pressed", "true")
        expect(draft.locator("[data-application]")).to_have_count(2)
        expect(draft.locator("[data-relation]")).to_have_count(1)
        expect(draft.locator("[data-relation]")).to_contain_text(name)
        expect(draft.locator("[data-relation]")).to_contain_text("conversation_id")
        fits(page)
    page.route(
        path,
        lambda r: r.fulfill(status=403, json={"detail": "模拟授权已撤回"}),
        times=1,
    )
    start.click()
    expect(area.get_by_role("alert")).to_contain_text("模拟授权已撤回")
    expect(draft).to_have_count(0)
    with page.expect_response(path) as latest:
        button(area, "重试").click()
    assert latest.value.json() == data
    expect(draft.locator("[data-application]")).to_have_count(4)
    expect(draft.locator("[data-relation]")).to_have_count(2)
    fits(page)


@pytest.mark.parametrize("preview", [True, False])
def test_model_stalled_read_can_retry_without_late_draft(logged_page, preview):
    page = logged_page(width=390)
    area = open_enterprise(page)
    page.clock.install()
    calls = []
    held = []
    path = "/api/capabilities/discovery" + ("/preview" if preview else "")
    action = "模拟授权并发现系统" if preview else "生成模型草稿"
    name = "模拟平台模型草稿" if preview else "只读模型草稿"
    draft = area.get_by_role("region", name=name)
    page.on(
        "request", lambda q: calls.append(q.method) if q.url.endswith(path) else None
    )

    def stall(route):
        reply = route.fetch()
        assert reply.ok
        held.append((route, reply))
        page.evaluate("document.documentElement.dataset.holding='yes'")

    page.route("**" + path, stall, times=1)
    button(area, action).click()
    expect(page.locator("html")).to_have_attribute("data-holding", "yes")
    try:
        page.clock.fast_forward(16000)
        alert = area.get_by_role("alert")
        expect(alert).to_contain_text("超时", timeout=1500)
        expect(draft).to_have_count(0)
        button(alert, "重试").click()
        expect(draft).to_be_visible()
        assert calls == (["POST"] if preview else ["GET"]) * 2
    finally:
        route, reply = held.pop()
        route.fulfill(response=reply)
    expect(draft).to_be_visible()
    expect(area.get_by_role("alert")).to_have_count(0)
    fits(page)


@pytest.mark.parametrize("width", [1440, 320])
def test_directory_dialogue_applies_in_place_and_undo_restores_endpoints(
    logged_page, width
):
    page = logged_page(width=width)
    area = open_enterprise(page)
    area.get_by_label("模拟授权范围").select_option("shared")
    button(area, "模拟授权并发现系统").click()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    expect(draft.locator("[data-application]")).to_have_count(4)
    edits = draft.get_by_label("对话调整草稿")
    expect(edits).to_be_visible(timeout=1200)
    requests = []
    page.on(
        "request",
        lambda req: requests.append(req.method) if req.method != "GET" else None,
    )
    button(draft, "南区").click()
    submit = button(draft, "应用调整")
    for field in [edits, submit]:
        assert field.bounding_box()["height"] >= 44
    edits.fill("把客服改名为售后中心")
    edits.press("Enter")
    service = draft.locator("[data-application]").filter(has_text="售后中心")
    expect(service).to_have_count(1)
    expect(service.locator("h4")).to_contain_text("售后中心")
    expect(service).to_contain_text("南区")
    expect(draft.locator("[data-relation]")).to_contain_text("售后中心")
    expect(draft.get_by_role("log")).to_contain_text("智能客服")
    expect(draft.get_by_role("log")).to_contain_text("售后中心")
    expect(edits).to_have_value("")
    fits(page)
    edits.fill("把售后中心的类型改为工单管理")
    submit.click()
    expect(service).to_contain_text("人工类型 · 工单管理")
    expect(service).to_contain_text("AI 类型建议 · 智能客服")
    edits.fill("取消售后中心和质检的关联")
    edits.press("Enter")
    expect(draft.locator("[data-relation]")).to_have_count(0)
    expect(draft).to_contain_text("当前显示 2 套系统 · 0 条候选关系")
    expect(draft).to_contain_text("已从草稿移除")
    button(draft, "北区").click()
    expect(draft.locator("[data-relation]")).to_contain_text("智能客服")
    expect(
        draft.locator("[data-application]").filter(has_text="售后中心")
    ).to_have_count(0)
    button(draft, "南区").click()
    button(draft, "撤销上一步").press("Enter")
    expect(draft.locator("[data-relation]")).to_contain_text("售后中心")
    expect(service).to_contain_text("人工类型 · 工单管理")
    button(draft, "恢复扫描结果").click()
    expect(draft.locator("[data-relation]")).to_contain_text("智能客服")
    expect(
        draft.locator("[data-application]").filter(has_text="人工类型")
    ).to_have_count(0)
    expect(service).to_have_count(0)
    assert not requests
    fits(page)


def test_directory_dialogue_disambiguates_without_persisting_or_reusing_answers(
    logged_page,
):
    page = logged_page(width=390)
    area = open_enterprise(page)
    area.get_by_label("模拟授权范围").select_option("shared")
    run = button(area, "模拟授权并发现系统")
    run.click()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    expect(draft.locator("[data-application]")).to_have_count(4)
    edits = draft.get_by_label("对话调整草稿")
    expect(edits).to_be_visible(timeout=1200)
    edits.fill("把客服改名为客户支持")
    edits.press("Enter")
    choices = draft.get_by_role("group", name="选择要调整的对象")
    expect(choices.get_by_role("button")).to_have_count(2)
    renamed = draft.locator("[data-application]").filter(has_text="客户支持")
    expect(renamed).to_have_count(0)
    choices.get_by_role("button").filter(has_text="南区").click()
    expect(renamed).to_have_count(1)
    expect(renamed).to_contain_text("南区")
    expect(draft.locator("[data-relation]").filter(has_text="客户支持")).to_have_count(
        1
    )
    edits.fill("直接发布并绑定全部系统")
    edits.press("Enter")
    expect(draft.get_by_role("alert")).to_be_visible()
    expect(renamed).to_have_count(1)
    expect(edits).to_have_value("直接发布并绑定全部系统")
    with page.expect_response("**/api/capabilities/discovery/preview"):
        run.click()
    expect(draft.locator("[data-application]")).to_have_count(4)
    expect(draft).not_to_contain_text("客户支持")
    expect(edits).to_have_value("")
    expect(choices).to_have_count(0)
    expect(button(draft, "撤销上一步")).to_be_disabled()
    fits(page)


def _scan_personal_draft(page):
    area = open_enterprise(page)
    area.get_by_label("模拟授权范围").select_option("shared")
    start = button(area, "模拟授权并发现系统")
    with page.expect_response("**/discovery/preview") as scan:
        start.click()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    expect(draft.locator("[data-application]")).to_have_count(4)
    expect(button(draft, "保存个人草稿")).to_be_visible(timeout=1500)
    return draft, start, scan.value.json()


@pytest.mark.parametrize("width", [1440, 320])
def test_model_draft_is_personal_explicit_and_restorable(logged_page, width):
    page = logged_page(width=width)
    draft, start, scan = _scan_personal_draft(page)
    submit = button(draft, "保存个人草稿")
    restore = button(draft, "载入已存草稿")
    expect(submit).to_be_disabled()
    requests = []
    page.on("request", lambda r: requests.append(r.url) if r.method != "GET" else None)
    field = draft.get_by_label("对话调整草稿")
    for instruction in [
        "把南区客服改名为售后组",
        "把售后组的类型改为工单管理",
        "取消售后组和质检的关联",
    ]:
        field.fill(instruction)
        field.press("Enter")
        expect(field).to_have_value("")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    assert not requests
    assert submit.bounding_box()["height"] >= 44
    with page.expect_response("**/discovery/drafts") as response:
        submit.press("Enter")
    result = response.value.json()
    sent = response.value.request.post_data_json
    assert sent["base_revision"] == 0 and sent["model_version"] == scan["model_version"]
    assert len(sent["patch"]["systems"]) == 1 and len(sent["patch"]["removed"]) == 1
    assert "把南区" not in str(sent) and "suggestion" not in str(sent)
    assert result["saved_draft"]["revision"] == 1
    expect(draft).to_contain_text("已保存 · v1")
    assert len(requests) == 2 and requests[1].endswith("/discovery/preview")
    expect(submit).to_be_disabled()
    page.reload()
    expect(start).to_be_visible()
    expect(draft).to_have_count(0)
    page.get_by_label("模拟授权范围").select_option("shared")
    start.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    expect(draft).not_to_contain_text("售后组")
    expect(draft.locator("[data-relation]")).to_have_count(2)
    assert restore.bounding_box()["height"] >= 44
    restore.press("Enter")
    saved = draft.locator("[data-application]").filter(has_text="售后组")
    expect(saved).to_contain_text("人工类型 · 工单管理")
    expect(saved).to_contain_text("AI 类型建议 · 智能客服")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    expect(draft.locator("[data-relation]")).to_contain_text("北区")
    fits(page)
    button(draft, "撤销上一步").click()
    expect(saved).to_have_count(0)
    expect(draft.locator("[data-relation]")).to_have_count(2)
    restore.click()
    expect(saved).to_have_count(1)
    field.fill("把售后组改名为售后台")
    field.press("Enter")
    submit.click()
    expect(draft).to_contain_text("已保存 · v2")
    expect(draft).to_contain_text("售后台")
    assert sum(url.endswith("/discovery/drafts") for url in requests) == 2
    fits(page)


@pytest.mark.parametrize("failure", ["lost_ack", "readback_missing", "readback_drift"])
def test_model_draft_retry_reconciles_without_duplicate_revision(logged_page, failure):
    page = logged_page(width=390)
    draft, _, _ = _scan_personal_draft(page)
    submit = button(draft, "保存个人草稿")
    field = draft.get_by_label("对话调整草稿")
    field.fill("把北区客服改名为回访组")
    field.press("Enter")
    seen = []

    def intercept(route):
        raw = route.fetch()
        obj = raw.json()
        assert obj["saved_draft"]["revision"] == 1
        seen.append(failure)
        if failure == "lost_ack":
            route.abort()
        else:
            if failure == "readback_missing":
                del obj["saved_draft"]
            else:
                obj["saved_draft"]["patch"]["systems"][0]["name"] = "失配回执"
            route.fulfill(response=raw, json=obj)

    page.route(
        "**/discovery/" + ("drafts" if failure == "lost_ack" else "preview"),
        intercept,
        times=1,
    )
    submit.click()
    expect(draft.get_by_role("alert")).to_contain_text("保存结果未核对")
    assert seen == [failure]
    expect(draft).not_to_contain_text("已保存 ·")
    expect(draft.locator("[data-application]").filter(has_text="回访组")).to_have_count(
        1
    )
    submit.click()
    expect(draft).to_contain_text("已保存 · v1")
    fits(page)


def test_model_draft_prevents_stale_or_partial_restore(logged_page):
    page = logged_page(width=390)
    draft, start, _ = _scan_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    field.fill("把南区质检改名为抽查组")
    field.press("Enter")
    button(draft, "保存个人草稿").click()
    expect(draft).to_contain_text("已保存 · v1")
    start.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    page.route(
        "**/discovery/preview",
        lambda route: route.fulfill(status=403, json={"detail": "模拟授权已撤回"}),
        times=1,
    )
    button(draft, "载入已存草稿").click()
    expect(page.get_by_role("main")).to_contain_text("模拟授权已撤回")
    expect(draft).to_have_count(0)
    page.get_by_label("模拟授权范围").select_option("partial")
    start.click()
    expect(draft).to_contain_text("部分目录")
    expect(button(draft, "保存个人草稿")).to_be_disabled()
    expect(draft).not_to_contain_text("抽查组")


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_draft_comparison_exposes_all_saved_changes_before_cross_instance_write(
    logged_page, width
):
    page = logged_page(width=width)
    draft, start, _ = _scan_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    compare = draft.get_by_role("region", name="调整对照")
    rows = compare.locator("[data-difference]")
    store = button(draft, "保存个人草稿")
    writes = []
    page.on(
        "request",
        lambda r: (
            writes.append(r.post_data_json)
            if r.url.endswith("/discovery/drafts")
            else None
        ),
    )
    expect(compare).to_have_count(0)
    button(draft, "南区").click()
    for cmd in [
        "把客服改名为售后中心",
        "把售后中心的类型改为工单管理",
        "取消售后中心和质检的关联",
    ]:
        field.fill(cmd)
        field.press("Enter")
        expect(field).to_have_value("")
    expect(store).to_be_enabled()
    button(draft, "北区").click()
    expect(store).to_be_disabled(timeout=1300)
    expect(compare).to_contain_text("范围外 3 项")
    expect(rows).to_have_count(3)
    for row in rows.all():
        expect(row).to_contain_text("南区")
    expect(rows.nth(0)).to_contain_text("智能客服")
    expect(rows.nth(0)).to_contain_text("售后中心")
    expect(rows.nth(1)).to_contain_text("智能客服")
    expect(rows.nth(1)).to_contain_text("工单管理")
    expect(rows.nth(2)).to_contain_text("智能质检")
    expect(rows.nth(2)).to_contain_text("conversation_id")
    expect(draft.locator("[data-relation]")).to_contain_text("北区")
    expect(
        draft.locator("[data-application]").filter(has_text="售后中心")
    ).to_have_count(0)
    assert not writes
    reveal = button(compare, "查看全部调整")
    field.fill("别丢掉这条输入")
    expect(reveal).to_be_disabled()
    expect(field).to_have_value("别丢掉这条输入")
    field.fill("")
    assert reveal.bounding_box()["height"] >= 44
    fits(page)
    reveal.press("Enter")
    expect(button(draft, "全部实例")).to_have_attribute("aria-pressed", "true")
    expect(draft.locator("[data-application]")).to_have_count(4)
    expect(reveal).to_have_count(0)
    assert not writes
    store.press("Enter")
    expect(draft).to_contain_text("已保存 · v1")
    assert (
        len(writes) == 1 and writes[0]["patch"]["systems"][0]["instance_id"] == "south"
    )
    assert len(writes[0]["patch"]["removed"]) == 1
    start.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    expect(compare).to_have_count(0)
    button(draft, "载入已存草稿").click()
    expect(rows).to_have_count(3)
    expect(rows.nth(2)).to_contain_text("智能质检")
    expect(draft.locator("[data-relation]")).to_contain_text("北区")
    button(draft, "撤销上一步").click()
    expect(compare).to_have_count(0)
    expect(draft.locator("[data-relation]")).to_have_count(2)
    assert len(writes) == 1
    fits(page)


def test_draft_old_name_after_rename_never_retargets_other_instance(logged_page):
    page = logged_page(width=390)
    draft, start, _ = _scan_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    choices = draft.get_by_role("group", name="选择要调整的对象")
    cards = draft.locator("[data-application]")
    field.fill("把南区客服改名为售后中心")
    field.press("Enter")
    expect(cards.filter(has_text="售后中心")).to_have_count(1)
    for after_reload in [False, True]:
        if after_reload:
            button(draft, "保存个人草稿").click()
            expect(draft).to_contain_text("已保存 · v1")
            start.click()
            expect(draft).to_contain_text("已有个人草稿 · v1")
            button(draft, "载入已存草稿").click()
            expect(cards.filter(has_text="售后中心")).to_have_count(1)
        field.fill("把客服的类型改为工单管理")
        field.press("Enter")
        expect(choices.get_by_role("button")).to_have_count(2, timeout=1400)
        expect(cards.filter(has_text="人工类型")).to_have_count(0)
        choices.get_by_role("button").filter(has_text="南区").click()
        expect(cards.filter(has_text="工单管理")).to_have_count(1)
        expect(cards.filter(has_text="工单管理")).to_contain_text("南区")
        button(draft, "撤销上一步").click()
        expect(cards.filter(has_text="人工类型")).to_have_count(0)
        fits(page)


def test_draft_comparison_counts_effective_edits_not_history_or_load(logged_page):
    page = logged_page(width=320)
    draft, start, _ = _scan_personal_draft(page)
    chat = draft.get_by_role("region", name="对话调整")
    field = chat.get_by_label("对话调整草稿")
    for cmd in [
        "把南区客服改名为甲组",
        "把甲组改名为售后中心",
        "把售后中心的类型改为工单管理",
    ]:
        field.fill(cmd)
        field.press("Enter")
        expect(field).to_have_value("")
    expect(chat).to_contain_text("2 项调整", timeout=1200)
    expect(draft.locator("[data-difference]")).to_have_count(2)
    button(draft, "北区").click()
    expect(chat).to_contain_text("0 项调整")
    button(draft, "查看全部调整").click()
    expect(chat).to_contain_text("2 项调整")
    button(draft, "保存个人草稿").click()
    expect(draft).to_contain_text("已保存 · v1")
    start.click()
    expect(draft).to_contain_text("已有个人草稿 · v1")
    button(draft, "载入已存草稿").click()
    expect(chat).to_contain_text("2 项调整")
    expect(draft.get_by_role("region", name="调整对照")).not_to_contain_text("甲组")
    button(draft, "恢复扫描结果").click()
    expect(chat).to_contain_text("0 项调整")
    fits(page)


def test_draft_unsubmitted_change_survives_until_applied_or_cleared(logged_page):
    page = logged_page(width=320)
    draft, start, _ = _scan_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    field.fill("把南区客服改名为售后中心")
    field.press("Enter")
    expect(field).to_have_value("")
    field.fill("把售后中心的类型改为工单管理")
    controls = [
        button(draft, "北区"),
        button(draft, "撤销上一步"),
        button(draft, "恢复扫描结果"),
        button(draft, "改类型"),
        start,
        page.get_by_label("模拟授权范围"),
    ]
    for control in controls:
        expect(control).to_be_disabled(timeout=1200)
    expect(field).to_have_value("把售后中心的类型改为工单管理")
    field.press("Enter")
    expect(draft.locator("[data-difference]")).to_have_count(2)
    for control in controls:
        expect(control).to_be_enabled()
    field.fill("把客服改名为联络中心")
    field.press("Enter")
    choices = draft.get_by_role("group", name="选择要调整的对象")
    expect(choices).to_be_visible()
    button(draft, "北区").click()
    expect(choices).to_have_count(0)
    expect(field).to_have_value("")
    field.fill("待确认内容")
    expect(start).to_be_disabled()
    field.fill("")
    expect(start).to_be_enabled()
    expect(button(draft, "查看全部调整")).to_be_enabled()
    fits(page)


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_platform_live_effect_next_to_conversation(logged_page, width):
    page = logged_page(width=width)
    draft, _, _ = _scan_personal_draft(page)
    button(draft, "南区").click()
    field = draft.get_by_label("对话调整草稿")
    live = draft.get_by_role("region", name="即时预览")
    expect(live).to_have_count(0)
    field.fill("把客服改名为售后中心")
    field.press("Enter")
    expect(live).to_be_in_viewport(ratio=0.9, timeout=1500)
    expect(field).to_be_in_viewport()
    for label in ["南区", "售后中心", "智能质检", "未保存"]:
        expect(live).to_contain_text(label)
    field.fill("把售后中心的类型改为工单管理")
    button(draft, "应用调整").click()
    expect(live).to_contain_text("工单管理")
    expect(live).to_contain_text("智能客服")
    field.fill("取消售后中心和质检的关联")
    field.press("Enter")
    expect(live).to_contain_text("已移除")
    expect(live).to_contain_text("智能质检")
    expect(draft.locator("[data-relation]")).to_have_count(0)
    jump = button(live, "查看系统卡片")
    assert jump.bounding_box()["height"] >= 44
    jump.press("Enter")
    focused = draft.locator("[data-application]:focus")
    expect(focused).to_be_in_viewport()
    expect(focused).to_contain_text("南区")
    button(draft, "撤销上一步").click()
    expect(live).not_to_contain_text("已移除")
    expect(live).to_contain_text("智能质检")
    button(draft, "北区").click()
    expect(live).to_have_count(0)
    button(draft, "南区").click()
    button(draft, "保存个人草稿").click()
    expect(live).to_contain_text("已保存 · v1")
    button(draft, "恢复扫描结果").click()
    expect(live).to_have_count(0)
    fits(page)


def _rescan_with_new_revision(page, monkeypatch):
    from dataclasses import replace

    from fdg import capabilities

    draft, start, _ = _scan_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    for text in ["把南区客服改名为回访组", "取消回访组和南区质检的关联"]:
        field.fill(text)
        field.press("Enter")
        expect(field).to_have_value("")
    button(draft, "保存个人草稿").click()
    expect(draft).to_contain_text("已保存 · v1")
    pages = capabilities._directory_pages
    monkeypatch.setattr(
        capabilities,
        "_directory_pages",
        lambda *args: tuple(replace(p, revision="sim-2") for p in pages(*args)),
    )
    start.click()
    expect(draft).to_contain_text("旧草稿未载入")
    expect(draft).not_to_contain_text("回访组")
    return draft


@pytest.mark.parametrize("width", [1440, 320])
def test_directory_review_after_revision_needs_explicit_adoption_and_save(
    logged_page, monkeypatch, width
):
    page = logged_page(width=width)
    draft = _rescan_with_new_revision(page, monkeypatch)
    review = button(draft, "查看旧版调整")
    expect(review).to_be_enabled(timeout=1200)
    preview = draft.get_by_role("region", name="旧版调整核对")
    button(draft, "北区").click()
    expect(review).to_be_disabled()
    button(draft, "全部实例").click()
    review.click()
    expect(preview.locator("[data-proposal]")).to_have_count(2)
    expect(preview).to_contain_text("隔离 0 条")
    expect(preview).to_contain_text("拟移除候选关联")
    expect(preview).not_to_contain_text("已从草稿移除")
    expect(preview).to_contain_text("回访组")
    expect(draft.locator("[data-relation]")).to_have_count(2)
    expect(draft.locator("[data-application]").filter(has_text="回访组")).to_have_count(
        0
    )
    expect(button(draft, "保存个人草稿")).to_be_disabled()
    fits(page)
    adopt = button(preview, "采用可复核调整")
    adopt.press("Enter")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    expect(draft.get_by_role("region", name="调整对照")).to_contain_text("回访组")
    expect(draft).to_contain_text("调整未保存")
    button(draft, "撤销上一步").click()
    expect(draft.locator("[data-relation]")).to_have_count(2)
    review.click()
    adopt.click()
    button(draft, "保存个人草稿").click()
    button(draft, "确认覆盖旧版").click()
    expect(draft).to_contain_text("已保存 · v2")
    expect(review).to_have_count(0)
    page.reload()
    expect(draft).to_have_count(0)
    page.get_by_label("模拟授权范围").select_option("shared")
    button(page, "模拟授权并发现系统").click()
    expect(draft).to_contain_text("已有个人草稿 · v2")
    expect(draft).not_to_contain_text("回访组")
    button(draft, "载入已存草稿").click()
    expect(draft.locator("[data-application]").filter(has_text="回访组")).to_have_count(
        1
    )
    expect(draft.locator("[data-relation]")).to_have_count(1)
    fits(page)


@pytest.mark.parametrize("failure", ["drift", "revoked", "blocked"])
def test_directory_review_rechecks_proposal_on_adoption(
    logged_page, monkeypatch, failure
):
    page = logged_page(width=390)
    draft = _rescan_with_new_revision(page, monkeypatch)
    review = button(draft, "查看旧版调整")
    expect(review).to_be_enabled(timeout=1200)
    preview = draft.get_by_role("region", name="旧版调整核对")
    if failure != "blocked":
        review.click()
        expect(preview).to_contain_text("回访组")
    calls = []

    def intercept(route):
        calls.append(route.request.method)
        if failure == "revoked":
            route.fulfill(status=403, json={"detail": "模拟目录授权已撤回"})
            return
        result = route.fetch().json()
        if failure == "blocked":
            result.update(patch={"systems": [], "removed": []}, blocked=2)
        else:
            result["patch"]["systems"][0]["name"] = "另一份调整"
        route.fulfill(json=result)

    page.route("**/discovery/drafts/review", intercept, times=1)
    if failure == "blocked":
        review.click()
        expect(preview).to_contain_text("隔离 2 条")
        expect(button(preview, "采用可复核调整")).to_have_count(0)
    else:
        button(preview, "采用可复核调整").click()
        expect(preview).to_have_count(0)
        if failure == "revoked":
            expect(draft).to_have_count(0)
            expect(page.get_by_role("main")).to_contain_text("模拟目录授权已撤回")
        else:
            expect(draft.get_by_role("alert")).to_contain_text("重新扫描")
            expect(draft.locator("[data-relation]")).to_have_count(2)
    assert calls == ["POST"]
    expect(page.get_by_role("main")).not_to_contain_text("另一份调整")
    fits(page)


@pytest.mark.parametrize("width", [320, 1440])
@pytest.mark.parametrize(
    "scenario", ["empty", "interleaved", "load", "failure", "saved"]
)
def test_partitioned_draft_changes_stay_visible_and_reversible(
    logged_page, width, scenario
):
    from tests.browser.test_workbench_browser import exercise_partitioned_draft

    page = logged_page(width=width)
    draft, start, _ = _scan_personal_draft(page)
    exercise_partitioned_draft(
        page, draft, start, scenario, "已移除与智能质检的候选关联"
    )
