"""Recovery requires a new human draft, explicit intent and a verified re-read."""

import json
import pytest
from playwright.sync_api import expect
from fdg.core import connect

OBSERVE_MODEL_SESSION = True


def button(area, name):
    return area.get_by_role("button", name=name, exact=True)


def arrange(page, tmp_path):
    page.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    area = page.get_by_role("region", name="企业与业务系统")
    area.get_by_label("模拟授权范围").select_option("shared")
    scan = button(area, "模拟授权并发现系统")
    scan.click()
    draft = area.get_by_role("region", name="模拟平台模型草稿")
    field = draft.get_by_label("对话调整草稿")
    field.fill("把南区客服改名为售后组")
    field.press("Enter")
    save = button(draft, "保存个人草稿")
    save.click()
    expect(draft).to_contain_text("已保存 · v1")
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        row = db.execute("SELECT patch FROM cap_directory_drafts").fetchone()
        damaged = json.loads(row["patch"])
        assert damaged["systems"][0]["instance_id"] == "south"
        damaged["systems"][0]["instance_id"] = "north"
        db.execute("UPDATE cap_directory_drafts SET patch=?", (json.dumps(damaged),))
    scan.click()
    expect(draft).to_contain_text("无法核对个人草稿")
    expect(draft).not_to_contain_text("售后组")
    expect(save).to_be_disabled()
    expect(button(draft, "载入已存草稿")).to_be_disabled()
    return draft, field, scan, save, path, row["patch"]


@pytest.mark.parametrize("width", [320, 1440])
def test_rebuild_personal_draft_requires_visible_changes_and_confirmation(
    logged_page, tmp_path, width
):
    page = logged_page(width=width)
    draft, field, scan, save, path, _ = arrange(page, tmp_path)
    rebuild = button(draft, "用当前调整重建")
    confirm = button(draft, "确认重建草稿")
    expect(rebuild).to_be_visible(timeout=1800)
    expect(rebuild).to_be_disabled()
    writes = []
    page.on(
        "request",
        lambda q: (
            writes.append(q.post_data_json)
            if q.url.endswith("/discovery/drafts")
            else None
        ),
    )
    button(draft, "南区").click()
    field.fill("把南区客服改名为服务中心")
    field.press("Enter")
    expect(draft.get_by_role("region", name="即时预览")).to_contain_text("服务中心")
    expect(rebuild).to_be_disabled()
    button(draft, "全部实例").click()
    expect(rebuild).to_be_enabled()
    expect(save).to_be_disabled()
    rebuild.press("Enter")
    expect(confirm).to_be_visible()
    button(draft, "取消").click()
    expect(confirm).to_be_hidden()
    rebuild.click()
    field.fill("取消服务中心和质检的关联")
    expect(confirm).to_be_hidden()
    expect(rebuild).to_be_disabled()
    field.press("Enter")
    expect(draft.locator("[data-relation]")).to_have_count(1)
    rebuild.click()
    button(draft, "北区").click()
    expect(confirm).to_be_hidden()
    button(draft, "全部实例").click()
    rebuild.click()
    assert confirm.bounding_box()["height"] >= 44
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    assert not writes
    with page.expect_response("**/discovery/drafts") as response:
        confirm.press("Enter")
    assert response.value.ok
    expect(draft).to_contain_text("已保存 · v2")
    expect(rebuild).to_be_hidden()
    assert (
        len(writes) == 1
        and writes[0]["repair_unverified"] is True
        and writes[0]["base_revision"] == 1
    )
    assert writes[0]["patch"]["systems"][0]["instance_id"] == "south"
    assert "售后组" not in str(writes)
    field.fill("把服务中心的类型改为工单管理")
    field.press("Enter")
    save.click()
    expect(draft).to_contain_text("已保存 · v3")
    assert len(writes) == 2 and "repair_unverified" not in writes[1]
    page.reload()
    page.get_by_label("模拟授权范围").select_option("shared")
    scan.click()
    button(draft, "载入已存草稿").click()
    expect(draft).to_contain_text("已保存 · v3")
    expect(draft.locator("[data-relation]")).to_contain_text("北区")
    expect(draft.get_by_role("region", name="即时预览")).to_contain_text(
        "南区 · 服务中心"
    )
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 3
        )


