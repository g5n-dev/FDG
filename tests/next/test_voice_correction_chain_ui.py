"""Real contract, correction chain, independent evidence and scope changes."""

import json
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import EVIDENCE, screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import (
    INTENT,
    SINGLE,
    card,
    configure,
    contract_report,
    import_refund,
)
from tests.test_voice_correction_chain import CHAIN


@pytest.mark.parametrize("width", [390, 1440])
def test_corrected_refund_waits_for_separate_evidence_across_scope_changes(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    work_url, count = configure(page, board)
    import_refund(page, board, False)
    title = "连续两次更正退款订单号"
    raw = import_refund(
        page, board, True, tail=CHAIN.replace("C3003", "D4004"), title=title
    )
    original = contract_report(page, raw)
    with page.expect_response("**/flows/work?*") as loaded:
        page.goto(work_url)
    data = loaded.value.json()
    assert data["total"] == count + 2 and data["active_version"] == 1
    expect(card(page, SINGLE)).to_contain_text("已满足本地条件")
    item = card(page, title)
    actual = next(row for row in data["items"] if row["id"] == raw["id"])
    expect(item.locator("header .badge")).to_have_text(
        "待补充" if actual["result"]["status"] == "waiting" else "已满足本地条件"
    )
    screenshot(page, f"round16-voice-{actual['result']['status']}-{width}")
    assert actual["result"]["status"] == "waiting" and not actual.get("orders")
    expect(item).to_contain_text("更正")
    expect(item.get_by_role("textbox")).to_have_count(0)
    item.get_by_role("link", name="通话回放", exact=True).click()
    expect(page.get_by_text(raw["segments"][-1]["text"], exact=True)).to_be_visible()
    page.go_back()
    expect(page).to_have_url(work_url)
    expect(item).to_contain_text("更正")
    fits_screen(page)
    page.goto(board + "/flows/" + quote(INTENT))
    page.get_by_label("第 1 步字段来源").select_option("")
    page.get_by_label("第 1 步事实字段").fill("更正订单的回执")
    with page.expect_response("**/flows/publish") as active:
        button(page, "启用流程").click()
    assert active.value.ok
    page.get_by_role("link", name="跟踪处理", exact=True).click()
    item.get_by_label("登记 更正订单的回执").fill("RF-NEW-4004")
    with page.expect_response("**/flows/work/" + raw["id"]) as response:
        button(item, "登记并继续").click()
    assert (
        response.value.ok
        and response.value.request.post_data_json["active_version"] == 2
    )
    expect(item.locator("header .badge")).to_have_text("已满足本地条件")
    dbfile = tmp_path / "browser.sqlite3"
    statuses = []
    for mode in ("io", "full"):
        with connect(dbfile, write=True) as db:
            db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))
        with page.expect_response("**/flows/work?*") as result:
            page.reload()
        assert result.value.ok
        data = result.value.json()
        assert data["total"] == count + 2 and data["active_version"] == 2
        row = next(r for r in data["items"] if r["id"] == raw["id"])
        statuses.append(row["result"]["status"])
        expect(item.locator("header .badge")).to_have_text(
            "待补充" if mode == "io" else "已满足本地条件"
        )
        if mode == "io":
            assert "RF-NEW-4004" not in str(data)
            expect(item).not_to_contain_text("RF-NEW-4004")
        else:
            expect(item).to_contain_text("RF-NEW-4004")
        fits_screen(page)
        screenshot(page, f"round16-voice-{mode}-{width}")
    assert statuses == ["waiting", "verified"]
    assert contract_report(page, raw) == original
    with connect(dbfile) as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT tenant, project_id, contract_version, active_version, revision, value FROM voice_work WHERE call_id=?",
                (raw["id"],),
            )
        ] == [("jc", raw["project_id"], 1, 2, 0, "RF-NEW-4004")]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.work.record' AND resource=?",
                (raw["id"],),
            ).fetchone()[0]
            == 1
        )
    (EVIDENCE / f"round16-voice-flow-{width}.json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "project": raw["project_id"],
                "contract": 1,
                "call": raw["id"],
                "source": raw["external_id"],
                "original": raw["receipt"],
                "flow_1": actual["result"],
                "flow_2": {
                    "proof": "RF-NEW-4004",
                    "writes": 1,
                    "io_then_full": statuses,
                },
                "total": original["total"],
                "known": original["north_star"]["known"],
                "autonomous": original["north_star"]["numerator"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_cycle_authority_change_masks_scoring_on_refresh_then_restores(
    logged_page, fdg_url, tmp_path, width
):
    from fdg.main import create_app
    from tests.support import client_for
    from tests.test_voice_cycles import call, cycles, project
    from tests.test_voice_correction_chain import change_scope

    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as client:
        doc = project(client)
        call(client, doc, "ORIGINAL", False, receipt="RF-BASE")
        page = logged_page(width=width)
        page.goto(fdg_url + f"/#voice/{doc['project_id']}/1/cycles")
        action = "核验最新业务回执再回复"
        page.get_by_label("已实施的调优措施").fill(action)
        page.get_by_label("最少新增可判通话数").fill("1")
        with page.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith("/cycles")
        ) as started:
            button(page, "冻结基线并启动复测").click()
        assert started.value.ok
        # The draft textarea already contains the action. Wait for the saved
        # cycle's own ID before reloading, so no creation refresh is in flight.
        cycle_id = started.value.json()["id"]
        cycle = page.locator("section").filter(has=page.get_by_text(cycle_id, exact=True))
        expect(cycle).to_contain_text(action)
        call(client, doc, "AFTER", True, receipt="RF-AFTER")
        history_url = fdg_url + cycles(doc)
        for mode in ["full", "io", "full"]:
            change_scope(app, mode)
            with page.expect_event(
                "requestfinished",
                predicate=lambda req: req.method == "GET" and req.url == history_url,
            ) as history:
                page.reload()
            response = history.value.response()
            assert response and response.ok
            row = response.json()["items"][0]
            assert row["id"] == cycle_id
            expect(cycle).to_be_visible()
            screenshot(page, f"round16-voice-cycle-{mode}-{row['status']}-{width}")
            if mode == "io":
                assert row["status"] == "unknown" and row["restricted"]
                expect(cycle).to_contain_text("隔离")
                expect(page.get_by_text("结束本次复测", exact=True)).to_have_count(0)
                expect(page.get_by_text("仅会话", exact=False).first).to_be_visible()
            else:
                assert row["status"] == "pass" and row["observation"]["total"] == 1
                expect(cycle.get_by_text("结束本次复测", exact=True)).to_be_visible()
            fits_screen(page)
