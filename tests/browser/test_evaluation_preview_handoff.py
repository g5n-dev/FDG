"""A same-score rule change invalidates the preview in both renderers."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.test_evaluation_preview_closure import fixture_rule
from tests.test_measurement import RUN

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.environ.get("FDG_TEST_FRONTEND", "native")


@pytest.mark.parametrize("width", [390, 1440])
def test_rules_changed_after_preview_block_write_then_recover_original_receipt(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    path = tmp_path / "browser.sqlite3"
    page.goto(fdg_url + "/#samples/MC-01/eval")
    preview = button(page, "预览判定")
    submit = button(page, "运行评测")
    endpoint = fdg_url + RUN
    with page.expect_response(endpoint + "/preview") as initial:
        preview.click()
    old = initial.value.json()
    expect(page.locator("#result")).to_contain_text("预览 · 未保存")
    assert old["report"]["rules"]["日期"]["revision"] == 0
    with connect(path, write=True) as db:
        fixture_rule(db)
    with page.expect_response(endpoint) as attempt:
        submit.click()
    assert attempt.value.status == 409, "规则已换版，却直接按未核对的新规则写入正式报告"
    expect(page.get_by_role("alert").filter(has_text="重新预览")).to_be_visible()
    expect(submit).to_be_disabled()
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    stem = OUT / f"round27-rules-{MODE}-{width}"
    page.screenshot(
        path=stem.with_suffix(".png"), full_page=True, animations="disabled"
    )
    with connect(path) as db:
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 0
    with page.expect_response(endpoint + "/preview") as current:
        preview.click()
    fresh = current.value.json()
    assert fresh["report"]["rules"]["日期"]["revision"] == 1
    assert fresh["report"]["passed"] == old["report"]["passed"]
    expect(submit).to_be_enabled()
    done = []

    def lose(route):
        response = route.fetch()
        assert response.status == 200
        done.append(response.json())
        route.fulfill(status=503, json={"detail": "模拟回执中断"})

    page.route(endpoint, lose, times=1)
    with page.expect_response(endpoint) as lost:
        submit.click()
    expect(page.get_by_role("alert").filter(has_text="模拟回执中断")).to_be_visible()
    with connect(path, write=True) as db:
        fixture_rule(db, 2)
    with page.expect_response(endpoint) as retry:
        submit.click()
    saved = retry.value.json()
    assert done == [saved] and saved["report"] == fresh["report"]
    assert lost.value.request.post_data_json == retry.value.request.post_data_json
    assert (
        retry.value.request.post_data_json["preview_digest"] == fresh["preview_digest"]
    )
    expect(page.locator("#result")).to_contain_text(saved["id"])
    page.reload()
    if MODE == "next":
        page.locator("#history button[aria-expanded]").click()
    expect(page.locator("#history")).to_contain_text(saved["id"])
    fits(page)
    with connect(path) as db:
        runs = [
            tuple(r)
            for r in db.execute(
                "SELECT id,tenant,sample_id,revision,gold_version,actor FROM evaluations"
            )
        ]
        assert runs == [(saved["id"], "jc", "MC-01", 1, 1, "fde")]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='evaluation.run' AND resource=?",
                (saved["id"],),
            ).fetchone()[0]
            == 1
        )
    stats = page.request.get(
        fdg_url + "/api/insights", headers={"X-Tenant": "jc"}
    ).json()
    assert stats["total"] == 1 and stats["runs"][0]["report"] == fresh["report"]
    dash = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(x["evaluations"] for x in dash["portfolio"] if x["id"] == "jc") == 1
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "report": runs[0],
                "preview_rule": 0,
                "submitted_rule": 1,
                "latest_rule": 2,
                "responses": [
                    attempt.value.status,
                    lost.value.status,
                    retry.value.status,
                ],
                "audits": 1,
                "history": 1,
                "dashboard": 1,
                "refreshed": True,
            },
            indent=2,
        )
    )


def test_evaluation_rejects_another_operations_success_without_rewriting(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    path = tmp_path / "browser.sqlite3"
    page.goto(fdg_url + "/#samples/MC-01/eval")
    endpoint = fdg_url + RUN
    preview = button(page, "预览判定")
    submit = button(page, "运行评测")

    def missing_digest(route):
        response = route.fetch()
        packet = response.json()
        del packet["preview_digest"]
        route.fulfill(response=response, json=packet)

    page.route(endpoint + "/preview", missing_digest, times=1)
    preview.click()
    expect(page.get_by_role("alert").filter(has_text="预览回执不完整")).to_be_visible()
    expect(submit).to_be_disabled()
    preview.click()
    expect(page.locator("#result")).to_contain_text("预览 · 未保存")
    stored = []

    def wrong_receipt(route):
        response = route.fetch()
        assert response.status == 200
        stored.append(response.json())
        route.fulfill(
            response=response,
            json={
                **stored[0],
                "id": "eval_00000000000000000000",
                "operation_id": "wrong-operation-27",
            },
        )

    page.route(endpoint, wrong_receipt, times=1)
    with page.expect_response(endpoint) as first:
        submit.click()
    assert first.value.status == 200
    notice = page.get_by_role("alert").filter(has_text="未能核对本次评测回执")
    saved = page.get_by_text("本次评测 · 已保存", exact=True)
    expect(notice.or_(saved)).to_be_visible()
    assert not saved.count(), "错配的 200 回执被标成了本次评测已保存"
    expect(notice).to_be_visible()
    expect(page.locator(".wb-view")).not_to_contain_text("eval_00000000000000000000")
    expect(page.locator(".wb-view")).not_to_contain_text("本次评测 · 已保存")
    with page.expect_response(endpoint) as retry:
        submit.click()
    assert first.value.request.post_data_json == retry.value.request.post_data_json
    assert retry.value.json() == stored[0]
    expect(page.locator("#result")).to_contain_text(stored[0]["id"])
    with connect(path) as db:
        assert [r[0] for r in db.execute("SELECT id FROM evaluations")] == [
            stored[0]["id"]
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='evaluation.run'"
            ).fetchone()[0]
            == 1
        )
    fits(page)
