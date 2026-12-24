"""A reload must never silently apply an anchor to a changed message."""

import json
import os
from pathlib import Path
import pytest
from playwright.sync_api import expect
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def capture(page, stage, width):
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=OUT / f"round17-sample-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_changed_import_requires_new_alignment_and_preserves_old_history(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "多轮示例").click()
    button(page, "探测字段").click()
    with page.expect_response("**/imports/commit") as committed:
        save(page)
    batch = committed.value.json()
    sid = batch["first_sample"]
    with page.expect_response("**/api/comparison") as opened:
        page.goto(fdg_url + f"/#samples/{sid}/compare")
    old = opened.value.json()
    assert old["version"] == 0 and old["a"][0]["text"] == old["b"][0]["text"]
    page.locator("summary").filter(has_text="手工调整消息对齐").click()
    with page.expect_response("**/api/comparison") as anchored:
        button(page, "固定此对齐").click()
    assert anchored.value.ok and anchored.value.request.post_data_json["anchors"] == [
        [0, 0]
    ]
    with page.expect_response("**/api/comparison") as first:
        button(page, "保存对齐版本").click()
    assert first.value.ok and first.value.json()["version"] == 1
    dbfile = tmp_path / "browser.sqlite3"
    with connect(dbfile, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1,chat=json_set(chat,'$[0].text','改到周三，重新标注') WHERE id=? AND tenant='jc'",
                (sid,),
            ).rowcount
            == 1
        )
    with page.expect_response("**/api/comparison") as conflict:
        button(page, "保存对齐版本").click()
    assert conflict.value.status == 409, conflict.value.text()
    expect(button(page, "保存对齐版本")).to_have_count(0)
    expect(button(page, "重新核对原文")).to_be_visible()
    capture(page, "conflict", width)
    with page.expect_response("**/api/comparison") as reloaded:
        button(page, "重新核对原文").click()
    current = reloaded.value.json()
    assert current["version"] == 1 and current["basis"] != old["basis"]
    assert current["b"][0]["text"] == "改到周三，重新标注"
    expect(
        page.get_by_text("修订 2" if MODE == "native" else "样本 v2", exact=False).first
    ).to_be_visible()
    expect(page.locator("summary").filter(has_text="手工调整消息对齐")).to_contain_text(
        "0 个锚点"
    )
    with page.expect_response("**/api/comparison") as second:
        button(page, "保存对齐版本").click()
    assert second.value.ok and second.value.json()["version"] == 2
    page.reload()
    with page.expect_response("**/api/comparison/1?*") as held:
        page.get_by_label("历史对齐版本").select_option("1")
    assert held.value.json()["stale"] and held.value.json()["plan"]["anchors"] == [
        [0, 0]
    ]
    expect(page.get_by_text("原文或来源已变化", exact=False).first).to_be_visible()
    capture(page, "history", width)
    if MODE == "native":
        assert page.locator("#diff .table-wrap").evaluate(
            "el => el.scrollWidth <= el.clientWidth+1"
        )
    with page.expect_response("**/api/comparison/2?*") as latest:
        page.get_by_label("历史对齐版本").select_option("2")
    assert (
        not latest.value.json()["stale"]
        and latest.value.json()["plan"]["anchors"] == []
    )
    with connect(dbfile) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM series WHERE tenant='jc' AND kind='alignment'"
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='comparison.save' AND resource=?",
                (sid,),
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE tenant='jc' AND sample_id=?", (sid,)
            ).fetchone()[0]
            == 0
        )
    (OUT / f"round17-sample-{MODE}-flow-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                batch=batch["id"],
                sample=sid,
                source_revision=[1, 2],
                saved=[1, 2],
                anchors=[
                    held.value.json()["plan"]["anchors"],
                    latest.value.json()["plan"]["anchors"],
                ],
                stale_write=conflict.value.status,
                audit=2,
                gold=0,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_nonblind_receipt_reaches_owner_and_marks_changed_original(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    owner = logged_page("owner", width=width)
    go(page, fdg_url, "samples/MC-01/compare", "非盲对照 · MC-01")
    panel = page.locator("[data-compare-surface]")
    panel.get_by_role("button", name="打开非盲对照卡").click()
    for label, value in [
        ("期望日期", "周日"),
        ("期望时刻", "09:00"),
        ("修订依据", "第一轮保留时刻"),
    ]:
        panel.get_by_label(label).fill(value)
    with page.expect_response("**/compare-surfaces/MC-01/actions") as submitted:
        button(page, "确认并送审").click()
    receipt = submitted.value.json()["receipt"]["id"]
    go(owner, fdg_url, "rubrics", "金标规则")
    queue = owner.locator("[data-compare-pending]")
    expect(queue).to_contain_text(receipt, timeout=1700)
    expect(queue).to_contain_text("第一轮保留时刻")
    expect(queue).to_contain_text("待复核")
    queue.get_by_text("查看送审时的原文和参照").click()
    expect(queue.get_by_text("A 参照", exact=False)).to_contain_text("改到周日")
    expect(queue.get_by_text("B 原文", exact=False)).to_contain_text("往后推一天")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET chat=json_set(chat,'$[0].text','合成新原文') WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )
    button(owner, "刷新待复核记录").click()
    expect(queue).to_contain_text("原文或规则已变化")
    expect(queue).to_contain_text(receipt)
    owner.reload()
    expect(queue).to_contain_text("原文或规则已变化")
    capture(owner, "owner", width)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM compare_submissions WHERE tenant='jc' AND status='pending_review'"
            ).fetchone()[0]
            == 1
        )
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    button(owner, "刷新待复核记录").click()
    expect(queue).to_contain_text("暂无可见的待复核记录")
    expect(queue).not_to_contain_text(receipt)
