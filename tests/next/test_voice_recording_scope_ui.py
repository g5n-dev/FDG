"""Imported calls remain readable while each recording counts only once in retests."""

import json
import re

import pytest
from playwright.sync_api import expect

from fdg.main import create_app
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import fits_screen
from tests.next.test_voice_contract_ui import button, link
from tests.support import client_for
from tests.test_voice_calls import recording
from tests.test_voice_contract import path
from tests.test_voice_cycles import cycles, ok
from tests.test_voice_progress import INTENT
from tests.test_voice_recording_scope import (
    CORRECTED,
    prepare_legacy_cycle,
    prepare_retest,
    state,
)


def import_recording(page, doc, number, expected_calls):
    link(page, "导入整改后的通话").click()
    payload = {
        "title": f"签收复核 {number}",
        "external_id": f"recording-{number}",
        "started_at": "2026-05-12T08:00:00+08:00",
        "duration_ms": 6000,
        "segments": CORRECTED,
        "resolved": True,
        "transferred": False,
        "receipt": f"签收单 R-{number}",
    }
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "call.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    page.get_by_label("选择 WAV 录音").set_input_files(
        {"name": "sample.wav", "mimeType": "audio/wav", "buffer": recording()}
    )
    page.get_by_label("我已取得录音上传").check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/voice/calls")
    ) as response:
        button(page, "导入通话").click()
    assert response.value.ok
    raw = response.value.json()
    assert (
        raw["project_id"] == doc["project_id"]
        and raw["contract_version"] == doc["version"]
    )
    assert raw["receipt"] == payload["receipt"] and raw["audio_available"]
    expect(page.locator("audio")).to_have_attribute("src", re.compile("^blob:"))
    button(page, "音轨标注").click()
    page.get_by_label("人工确认意图").fill(INTENT)
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    page.get_by_role("link", name=re.compile("复测项目")).click()
    link(page, "意图迭代").click()
    intent = button(page, "查看意图 " + INTENT)
    expect(intent).to_contain_text("复测通过" if expected_calls else "待复测")
    intent.click()
    expect(
        page.get_by_text(
            f"发布后人工确认 {expected_calls} 通、{expected_calls} 轮", exact=False
        )
    ).to_be_visible()
    fits_screen(page)
    screenshot(page, f"round12-voice-intent-r{number}-{page.viewport_size['width']}")
    link(page, "整改复测").click()


@pytest.mark.parametrize("width", [390, 1440])
def test_old_recording_retained_without_passing_new_contract(
    logged_page, fdg_url, tmp_path, width
):
    app = create_app(tmp_path / "browser.sqlite3", testing=True)
    with client_for(app) as c:
        doc, _ = prepare_retest(c)
        page = logged_page(width=width)
        page.goto(fdg_url + f"/#voice/{doc['project_id']}/{doc['version']}/cycles")
        expect(
            page.get_by_text("换合同版本或修改转写不会增加复测样本", exact=False)
        ).to_be_visible()
        action = "复核签收回执以后再答复配送状态。"
        page.get_by_label("已实施的调优措施").fill(action)
        page.get_by_label("最少新增可判通话数").fill("1")
        button(page, "冻结基线并启动复测").click()
        cycle = page.locator("section").filter(has=page.get_by_text(action, exact=True))

        def metric(name):
            return cycle.get_by_text(name, exact=True).locator("..").locator("b")

        for number, count, raw_total, status, verdict in [
            (11, 0, 2, "retest", "collecting"),
            (12, 1, 3, "passed", "pass"),
        ]:
            import_recording(page, doc, number, count)
            expect(metric("基线 · 自主解决率")).to_have_text("100%")
            page.reload()
            expect(metric("基线 · 自主解决率")).to_have_text("100%")
            screenshot(
                page,
                f"round12-voice-r{number}-{width}-" + metric("已新增通话").inner_text(),
            )
            expect(metric("已新增通话")).to_have_text(str(count))
            expect(metric("可判 / 最少")).to_have_text(f"{count} / 1")
            expect(metric("观察组")).to_have_text("100%" if count else "—")
            assert state(c, doc) == (status, count, verdict, count)
            assert ok(c.get(path(doc)))["report"]["total"] == raw_total
            fits_screen(page)
        cycle.get_by_text("结束本次复测", exact=True).click()
        button(page, "确认结束复测").click()
        heading = cycle.get_by_role("heading", name=re.compile("复测已结束"))
        expect(heading).to_be_visible()
        page.reload()
        expect(heading).to_be_visible()
        expect(metric("可判 / 最少")).to_have_text("1 / 1")


@pytest.mark.parametrize("width", [390, 1440])
def test_legacy_cycle_can_be_closed_and_restarted_after_upgrade(
    logged_page, fdg_url, tmp_path, width
):
    database = tmp_path / "browser.sqlite3"
    prior = create_app(database, testing=True)
    with client_for(prior) as c:
        doc, _ = prepare_legacy_cycle(prior, c, closed=False)
    with client_for(create_app(database, testing=True)) as new:
        page = logged_page(width=width)
        page.goto(fdg_url + f"/#voice/{doc['project_id']}/{doc['version']}/cycles")
        old = page.locator("section").filter(has_text="该组历史指标已隔离")
        expect(old.get_by_text("证据不足", exact=True)).to_be_visible()
        expect(old.get_by_text("观察组", exact=True)).to_have_count(0)
        screenshot(page, f"round12-voice-upgrade-{width}")
        old.get_by_text("结束本次复测", exact=True).click()
        button(page, "确认结束复测").click()
        expect(
            old.get_by_role("heading", name=re.compile("复测已结束"))
        ).to_be_visible()
        page.get_by_label("已实施的调优措施").fill("核查回执来源并重新冻结基线。")
        page.get_by_label("最少新增可判通话数").fill("1")
        button(page, "冻结基线并启动复测").click()
        current = page.locator("section").filter(
            has_text="核查回执来源并重新冻结基线。"
        )
        expect(current.get_by_text("0 / 1", exact=True)).to_be_visible()
        import_recording(page, doc, 12, 1)
        expect(current.get_by_text("1 / 1", exact=True)).to_be_visible()
        page.reload()
        expect(current.get_by_text("达标", exact=True)).to_be_visible()
        expect(old.get_by_text("证据不足", exact=True)).to_be_visible()
        active, closed = ok(new.get(cycles(doc)))["items"]
        assert active["status"] == "pass" and active["baseline"]["total"] == 1
        assert active["observation"]["total"] == 1 and active["active"]
        assert (
            closed["restricted"]
            and not closed["active"]
            and closed["observation"] is None
        )
        fits_screen(page)
        screenshot(page, f"round12-voice-recovery-{width}")
