"""A lost re-extraction response must not redirect the operator to an unrelated tool."""

import json
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_workflow_binding import _post
from tests.browser.test_graph_recovery_handoff import start
from tests.browser.test_plugin_migration_handoff import MODE, DEST
from tests.test_plugin_reopen_closure import JOB, legacy


@pytest.mark.parametrize("width", [390, 1440])
def test_reopen_migration_after_lost_reply_never_uses_first_available_tool(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    batch = start(page, fdg_url)
    sample = page.locator("[name=selected]").input_value()
    decoy = _post(page, fdg_url, "/tools", {**JOB, "revision": "1.0.3"})["id"]
    old = _post(page, fdg_url, "/tools", JOB)["id"]
    with connect(path, write=True) as db:
        legacy(db, old)
    go(page, fdg_url, "connections/tools", "发现工具")
    page.get_by_role("row").filter(has_text=JOB["name"]).filter(
        has_text="1.0.0"
    ).get_by_role("button", name="重新提取").click()
    button(page, "取消重新提取").click()
    expect(page.locator(".cap-library details")).not_to_have_attribute(
        "open", "", timeout=1400
    )
    page.get_by_role("row").filter(has_text=JOB["name"]).filter(
        has_text="1.0.0"
    ).get_by_role("button", name="重新提取").click()
    form = page.locator(".cap-library details form")
    form.locator("[name=name]").fill("修复后的组合")
    form.locator("[name=toolRevision]").fill("2.1.0")
    for i, key in enumerate(JOB["dependencies"]):
        form.locator(f"[name=step{i}]").select_option(key)
    saved = []

    def interrupt(route):
        reply = route.fetch()
        assert reply.ok
        saved.append(reply.json()["id"])
        route.fulfill(status=503, json={"detail": "合成丢回执"})

    page.route("**/api/capabilities/tools", interrupt, times=1)
    with page.expect_response("**/api/capabilities/tools") as result:
        button(page, "保存组合工具").click()
    assert result.value.status == 503 and len(saved) == 1
    page.close()
    page = logged_page(width=width)
    go(page, fdg_url, "connections/tools", "发现工具")
    note = page.locator("[data-migration]")
    expect(note).to_contain_text(old, timeout=1600)
    expect(note).to_contain_text(saved[0])
    expect(note).not_to_contain_text(decoy)
    assert result.value.request.post_data_json["replaces"] == old
    note.scroll_into_view_if_needed()
    fits(page)
    DEST.mkdir(exist_ok=True, parents=True)
    prefix = DEST / f"round24-migration-{MODE}-{width}"
    page.screenshot(path=prefix.with_suffix(".png"), animations="disabled")
    note.get_by_role("link", name="在图谱核对").click()
    page.locator("[name=batch]").select_option(batch["id"])
    button(page, "查找").click()
    page.locator("[name=selected]").select_option(sample)
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    tool = page.locator("[name=tool]")
    expect(tool).to_have_value(saved[0])
    page.reload()
    expect(tool).to_have_value(saved[0])
    with page.expect_response("**/tools/*/invoke") as checked:
        button(page, "读取证据").click()
    response = checked.value
    assert (
        response.url.endswith("/" + saved[0] + "/invoke")
        and response.request.post_data_json["sample_id"] == sample
    )
    assert (
        response.json()["external_calls"] == 0
        and response.json()["output"]["status_at_reply"] == "PENDING"
    )
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    _post(page, fdg_url, "/plugins/" + saved[0] + "/status", {"active": False})
    page.reload()
    expect(tool).to_have_value("")
    expect(page.locator("#cap-receipt")).to_be_empty()
    expect(tool.locator("option:checked")).to_contain_text("原工具已变化")
    tool.scroll_into_view_if_needed()
    fits(page)
    page.screenshot(
        path=DEST / f"round24-migration-{MODE}-disabled-{width}.png",
        animations="disabled",
    )
    _post(page, fdg_url, "/plugins/" + saved[0] + "/status", {"active": True})
    page.reload()
    expect(tool).to_have_value(saved[0])
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='tool.extract'"
            ).fetchone()[0]
            == 3
        )
        assert [
            r[0]
            for r in db.execute(
                "SELECT resource FROM events WHERE tenant='jc' AND action='tool.invoke'"
            )
        ] == saved
    prefix.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                batch=batch["id"],
                sample=sample,
                original=old,
                unrelated=decoy,
                replacement=saved[0],
                revision=response.json()["revision"],
                recording=response.json()["recording"],
                request="A-1001",
                state="PENDING",
                invocations=1,
                external_calls=0,
                disabled_fallback=False,
                restored=True,
            ),
            indent=2,
        )
        + "\n"
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_graph_reload_rechecks_selected_tool_instead_of_reverting_to_first(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    start(page, fdg_url)
    tool = page.locator("[name=tool]")
    tool.select_option("alignment")
    page.reload()
    expect(tool).to_have_value("alignment", timeout=1300)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE cap_registry SET revision='2.0.0' WHERE id='alignment' AND tenant='jc'"
        )
    page.reload()
    expect(tool).to_have_value("")
    expect(tool.locator("option:checked")).to_contain_text("原工具已变化")
    assert not page.locator("#cap-receipt").inner_text()
    tool.select_option("receipts")
    page.reload()
    expect(tool).to_have_value("receipts")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    fits(page)
