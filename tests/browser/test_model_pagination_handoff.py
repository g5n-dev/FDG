"""Advance from a displayed ledger boundary while another desk changes the queue."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from fdg.main import create_app
from tests.browser.test_cap_browser import button, fits, go
from tests.support import client_for
from tests.test_model_recovery_closure import API
from tests.test_optimization import ok

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def reserve_ui(page, url):
    go(page, url, "models", "当前资源")
    page.get_by_label("样本数", exact=True).fill("4")
    button(page, "预检依赖与额度").click()
    with page.expect_response("**/models/reserve") as response:
        button(page, "预留额度").click()
    record = response.value.json()
    assert response.value.ok and not record["duplicate"] and record["reserved"] == 4
    expect(page.locator(".cap-ledger")).to_contain_text(record["reservation"])
    return record["reservation"]


def rows(page):
    return page.locator(".cap-ledger tbody tr td:first-child small").all_text_contents()


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("kind", ["all", "open"])
def test_model_page_boundary_survives_inserts_and_resolved_holds(
    logged_page, fdg_url, tmp_path, width, kind
):
    OUT.mkdir(exist_ok=True, parents=True)
    stem = OUT / f"round22-ledger-{MODE}-{kind}-{width}"
    owner = logged_page(width=width)
    oldest = reserve_ui(owner, fdg_url)
    dbfile = tmp_path / "browser.sqlite3"
    with client_for(create_app(dbfile, testing=True)) as c:
        ids = [oldest]
        for i in range(61):
            hold = dict(model_id="local-rules", samples=1, operation_id=f"seed-{i}")
            ids.append(ok(c.post(API + "/reserve", json=hold))["reservation"])
    desk = logged_page("admin", width=width)
    go(desk, fdg_url, "models/ledger", "预留与结算")
    if kind == "open":
        button(desk, "只看待处理").click()
        expect(button(desk, "全部记录")).to_be_visible()
    first = rows(desk)
    assert first == ids[:1:-1]
    added = reserve_ui(owner, fdg_url)
    if kind == "open":
        # Two settled holds and one insert would shift offsets by minus one.
        # Even the row marking our boundary is no longer in the open filter.
        for rid in (first[0], first[-1]):
            row = owner.locator("tbody tr").filter(has_text=rid)
            if not row.count():
                button(owner, "下一页").click()
                expect(row).to_be_visible()
            row.get_by_label("实际用量").fill("1")
            with owner.expect_response("**/models/settle") as settled:
                button(row, "结算").click()
            assert settled.value.ok
            expect(row).to_contain_text("已结算")

    with desk.expect_response(lambda response: API + "?" in response.url) as second:
        button(desk, "下一页").click()
    assert second.value.ok
    records = [row["id"] for row in second.value.json()["ledger"]]
    evidence = dict(
        tenant="jc",
        actor="admin",
        kind=kind,
        ids=ids,
        added=added,
        first=first,
        second=records,
        request=second.value.url.split("?")[1],
        expected=ids[1::-1],
    )
    if records != ids[1::-1]:
        stem.with_suffix(".red.json").write_text(json.dumps(evidence, indent=2))
    assert records == ids[1::-1], "翻页重复或跳过未结算记录"
    expect(desk.locator(".cap-ledger tbody tr")).to_have_count(2)
    assert rows(desk) == records
    fits(desk)
    desk.screenshot(path=stem.with_suffix(".png"), animations="disabled")
    desk.reload()
    expect(desk.locator(".cap-ledger tbody tr")).to_have_count(2)
    assert rows(desk) == records
    button(desk, "上一页").click()
    expect(desk.locator(".cap-ledger tbody tr")).to_have_count(
        60 if kind == "all" else 59
    )
    assert rows(desk) == (first if kind == "all" else [added, *first[1:-1]])
    button(desk, "下一页").click()
    expect(desk.locator(".cap-ledger tbody tr")).to_have_count(2)
    assert rows(desk) == records
    row = desk.locator("tbody tr").filter(has_text=oldest)
    row.get_by_label("实际用量").fill("2")
    with desk.expect_response("**/models/settle") as done:
        button(row, "结算").click()
    assert done.value.ok
    if kind == "open":
        expect(row).to_have_count(0)
        expect(desk.locator(".cap-ledger tbody tr")).to_have_count(1)
    else:
        expect(row).to_contain_text("已结算")
    desk.reload()
    expect(desk.locator(".cap-ledger tbody tr")).to_have_count(
        1 if kind == "open" else 2
    )
    assert rows(desk) == (records[:1] if kind == "open" else records)
    button(desk, "查看最新").click()
    expect(desk.locator(".cap-ledger tbody")).to_contain_text(added)
    fits(desk)
    with connect(dbfile) as db:
        receipt = db.execute(
            "SELECT model_id,status,reserved,actual FROM cap_ledger WHERE tenant='jc' AND id=?",
            (oldest,),
        ).fetchone()
        assert tuple(receipt) == ("local-rules", "settled", 4, 2)
        audit = [
            tuple(r)
            for r in db.execute(
                "SELECT actor,action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (oldest,),
            )
        ]
        assert audit == [("fde", "model.reserve"), ("admin", "model.settle")]
        totals = db.execute("""SELECT count(*),sum(actual),
            sum(CASE WHEN status!='settled' THEN reserved ELSE 0 END)
            FROM cap_ledger WHERE tenant='jc'""").fetchone()
        assert tuple(totals) == ((63, 4, 63) if kind == "open" else (63, 2, 65))
    go(desk, fdg_url, "models", "当前资源")
    plan = desk.locator(".cap-plan")
    expect(plan).to_contain_text("可用 9,933")
    expect(plan).to_contain_text(f"已预留 {totals[2]}")
    expect(plan).to_contain_text(f"已使用 {totals[1]}")
    evidence.update(
        receipt=list(receipt), audit=audit, totals=list(totals), available=9933
    )
    stem.with_suffix(".json").write_text(json.dumps(evidence, indent=2))


@pytest.mark.parametrize("width", [390, 1440])
def test_model_unavailable_cursor_recovers_in_filter_without_writes(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    own = reserve_ui(page, fdg_url)
    dbfile = tmp_path / "browser.sqlite3"
    with client_for(create_app(dbfile, testing=True), tenant="hl") as other:
        foreign = ok(
            other.post(
                API + "/reserve",
                json=dict(
                    model_id="local-rules",
                    samples=7,
                    operation_id="other-desk",
                ),
            )
        )["reservation"]
    writes = []
    page.on(
        "request",
        lambda r: writes.append(r.url) if API in r.url and r.method != "GET" else None,
    )
    with page.expect_response(lambda r: API + "?" in r.url) as invalid:
        page.goto(fdg_url + "/#models/ledger/open/before/" + foreign)
    assert invalid.value.status == 404
    expect(page.locator(".cap-ledger")).to_contain_text("翻页位置已失效", timeout=2000)
    expect(page.locator("body")).not_to_contain_text(foreign)
    button(page, "查看最新").click()
    expect(button(page, "全部记录")).to_be_visible()
    expect(page.locator(".cap-ledger tbody")).to_contain_text(own)
    assert rows(page) == [own]
    expect(button(page, "上一页")).to_have_count(0)
    expect(button(page, "下一页")).to_have_count(0)
    button(page, "全部记录").click()
    expect(button(page, "只看待处理")).to_be_visible()
    assert rows(page) == [own]
    page.goto(fdg_url + "/#models/ledger/open/before/" + own)
    expect(page.locator(".cap-ledger")).to_contain_text("这一页已无记录")
    fits(page)
    button(page, "查看最新").click()
    expect(page.locator(".cap-ledger tbody")).to_contain_text(own)
    assert writes == []
    OUT.mkdir(exist_ok=True, parents=True)
    (OUT / f"round22-ledger-{MODE}-recovery-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                foreign_status=invalid.value.status,
                visible=rows(page),
                expected=own,
                writes=writes,
                empty_recovered=True,
                filter_reset=True,
            ),
            indent=2,
        )
    )