def test_rebuild_personal_draft_preserves_recovered_version_and_local_changes(
    logged_page, tmp_path
):
    page = logged_page(width=390)
    draft, field, _, _, path, original = arrange(page, tmp_path)
    field.fill("把南区客服改名为服务中心")
    field.press("Enter")
    rebuild = button(draft, "用当前调整重建")
    expect(rebuild).to_be_visible(timeout=1800)
    rebuild.click()
    with connect(path, write=True) as db:
        db.execute("UPDATE cap_directory_drafts SET patch=?", (original,))
    button(draft, "确认重建草稿").click()
    expect(draft).to_contain_text("保存结果未核对")
    expect(draft).not_to_contain_text("已保存 · v2")
    expect(draft.get_by_role("region", name="即时预览")).to_contain_text("服务中心")
    with connect(path) as db:
        assert (
            db.execute("SELECT patch FROM cap_directory_drafts").fetchone()[0]
            == original
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 1
        )


def test_rebuild_personal_draft_waits_for_verified_readback_before_reporting_success(
    logged_page, tmp_path
):
    page = logged_page(width=390)
    draft, field, _, _, path, _ = arrange(page, tmp_path)
    field.fill("把南区客服改名为服务中心")
    field.press("Enter")
    repair = button(draft, "用当前调整重建")
    confirm = button(draft, "确认重建草稿")
    responses = []

    def interrupt_read(route):
        responses.append(503)
        route.fulfill(status=503, json={"detail": "合成回读中断"})

    repair.click()
    page.route("**/discovery/preview", interrupt_read, times=1)
    with page.expect_response("**/discovery/drafts") as write:
        confirm.click()
    assert write.value.status == 200
    expect(draft).to_contain_text("保存结果未核对")
    assert responses == [503]
    expect(draft).not_to_contain_text("已保存 · v2")
    expect(draft).to_contain_text("保存结果待核对", timeout=1500)
    expect(draft).not_to_contain_text("调整未保存")
    for scope in ("南区", "全部实例"):
        button(draft, scope).click()
        expect(draft).to_contain_text("保存结果待核对")
        expect(draft).to_contain_text("保存结果未核对")
        expect(draft).not_to_contain_text("调整未保存")
    repair.click()
    confirm.click()
    expect(draft).to_contain_text("已保存 · v2")
    with connect(path) as db:
        assert (
            db.execute("SELECT revision FROM cap_directory_drafts").fetchone()[0] == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 2
        )


