"""A pre-upgrade composite must be reviewed and re-extracted before reuse."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save
from tests.browser.test_workflow_binding import _post

DEST = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def capture(page, width, stage):
    fits(page)
    DEST.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=DEST / f"round15-plugin-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_reextract_old_tool_then_reopen_duplicate_batch_without_inventing_a_receipt(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    old = _post(
        page,
        fdg_url,
        "/tools",
        {"name": "合成时点核查", "dependencies": ["turns", "receipts", "alignment"]},
    )["id"]
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE cap_registry SET manifest=json_remove(manifest,'$.bindings') WHERE tenant='jc' AND id=?",
                (old,),
            ).rowcount
            == 1
        )
    go(page, fdg_url, "connections/tools", "发现工具")
    row = (
        page.get_by_role("row").filter(has_text="合成时点核查").filter(has_text="1.0.0")
    )
    expect(row).to_contain_text("待重新提取", timeout=1600)
    expect(row).not_to_contain_text("快照演练可用")
    row.get_by_role("button", name="重新提取", exact=True).click()
    form = page.locator(".cap-library details form")
    expect(form.locator("[name=name]")).to_have_value("合成时点核查")
    expect(form.locator("[name=toolRevision]")).to_have_value("")
    capture(page, width, "blocked")
    form.locator("[name=toolRevision]").fill("1.0.1")
    for i, key in enumerate(["turns", "receipts", "alignment"]):
        form.locator(f"[name=step{i}]").select_option(key)
    expect(form.locator("[data-reviewed-sources]")).to_contain_text(
        "booking", timeout=1200
    )
    expect(form.locator("[data-reviewed-sources]")).to_contain_text("service")
    capture(page, width, "chosen")
    with page.expect_response("**/api/capabilities/tools") as response:
        button(page, "保存组合工具").click()
    assert response.value.ok, response.value.text()
    assert len(response.value.request.post_data_json["expected_bindings"]) == 3
    current = response.value.json()["id"]
    assert current != old
    expect(row).to_contain_text("待重新提取")
    expect(page.get_by_role("row").filter(has_text="1.0.1")).to_contain_text(
        "快照演练可用"
    )
    batches = []
    for repeat in (False, True):
        go(page, fdg_url, "connections", "数据接入与工具")
        button(page, "填入示例").click()
        button(page, "探测字段").click()
        with page.expect_response("**/api/capabilities/imports/commit") as response:
            save(page)
        snapshot = response.value.json()
        assert snapshot["duplicate"] is repeat and snapshot["stats"]["requests"] == 3
        batches.append(snapshot["id"])
        page.locator("[name=selected]").select_option(label="预约 · A-1003")
        expect(page.locator("[data-node=request]")).to_contain_text("A-1003")
        page.reload()
        expect(page.locator("[data-node=request]")).to_contain_text("A-1003")
        tools = page.locator("[name=tool]")
        expect(tools).to_have_value(current)
        expect(tools.locator(f"option[value='{old}']")).to_have_count(0)
        with page.expect_response(f"**/tools/{current}/invoke") as receipt:
            button(page, "读取证据").click()
        result = receipt.value.json()
        assert result["recording"] == "missing" and result["external_calls"] == 0
        assert (
            result["output"]["status_at_reply"] == "UNKNOWN"
            and result["output"]["false_claim"] is None
        )
        expect(page.locator("#cap-receipt")).to_contain_text("缺少录制")
    assert len(set(batches)) == 1
    capture(page, width, "missing")
    page.locator("[name=selected]").select_option(label="预约 · A-1001")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    with page.expect_response(f"**/tools/{current}/invoke") as receipt:
        button(page, "读取证据").click()
    assert receipt.value.json()["output"]["status_at_reply"] == "PENDING"
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    capture(page, width, "pending")
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cap_links WHERE tenant='jc' AND batch=?",
                (batches[0],),
            ).fetchone()[0]
            == 3
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='snapshot.import'"
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='tool.invoke' AND resource=?",
                (old,),
            ).fetchone()[0]
            == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='tool.invoke' AND resource=?",
                (current,),
            ).fetchone()[0]
            == 3
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_composite_rebinding_after_selection_requires_an_explicit_reload(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    go(page, fdg_url, "connections/tools", "发现工具")
    page.get_by_text("提取为组合工具", exact=True).click()
    expect(page.locator("[data-reviewed-sources]")).to_contain_text("booking")
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE targets SET config=json_set(config,'$.source','changed-after-selection') WHERE tenant='jc' AND id='booking'"
            ).rowcount
            == 1
        )
    with page.expect_response("**/api/capabilities/tools") as failed:
        button(page, "保存组合工具").click()
    assert failed.value.status == 409
    expect(page.locator("[data-cap-errors]")).to_contain_text("刷新后重新核对")
    capture(page, width, "changed")
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cap_registry WHERE origin='subflow' AND tenant='jc'"
            ).fetchone()[0]
            == 0
        )
    page.reload()
    page.get_by_text("提取为组合工具", exact=True).click()
    expect(page.locator("[data-reviewed-sources]")).to_contain_text("booking")
    button(page, "保存组合工具").click()
    expect(page.get_by_role("row").filter(has_text="答复时点核验")).to_contain_text(
        "快照演练可用"
    )
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.extract' AND tenant='jc'"
            ).fetchone()[0]
            == 1
        )
