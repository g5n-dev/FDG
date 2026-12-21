"""An uncertain manual freeze survives closing the tab without storing the draft."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_freeze_receipt_handoff import change, prepare
from tests.browser.test_issue_optimization import MODE
from tests.browser.test_opt_browser import fits, request
from tests.next.test_optimization_evidence import EVIDENCE, screenshot


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("committed", [True, False])
def test_reopen_manual_freeze_checks_only_original_operation(
    logged_page, fdg_url, tmp_path, width, committed
):
    page = logged_page(width=width)
    issue, submit = prepare(page, fdg_url)
    page.get_by_label("任务名称", exact=True).fill("日期核对私有输入")
    origin = page.url
    base = fdg_url + "/api/optimization"
    receipt = base + "/creation-receipt"
    dbfile = tmp_path / "browser.sqlite3"
    writes, checks, runs = [], [], []
    context = page.context

    def lose(route):
        if route.request.method != "POST":
            route.continue_()
            return
        writes.append(route.request.post_data_json["operation"])
        if committed or len(writes) > 1:
            saved = route.fetch()
            assert saved.ok
            runs.append(saved.json()["id"])
            if len(writes) > 1:
                route.fulfill(response=saved)
                return
        route.fulfill(status=408 if committed else 503, json={"detail": "合成超时"})

    def read(route):
        checks.append(route.request.post_data_json)
        if len(checks) == 1:
            route.fulfill(status=503, json={"detail": "合成回读中断"})
        elif len(checks) == 2:
            route.fulfill(json={"operation": "old-operation", "run_id": "opt_old"})
        else:
            route.continue_()

    context.route(base, lose)
    context.route(receipt, read)
    submit.click()
    expect(page.locator("[data-opt-error]")).to_contain_text(
        "暂时无法核实建任务回执", timeout=2200
    )
    expect(submit).to_be_disabled()
    assert len(writes) == len(checks) == 1
    assert checks[0]["operation"] == writes[0]
    assert len(runs) == int(committed)
    if committed:
        change(dbfile)
    page.close()
    page = context.new_page()
    page.set_default_timeout(4500)
    page.goto(origin)
    expect(page.locator("[data-opt-error]")).to_contain_text(
        "暂时无法核实建任务回执", timeout=2500
    )
    submit = page.locator("[data-plan] button[type=submit]")
    expect(submit).to_be_disabled()
    assert len(writes) == 1 and len(checks) == 2
    assert checks[1] == {"operation": writes[0], "recover": True}
    stored = page.evaluate("JSON.stringify(localStorage)")
    assert writes[0] in stored and "日期核对私有输入" not in stored
    assert "sample_bindings" not in stored and "MC-01" not in stored
    stage = "saved" if committed else "missing"
    prefix = f"round23-rule-{MODE}-{stage}-{width}"
    fits(page)
    screenshot(page, prefix + "-blocked")
    with page.expect_response(receipt) as readback:
        page.get_by_role("button", name="重新读取建任务回执", exact=True).click()
    assert readback.value.ok
    assert readback.value.json() == {
        "operation": writes[0],
        "run_id": runs[0] if committed else None,
    }
    assert len(writes) == 1 and checks[1:] == [checks[1]] * 2
    if not committed:
        expect(page.locator("[data-opt-error]")).to_contain_text("未查到本次建任务回执")
        expect(page.get_by_label("调优目标", exact=True)).to_have_value("")
        expect(submit).to_be_disabled()
        page.get_by_label("调优目标", exact=True).select_option("dialogue.date")
        page.get_by_label("任务名称", exact=True).fill("日期核对私有输入")
        with page.expect_response(
            lambda r: r.url == base and r.request.method == "POST"
        ) as retry:
            submit.click()
        assert retry.value.ok
    expect(page.locator(".opt-kicker").first).to_be_visible()
    assert (
        len(runs) == 1
        and len(writes) == (1 if committed else 2)
        and len(set(writes)) == 1
    )
    rid = runs[0]
    expect(page.locator(".opt-kicker").first).to_contain_text(rid)
    assert writes[0] not in page.evaluate("JSON.stringify(localStorage)")
    run = request(page, fdg_url, "/" + rid).json()
    assert run["snapshot"][0]["revision"] == 1 and run["state"] == "handoff"
    assert run["config"]["issue"] == {"id": issue, "version": 1}
    assert run["field"] == "dialogue.date" and "gate" not in run
    expect(
        page.locator("[data-objective]").get_by_text("不符合", exact=True)
    ).to_have_count(2)
    page.get_by_role("link", name="返回原问题单").click()
    link = page.locator(f'a[href="#optimization/{rid}"]')
    expect(link).to_have_count(1)
    page.reload()
    expect(link).to_have_count(1)
    with connect(dbfile) as db:
        assert tuple(
            db.execute(
                "SELECT state,version FROM cases WHERE tenant='jc' AND id=?", (issue,)
            ).fetchone()
        ) == ("new", 1)
        assert (
            db.execute(
                "SELECT count(*) FROM opt_history WHERE action='create'"
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0
        assert db.execute("SELECT count(*) FROM opt_run_requests").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 1
        revision = db.execute(
            "SELECT revision FROM samples WHERE tenant='jc' AND id='MC-01'"
        ).fetchone()[0]
        assert revision == 1 + int(committed)
    fits(page)
    screenshot(page, prefix + "-return")
    (EVIDENCE / (prefix + ".json")).write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                issue=issue,
                version=1,
                issue_state="new",
                run=rid,
                state=run["state"],
                sample="MC-01",
                frozen_revision=1,
                current_revision=revision,
                objective=run["field"],
                requests=len(writes),
                operations=len(set(writes)),
                created=1,
                queued=0,
                checks=len(checks),
                old_reply_rejected=True,
                receipt=readback.value.json(),
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_previous_success_response_cannot_replace_current_issue_run(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    issue, submit = prepare(page, fdg_url)
    base = fdg_url + "/api/optimization"
    writes, checks = [], []

    def substitute(route):
        if route.request.method != "POST":
            route.continue_()
            return
        saved = route.fetch()
        assert saved.ok
        writes.append((route.request.post_data_json["operation"], saved.json()["id"]))
        route.fulfill(json={"id": "opt_previous", "operation": "old-operation"})

    def receipt(route):
        checks.append(route.request.post_data_json["operation"])
        route.continue_()

    page.route(base, substitute)
    page.route(base + "/creation-receipt", receipt)
    with page.expect_response(
        lambda r: r.url == base and r.request.method == "POST"
    ) as stale:
        submit.click()
    assert stale.value.json()["operation"] == "old-operation" and len(writes) == 1
    expect(page.locator(".opt-kicker").first).to_contain_text(
        writes[0][1], timeout=2500
    )
    assert len(writes) == len(checks) == 1 and writes[0][0] == checks[0]
    page.reload()
    expect(page.locator("[data-issue]")).to_contain_text(issue)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0
    fits(page)
    screenshot(page, f"round23-rule-{MODE}-stale-{width}")


@pytest.mark.parametrize("width", [390, 1440])
def test_late_commit_after_missing_receipt_cannot_duplicate_an_edited_retry(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    issue, submit = prepare(page, fdg_url)
    base = fdg_url + "/api/optimization"
    posts = []

    def delay(route):
        if route.request.method == "POST":
            posts.append(route.request.post_data_json)
            if len(posts) == 1:
                route.fulfill(status=503, json={"detail": "合成请求延迟"})
                return
        route.continue_()

    page.route(base, delay)
    with page.expect_response(base + "/creation-receipt") as absent:
        submit.click()
    assert absent.value.ok and absent.value.json() == {
        "operation": posts[0]["operation"],
        "run_id": None,
    }
    expect(page.locator("[data-opt-error]")).to_contain_text("未查到本次建任务回执")
    # The original request reaches the server after the first receipt check.
    late = request(page, fdg_url, "", posts[0])
    assert late.ok
    rid = late.json()["id"]
    page.get_by_label("任务名称", exact=True).fill("重试时补充另一条说明")
    with page.expect_response(
        lambda r: r.url == base and r.request.method == "POST"
    ) as retry:
        submit.click()
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0
    assert retry.value.status == 409 and len(posts) == 2
    assert (
        posts[0]["operation"] == posts[1]["operation"]
        and posts[0]["name"] != posts[1]["name"]
    )
    expect(page.locator(".opt-kicker").first).to_contain_text(rid)
    page.reload()
    expect(page.locator("[data-issue]")).to_contain_text(issue)
    assert (
        request(page, fdg_url, "/" + rid).json()["config"]["name"] == posts[0]["name"]
    )
    fits(page)
    screenshot(page, f"round23-rule-{MODE}-late-{width}")