@pytest.mark.parametrize(
    "stage", ["scan", "samples", "restore", "save", "inspect", "adopt"]
)
def test_model_result_requires_current_reader_at_delivery(
    logged_page, tmp_path, monkeypatch, stage
):
    from tests.browser.test_workbench_browser import (
        native_personal_draft,
        native_previous_draft,
    )

    page = logged_page(width=390)
    endpoint = "**/discovery/preview"
    if stage in ("adopt", "inspect"):
        area, draft, scan, save, load, inspect, proposal, _ = native_previous_draft(
            page, monkeypatch
        )
        trigger = inspect
        if stage == "adopt":
            inspect.click()
            expect(proposal).to_contain_text("售后中心")
            trigger = button(proposal, "采用可复核调整")
        endpoint = "**/discovery/drafts/review"
    else:
        area, draft, scan, save, load = native_personal_draft(page)
        trigger = scan
        if stage == "samples":
            trigger = button(area, "生成模型草稿")
            endpoint = "**/capabilities/discovery"
        elif stage in ("restore", "save"):
            field = draft.get_by_label("对话调整草稿")
            field.fill("把南区客服改名为回访中心")
            field.press("Enter")
            expect(draft).to_contain_text("回访中心")
            trigger = save
            if stage == "restore":
                save.click()
                expect(draft).to_contain_text("已保存 · v1")
                scan.click()
                expect(load).to_be_enabled()
                trigger = load
    path = tmp_path / "browser.sqlite3"
    received = []

    def deliver_after_change(route):
        reply = route.fetch()
        assert reply.status == 200
        with connect(path, write=True) as db:
            if stage == "save":
                assert (
                    db.execute(
                        "UPDATE memberships SET role='fde_summary' WHERE tenant='jc' AND user_id='fde'"
                    ).rowcount
                    == 1
                )
            else:
                assert (
                    db.execute("UPDATE tenants SET mode='io' WHERE id='jc'").rowcount
                    == 1
                )
        received.append(reply.status)
        route.fulfill(response=reply)

    page.route(endpoint, deliver_after_change, times=1)
    with page.expect_response(endpoint) as reply:
        trigger.press("Enter")
    assert received == [200] and reply.value.ok
    if stage == "save":
        expect(page.get_by_label("账号", exact=True)).to_be_visible(timeout=2200)
    else:
        retry = button(page, "重新核对工作区")
        expect(retry).to_be_visible(timeout=2200)
        expect(retry).to_be_focused()
        assert retry.bounding_box()["height"] >= 44
    expect(draft).to_have_count(0)
    expect(page.get_by_role("region", name="只读模型草稿")).to_have_count(0)
    for text in ("回访中心", "已保存 · v1", "售后中心"):
        expect(page.locator("body")).not_to_contain_text(text)
    assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
    with connect(path) as db:
        assert db.execute(
            "SELECT count(*) FROM events WHERE action='cap.draft.save'"
        ).fetchone()[0] == (0 if stage in ("scan", "samples") else 1)
    if stage == "restore":
        retry.press("Enter")
        target = area.get_by_text("booking", exact=True).locator("../..")
        expect(target).to_contain_text("输入输出")
        expect(target).not_to_contain_text("全轨迹")
        expect(scan).to_have_count(0)
        expect(draft).to_have_count(0)
        expect(page.locator("body")).not_to_contain_text("回访中心")
        with connect(path, write=True) as db:
            db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
        page.reload()
        expect(target).to_contain_text("全轨迹")
        expect(button(area, "模拟授权并发现系统")).to_be_enabled()
        area.get_by_label("模拟授权范围").select_option("shared")
        scan.click()
        expect(load).to_be_enabled()
        expect(draft).not_to_contain_text("回访中心")
        load.click()
        expect(draft).to_contain_text("回访中心")
        expect(draft).to_contain_text("已保存 · v1")


@pytest.mark.parametrize("fault", ["unavailable", "changed_view"])
def test_model_save_rechecks_workspace_without_repeating_write(
    logged_page, tmp_path, fault
):
    from tests.browser.test_workbench_browser import native_personal_draft

    page = logged_page(width=320)
    _, draft, _, save, _ = native_personal_draft(page)
    field = draft.get_by_label("对话调整草稿")
    field.fill("把南区客服改名为回访中心")
    field.press("Enter")
    calls = []

    def check(route):
        calls.append(fault)
        if fault == "unavailable":
            route.fulfill(status=503, json={"detail": "工作区暂不可用"})
        else:
            route.fulfill(status=200, headers={"X-FDG-View": "another-view"}, json={})

    page.route("**/api/session", check, times=1 if fault == "unavailable" else 2)
    with page.expect_response("**/discovery/preview") as response:
        save.press("Enter")
    assert response.value.ok
    if fault == "unavailable":
        expect(draft).to_contain_text("保存结果待核对", timeout=2200)
        expect(draft).not_to_contain_text("已保存 · v1")
        expect(draft.get_by_role("region", name="即时预览")).to_contain_text("回访中心")
        assert calls == [fault]
        save.press("Enter")
        expect(draft).to_contain_text("已保存 · v1")
    else:
        expect(button(page, "重新核对工作区")).to_be_visible(timeout=2200)
        expect(draft).to_have_count(0)
        assert calls == [fault, fault]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute("SELECT revision FROM cap_directory_drafts").fetchone()[0] == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("rebuild", [False, True])
