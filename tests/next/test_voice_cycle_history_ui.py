"""Follow a real submitted retest beyond the first page, through concurrent changes."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_cycle_receipt_ui import START, hit, prepare, stored
from tests.support import client_for
from tests.test_voice_correction_chain import change_scope
from tests.test_voice_cycles import close, cycles, ok, proposal

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


@pytest.mark.parametrize("width", [390, 1440])
def test_history_past_fifty_recovers_first_and_keeps_current_action(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    prepare(page, fdg_url)
    first = hit(page, START, "/cycles").json()
    expect(page.get_by_text(first["id"], exact=True)).to_be_visible()
    db = tmp_path / "browser.sqlite3"
    app = create_app(db, testing=True)
    url = cycles(first)
    ids = [first["id"]]
    with client_for(app) as c:
        ok(c.post(close(first)))
        for i in range(51):
            cycle = ok(c.post(url, json=proposal(operation=f"cycle-fill-{i}")))
            ids.append(cycle["id"])
            if i < 50:
                ok(c.post(close(cycle)))
        with page.expect_response("**/cycles") as opening:
            page.reload()
        newest = opening.value.json()
        assert [r["id"] for r in newest["items"]] == ids[::-1][:50]
        expect(page.get_by_text(ids[-1], exact=True)).to_be_visible()
        expect(page.get_by_text(ids[0], exact=True)).to_have_count(0)
        older = button(page, "查看更早复测")
        expect(older).to_be_visible(timeout=1800)
        ok(c.post(close(cycle)))
        active = ok(c.post(url, json=proposal(operation="cycle-new-active")))
        before = stored(db)

        def event_counts():
            with app.state.connect() as con:
                return dict(
                    con.execute(
                        "SELECT action,count(*) FROM events WHERE tenant='jc' AND action LIKE 'voice.cycle.%' GROUP BY action"
                    )
                )

        events = event_counts()
        assert events == {"voice.cycle.start": 53, "voice.cycle.close": 52}
        page.route(
            "**/cycles?before=*",
            lambda r: r.fulfill(status=503, json={"detail": "历史读取中断"}),
            times=1,
        )
        with page.expect_response("**/cycles?before=*") as failed:
            older.click()
        assert failed.value.status == 503
        expect(page.locator("main").get_by_role("alert")).to_contain_text(
            "历史读取中断"
        )
        back = button(page, "返回最新复测")
        expect(back).to_be_visible()
        with page.expect_response("**/cycles?before=*") as second:
            button(page, "重试").click()
        assert second.value.url.endswith("?before=" + ids[2])
        history = second.value.json()
        assert [r["id"] for r in history["items"]] == [ids[1], ids[0]]
        assert history["active_cycle"] == active
        assert history["items"][-1]["baseline"] == first["baseline"]
        assert not history.get("before")
        expect(older).to_have_count(0)
        expect(page.get_by_text(ids[0], exact=True)).to_be_visible()
        expect(page.get_by_text(active["id"], exact=True)).to_be_visible()
        expect(page.get_by_text(ids[-1], exact=True)).to_have_count(0)
        expect(page.get_by_text("结束本次复测", exact=True)).to_have_count(1)
        closed_rows = page.locator("section").filter(
            has=page.get_by_role("heading", name="复测已结束")
        )
        expect(closed_rows).to_have_count(2)
        expect(closed_rows.get_by_text("采集中", exact=True)).to_have_count(
            0, timeout=1000
        )
        expect(page.get_by_text("采集中", exact=True)).to_have_count(1)
        for card in closed_rows.all():
            expect(card.locator(":scope > div:first-child .badge")).to_have_text(
                "证据不足"
            )
        fits_screen(page)
        OUT.mkdir(parents=True, exist_ok=True)
        dest = OUT / f"round33-cycle-history-{width}"
        page.screenshot(
            path=dest.with_suffix(".png"), full_page=True, animations="disabled"
        )
        back.click()
        expect(page.get_by_text(ids[0], exact=True)).to_have_count(0)
        expect(page.get_by_text(active["id"], exact=True)).to_be_visible()
        change_scope(app, "io")
        older.click()
        expect(page.get_by_text("工作区当前仅会话可见", exact=False)).to_be_visible()
        expect(page.get_by_text("结束本次复测", exact=True)).to_have_count(0)
        expect(page.get_by_text("基线 · 自主解决率", exact=True)).to_have_count(0)
        change_scope(app, "full")
        back.click()
        expect(page.get_by_text("结束本次复测", exact=True)).to_be_visible()
        page.reload()
        expect(page.get_by_text(active["id"], exact=True)).to_be_visible()
        assert stored(db) == before and len(before) == 53
        assert event_counts() == events
        fits_screen(page)
        # When the other operator closes the last cycle, the history page
        # must not offer to import into an observation that no longer exists.
        ok(c.post(close(active)))
        page.reload()
        action = page.get_by_label("已实施的调优措施")
        minimum = page.get_by_label("最少新增可判通话数")
        action.fill("仅在此标签页核对的措施")
        minimum.fill("9")
        older.click()
        expect(back).to_be_visible()
        expect(page.get_by_text(ids[0], exact=True)).to_be_visible()
        expect(page.get_by_role("link", name="导入整改后的通话")).to_have_count(0)
        expect(button(page, START)).to_have_count(0)
        back.click()
        expect(action).to_have_value("仅在此标签页核对的措施")
        expect(minimum).to_have_value("9")
        rows = stored(db)
        assert [r[0] for r in rows] == [r[0] for r in before] and all(
            r[1] for r in rows
        )
        # Navigating to another contract must reset both the draft and cursor.
        original = ok(c.get(url.removesuffix("/cycles")))["contract"]
        body = {
            k: v
            for k, v in original.items()
            if k
            not in {
                "project_id",
                "version",
                "actor",
                "created_at",
                "demo",
                "demo_kind",
                "initial_rules",
            }
        }
        revised = ok(
            c.post(
                url.rsplit("/", 2)[0],
                json={**body, "operation": "history-version-2", "previous": 1},
            )
        )
        assert revised["version"] == 2
        assert c.get(cycles(revised), params={"before": ids[2]}).status_code == 409
        page.reload()
        older.click()
        expect(page.get_by_text(ids[0], exact=True)).to_be_visible()
        versions = page.get_by_label("切换合同版本")
        versions.select_option("2")
        page.get_by_role("link", name="整改复测", exact=True).click()
        expect(action).to_have_value("")
        expect(button(page, START)).to_be_disabled()
        expect(older).to_have_count(0)
        expect(back).to_have_count(0)
        expect(page.get_by_text(ids[0], exact=True)).to_have_count(0)
        versions.select_option("1")
        page.get_by_role("link", name="整改复测", exact=True).click()
        expect(older).to_be_visible()
        expect(back).to_have_count(0)
        expect(page.get_by_text(active["id"], exact=True)).to_be_visible()
        assert stored(db) == rows
        assert event_counts() == {"voice.cycle.start": 53, "voice.cycle.close": 53}
        dest.with_suffix(".json").write_text(
            json.dumps(
                {
                    "tenant": "jc",
                    "width": width,
                    "project": first["project_id"],
                    "contract": first["version"],
                    "first": ids[0],
                    "former": ids[-1],
                    "current": active["id"],
                    "pages": [50, 2],
                    "first_request": failed.value.status,
                    "retry": second.value.status,
                    "original_baseline": history["items"][-1]["baseline"]["total"],
                    "rows": len(before),
                    "reloaded": True,
                    "scope_restored": True,
                    "closed_statuses": ["unknown", "unknown"],
                    "active_status": "collecting",
                    "offered_import_without_active": False,
                    "draft_retained": True,
                    "versions": [1, 2, 1],
                    "wrong_version": 409,
                    "extra_writes": 0,
                    "events": event_counts(),
                },
                indent=2,
            )
        )
