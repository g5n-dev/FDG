"""Real audit pages on desktop and mobile, reading an append-only synthetic log."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.test_audit_snapshot_closure import insert

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
URL = "**/api/audit?*"


def open_scan(logged_page, fdg_url, tmp_path, width, count):
    path = tmp_path / "browser.sqlite3"
    names = [f"SCAN-{n:03d}" for n in range(count)]
    with connect(path, write=True) as db:
        insert(db, "jc", names)
        insert(db, "hl", ["SCAN-000"], "other-r17")
    page = logged_page("fde", width=width)
    go(page, fdg_url, "audit", "操作审计")
    page.locator("#auditRows tbody tr").first.wait_for()
    page.locator("input[name=q]").fill("SCAN-")
    with page.expect_response(URL) as res:
        button(page, "搜索").click()
    assert res.value.ok
    expect(page.locator("#auditRows tbody tr").first).to_contain_text(names[-1])
    return page, path, names[::-1]


def resources(page, expected):
    rows = page.locator("#auditRows tbody tr")
    expect(rows).to_have_count(len(expected))
    expect(rows.first).to_contain_text(expected[0])
    assert rows.locator("td:last-child").all_text_contents() == expected
    for hidden in ("private-r17", "other-r17"):
        expect(page.locator("#auditRows")).not_to_contain_text(hidden)
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_previous_preserves_scan_and_search_refreshes_later_rows(
    logged_page, fdg_url, tmp_path, width
):
    page, path, sequence = open_scan(logged_page, fdg_url, tmp_path, width, 200)
    resources(page, sequence[:100])
    button(page, "下一页").click()
    resources(page, sequence[100:])
    with connect(path, write=True) as db:
        insert(db, "jc", ["SCAN-NEW", "SCAN-NEWER"])
    button(page, "上一页").click()
    resources(page, sequence[:100])
    button(page, "下一页").click()
    resources(page, sequence[100:])
    expect(button(page, "下一页")).to_be_disabled()
    button(page, "搜索").click()
    resources(page, ["SCAN-NEWER", "SCAN-NEW"] + sequence[:98])
    page.reload()
    expect(page.locator("#auditRows tbody tr").first).to_contain_text("SCAN-NEWER")
    query = page.locator("input[name=q]")
    query.fill("SCAN-000")
    button(page, "搜索").click()
    resources(page, ["SCAN-000"])
    page.screenshot(
        path=OUT / f"round17-auditui-{MODE}-{width}-record.png", full_page=True
    )
    with page.expect_response("**/api/switch") as change:
        page.get_by_label("切换租户").select_option("hl")
    assert change.value.ok and change.value.json()["user"]["tenant"] == "hl"
    expect(page.get_by_label("切换租户")).to_have_value("hl")
    expect(page.get_by_role("heading", name="FDE 大盘", exact=True)).to_be_visible()
    go(page, fdg_url, "audit", "操作审计")
    page.locator("input[name=q]").fill("SCAN-000")
    with page.expect_response(URL) as switched:
        button(page, "搜索").click()
    assert switched.value.ok
    expect(page.locator("#auditRows tbody tr")).to_have_count(1)
    expect(page.locator("#auditRows tbody tr")).to_contain_text("other-r17")
    expect(page.locator("#auditRows")).not_to_contain_text("staff-r17")
    page.screenshot(
        path=OUT / f"round17-auditui-{MODE}-{width}-other.png", full_page=True
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_interrupted_next_page_retries_same_query(
    logged_page, fdg_url, tmp_path, width
):
    page, path, sequence = open_scan(logged_page, fdg_url, tmp_path, width, 101)
    page.route(
        URL, lambda r: r.fulfill(status=503, json={"detail": "合成翻页中断"}), times=1
    )
    with page.expect_response(URL) as failed:
        button(page, "下一页").click()
    assert failed.value.status == 503
    expect(page.locator("#auditRows")).to_contain_text("合成翻页中断", timeout=1400)
    expect(page.locator("#auditRows tbody tr")).to_have_count(0)
    with connect(path, write=True) as db:
        insert(db, "jc", ["SCAN-NEW"])
    with page.expect_response(URL) as retry:
        button(page, "重试").click()
    assert retry.value.ok and retry.value.url == failed.value.url
    resources(page, ["SCAN-000"])
    expect(button(page, "下一页")).to_be_disabled()
    button(page, "上一页").click()
    resources(page, sequence[:100])
    button(page, "搜索").click()
    resources(page, ["SCAN-NEW"] + sequence[:99])
    page.locator("input[name=q]").fill("SCAN-R17-EMPTY")
    button(page, "搜索").click()
    expect(page.locator("#auditRows")).to_contain_text("没有匹配的审计记录")
    button(page, "清除").click()
    expect(page.locator("#auditRows tbody tr").first).to_contain_text("SCAN-NEW")
    (OUT / f"round17-auditui-{MODE}-{width}-recover.json").write_text(
        json.dumps(
            dict(
                failed=failed.value.status,
                retry=retry.value.status,
                last_resource=retry.value.json()["items"][0]["resource"],
                original_count=len(sequence),
                appended_count=1,
                latest="SCAN-NEW",
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_operator_and_resource_visible_without_horizontal_scroll(
    logged_page, fdg_url, tmp_path, width
):
    page, _, _ = open_scan(logged_page, fdg_url, tmp_path, width, 1)
    row = page.locator("#auditRows tbody tr")
    expect(row).to_have_count(1)
    for cell in row.locator("td").all():
        box = cell.bounding_box()
        assert box and 0 <= box["x"] < box["x"] + box["width"] <= width
    query = page.locator("input[name=q]")
    query.fill("staff-r17")
    with page.expect_response(URL) as search:
        button(page, "搜索").click()
    assert search.value.ok
    resources(page, ["SCAN-000"])
    expect(button(page, "下一页")).to_be_disabled()


@pytest.mark.parametrize("width", [390, 1440])
def test_audit_opens_only_current_visible_case_and_preserves_metadata_only_role(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_case_verification_handoff import move
    from tests.browser.test_issue_optimization import new_issue

    page = logged_page(width=width)
    cid = new_issue(page, fdg_url, "合成改期核查")
    move(page, cid, "转为诊断中", "合成排查记录")
    go(page, fdg_url, "audit", "操作审计")
    page.locator("input[name=q]").fill(cid)
    with page.expect_response(URL) as response:
        button(page, "搜索").click()
    assert response.value.ok and "合成排查记录" not in response.value.text()
    rows = page.locator("#auditRows tbody tr")
    expect(rows).to_have_count(2)
    links = rows.locator("a")
    expect(links).to_have_count(2, timeout=1200)
    expect(links.first).to_have_attribute("href", "#cases/" + cid)
    page.screenshot(
        path=OUT / f"round17-auditui-{MODE}-{width}-case.png", full_page=True
    )
    with page.expect_response(
        lambda r: "/api/cases" in r.url and r.request.method == "GET"
    ) as current:
        links.last.click()
    assert current.value.ok
    (case,) = [c for c in current.value.json() if c["id"] == cid]
    assert case["version"] == 2 and case["state"] == "diagnosis"
    assert sum(row["note"] == "合成排查记录" for row in case["history"]) == 1
    expect(page.get_by_role("heading", name="合成改期核查", exact=True)).to_be_visible()
    expect(
        page.get_by_text(
            "合成排查记录" if MODE == "next" else "诊断中 · 合成排查记录", exact=True
        ).first
    ).to_be_visible()
    page.reload()
    expect(page.get_by_role("heading", name="合成改期核查", exact=True)).to_be_visible()
    page.go_back()
    expect(page.get_by_role("heading", name="操作审计", exact=True)).to_be_visible()
    expect(page.locator(f'#auditRows a[href="#cases/{cid}"]')).to_have_count(2)
    fits(page)
    auditor = logged_page("auditor", width=width)
    expect(auditor.locator("#auditRows")).to_contain_text(cid)
    expect(auditor.locator("#auditRows a")).to_have_count(0)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    page.reload()
    expect(page.locator("#auditRows")).to_contain_text(cid)
    expect(page.locator(f'#auditRows a[href="#cases/{cid}"]')).to_have_count(0)
    expect(page.locator("#auditRows")).not_to_contain_text("合成排查记录")
    with connect(tmp_path / "browser.sqlite3") as db:
        actions = [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (cid,),
            )
        ]
        assert actions == ["case.create", "case.diagnosis"]
    (OUT / f"round17-auditui-{MODE}-{width}-case.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                case=cid,
                version=case["version"],
                state=case["state"],
                actions=actions,
                linked_before=2,
                linked_auditor=0,
                linked_after_holdout=0,
            ),
            indent=2,
        )
    )