def test_model_keeps_directory_until_write_and_its_readback_finish(
    logged_page, tmp_path, rebuild
):
    from tests.browser.test_workbench_browser import native_personal_draft

    page = logged_page(width=390)
    if rebuild:
        draft, field, scan, _, path, _ = arrange(page, tmp_path)
    else:
        _, draft, scan, _, _ = native_personal_draft(page)
        field = draft.get_by_label("对话调整草稿")
        path = tmp_path / "browser.sqlite3"
    field.fill("把南区客服改名为服务中心")
    field.press("Enter")
    expect(draft).to_contain_text("服务中心")
    if rebuild:
        button(draft, "用当前调整重建").press("Enter")
    action = button(draft, "确认重建草稿" if rebuild else "保存个人草稿")
    scope = page.get_by_label("模拟授权范围")
    notice = page.get_by_role("status").filter(has_text="核对结束后可重新扫描")
    paths = ("**/discovery/drafts", "**/discovery/preview", "**/api/session")
    held = []
    revision = 2 if rebuild else 1

    def pause(route):
        held.append(route)
        page.locator("html").evaluate(
            "(el, count) => el.dataset.held = count", str(len(held))
        )

    for endpoint in paths:
        page.route(endpoint, pause, times=1)
    action.press("Enter")
    for number, endpoint in enumerate(paths, 1):
        expect(page.locator("html")).to_have_attribute("data-held", str(number))
        route = held[-1]
        try:
            assert route.request.url.endswith(endpoint[2:])
            expect(scan).to_be_disabled(timeout=1200)
            expect(scope).to_be_disabled(timeout=1200)
            expect(notice).to_be_visible()
            expect(draft).not_to_contain_text(f"已保存 · v{revision}")
            expect(draft).to_contain_text("服务中心")
            assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        finally:
            route.continue_()
    expect(draft).to_contain_text(f"已保存 · v{revision}")
    expect(notice).to_be_hidden()
    expect(scope).to_be_enabled()
    expect(scan).to_be_enabled()
    scan.press("Enter")
    load = button(draft, "载入已存草稿")
    expect(load).to_be_enabled()
    expect(draft).not_to_contain_text("服务中心")
    load.press("Enter")
    expect(draft).to_contain_text("服务中心")
    with connect(path) as db:
        assert (
            db.execute("SELECT revision FROM cap_directory_drafts").fetchone()[0]
            == revision
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='cap.draft.save'"
            ).fetchone()[0]
            == revision
        )


def test_model_keyboard_rescan_restores_focus_without_stealing_it(logged_page):
    from tests.browser.test_workbench_browser import native_personal_draft

    page = logged_page(width=390)
    area, draft, scan, _, _ = native_personal_draft(page)
    scope = area.get_by_label("模拟授权范围")
    with page.expect_response("**/discovery/preview"):
        scan.press("Enter")
    expect(draft).to_contain_text("4 套系统")
    expect(scan).to_be_focused(timeout=1200)
    page.keyboard.press("Tab")
    expect(button(draft, "全部实例")).to_be_focused()
    paused = []

    def pause(route):
        paused.append(route)
        page.locator("html").evaluate("el => el.dataset.waiting='yes'")

    page.route("**/discovery/preview", pause, times=1)
    scan.press("Enter")
    expect(page.locator("html")).to_have_attribute("data-waiting", "yes")
    scope.focus()
    paused.pop().continue_()
    expect(draft).to_contain_text("4 套系统")
    expect(scope).to_be_focused()
