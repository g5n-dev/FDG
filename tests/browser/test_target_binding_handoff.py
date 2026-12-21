"""Follow a real, synthetic source into imports and reply-time evidence."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
BIND = "**/api/capabilities/targets"
CHECK = "**/api/targets/receipt"
NAME = "分店同名业务来源"


def record(page, stage, width, **evidence):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    path = OUT / f"round21-target-{MODE}-{stage}-{width}"
    page.screenshot(
        path=path.with_suffix(".png"), full_page=True, animations="disabled"
    )
    path.with_suffix(".json").write_text(
        json.dumps(evidence, ensure_ascii=False, indent=2)
    )


def fill(page):
    page.get_by_label("新实例名称").fill(NAME)
    page.get_by_label("接入类型").select_option("business")


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_target_registration_only_rereads_same_source_after_reload(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "connections/tools", "目标实例")
    fill(admin)
    writes, reads = [], []

    def lose(route):
        result = route.fetch()
        assert result.ok
        writes.append(result.json()["id"])
        route.fulfill(status=503, json={"detail": "模拟已写入但未收到结果"})

    def unavailable(route):
        reads.append(503)
        route.fulfill(status=503, json={"detail": "模拟回查中断"})

    admin.route(BIND, lose)
    admin.route(CHECK, unavailable, times=1)
    submit = button(admin, "绑定本地文件来源")
    with admin.expect_response(BIND):
        submit.click()
    expect(admin.get_by_role("alert").filter(has_text="未")).to_be_visible()
    if submit.is_visible() and submit.is_enabled():
        with admin.expect_response(BIND):
            submit.click()
    with connect(tmp_path / "browser.sqlite3") as db:
        ids = [
            x[0]
            for x in db.execute(
                "SELECT id FROM targets WHERE tenant='jc' AND name=?", (NAME,)
            )
        ]
    assert ids == writes and len(ids) == 1
    check = button(admin, "核对绑定结果")
    with admin.expect_response(CHECK) as failed:
        check.click()
    assert failed.value.status == 503
    expect(check).to_be_enabled()
    expect(admin.get_by_label("新实例名称")).to_be_disabled()
    admin.reload()
    with admin.expect_response(CHECK) as lookup:
        check.click()
    receipt = lookup.value.json()
    assert receipt["status"] == "recorded" and receipt["id"] == ids[0]
    expect(submit).to_be_enabled()
    expect(admin.get_by_text(ids[0], exact=True)).to_be_visible()
    assert writes == ids and reads == [503]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND resource=? AND action='target.bind'",
                (ids[0],),
            ).fetchone()[0]
            == 1
        )
    record(
        admin,
        "lost",
        width,
        writes=writes,
        reads=reads + [lookup.value.status],
        receipt=receipt,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_same_named_targets_remain_distinct_through_import_and_graph(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "connections/tools", "目标实例")
    ids = []
    for _ in range(2):
        fill(admin)
        with admin.expect_response(BIND) as response:
            button(admin, "绑定本地文件来源").click()
        ids.append(response.value.json()["id"])
        expect(admin.get_by_text(ids[-1], exact=True)).to_be_visible()
    assert ids[0] != ids[1]
    fde = logged_page(width=width)
    go(fde, fdg_url, "connections", "数据接入与工具")
    picker = fde.locator("#cap-source [name=target]")
    labels = picker.locator("option", has_text=NAME).all_text_contents()
    assert len(set(labels)) == 2 and all(any(i in s for s in labels) for i in ids), (
        labels
    )
    picker.select_option(label=next(s for s in labels if ids[1] in s))
    expect(fde.locator("[data-source-id]")).to_contain_text(ids[1])
    button(fde, "填入示例").click()
    source = fde.get_by_label("数据内容")
    rows = json.loads(source.input_value())
    for row in rows:
        row.update(target_instance_id=ids[1], environment="test")
    source.fill(json.dumps(rows, ensure_ascii=False))
    with fde.expect_response("**/imports/preview") as preview:
        button(fde, "探测字段").click()
    assert preview.value.request.post_data_json["target"] == ids[1]
    expect(fde.locator("#cap-preview")).to_contain_text("1 条误报")
    record(fde, "preview", width, labels=labels, selected=picker.input_value())
    with fde.expect_response("**/imports/commit") as committed:
        save(fde)
    batch = committed.value.json()
    assert batch["stats"]["requests"] == 3 and batch["stats"]["false_claims"] == 1
    for _ in range(2):
        fde.locator("[name=selected]").select_option(label="预约 · A-1001")
        expect(fde.locator("[data-graph-scope]")).to_contain_text(ids[1])
        expect(fde.locator("[data-node=receipt]")).to_contain_text("待确认")
        if not _:
            fde.reload()
    with connect(tmp_path / "browser.sqlite3") as db:
        saved = db.execute(
            """SELECT b.target,s.meta ->> '$.target_id',s.meta ->> '$.environment',s.revision
            FROM cap_imports b JOIN cap_links l ON b.id=l.batch AND b.tenant=l.tenant
            JOIN samples s ON s.id=l.sample AND s.tenant=l.tenant
            WHERE b.tenant='jc' AND b.id=? AND l.request_id='A-1001'""",
            (batch["id"],),
        ).fetchone()
        assert tuple(saved) == (ids[1], ids[1], "test", 1)
    record(
        fde,
        "graph",
        width,
        tenant="jc",
        ids=ids,
        target=ids[1],
        request="A-1001",
        batch=batch["id"],
        stats=batch["stats"],
        saved=list(saved),
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_target_missing_before_write_requires_explicit_same_operation_retry(
    logged_page, fdg_url, width
):
    admin = logged_page("admin", width=width)
    if MODE == "next":
        admin.locator("#newTarget").click()
        admin.get_by_label("系统名称").fill(NAME)
        admin.get_by_label("系统类型").select_option("business")
        submit = button(admin, "确认绑定")
    else:
        go(admin, fdg_url, "connections/tools", "目标实例")
        fill(admin)
        submit = button(admin, "绑定本地文件来源")
    writes = []

    def offline(route):
        writes.append(route.request.post_data_json)
        if len(writes) == 1:
            route.abort("failed")
        else:
            route.continue_()

    admin.route(BIND, offline)
    submit.click()
    check = button(admin, "核对绑定结果")
    expect(check).to_be_enabled(timeout=2500)
    with admin.expect_response(CHECK) as checked:
        check.click()
    assert checked.value.json()["status"] == "missing"
    assert len(writes) == 1
    with admin.expect_response(BIND) as saved:
        button(admin, "按原申请重试").click()
    receipt = saved.value.json()
    ident = receipt["id"]
    assert (
        len(writes) == 2
        and writes[0] == writes[1]
        and writes[1]["operation_id"] == receipt["operation_id"]
    )
    expect(admin.get_by_text(ident, exact=True)).to_be_visible()
    admin.reload()
    expect(admin.get_by_text(ident, exact=True)).to_be_visible()
    record(
        admin,
        "retry",
        width,
        missing=checked.value.json(),
        writes=writes,
        receipt=receipt,
    )
