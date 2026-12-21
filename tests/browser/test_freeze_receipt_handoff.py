"""An issue can only link to the exact selection its operator reviewed."""

import json
import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_issue_optimization import MODE, new_issue
from tests.browser.test_opt_browser import fits, request
from tests.next.test_optimization_evidence import screenshot, EVIDENCE


def prepare(page, base):
    cid = new_issue(page, base, "二次回传后核对日期")
    page.get_by_role("link", name="创建调优任务").click()
    page.get_by_label("调优目标", exact=True).select_option("dialogue.date")
    return cid, page.locator("[data-plan] button[type=submit]")


def change(dbfile):
    with connect(dbfile, write=True) as db:
        assert (
            db.execute(
                "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
            ).rowcount
            == 1
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_reselect_after_revision_change_before_issue_freeze(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    cid, submit = prepare(page, fdg_url)
    dbfile = tmp_path / "browser.sqlite3"
    change(dbfile)
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/optimization")
    ) as stale:
        submit.click()
    assert stale.value.status == 409, stale.value.json().get("snapshot")
    with connect(dbfile) as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 0
    expect(page.locator("[data-opt-error]")).to_contain_text("冻结依据已变化")
    expect(submit).to_be_disabled()
    screenshot(page, f"round18-freeze-{MODE}-changed-{width}")
    page.get_by_role("button", name="重新核对样本", exact=True).click()
    row = page.locator('[data-scope-sample="MC-01"]')
    expect(row.locator("..")).to_contain_text("v2")
    expect(row).not_to_be_checked()
    expect(submit).to_be_disabled()
    expect(page.get_by_label("调优目标", exact=True)).to_have_value("dialogue.date")
    row.check()
    expect(submit).to_be_enabled()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/optimization")
    ) as saved:
        submit.click()
    assert saved.value.ok
    run = saved.value.json()
    assert run["config"]["issue"] == {"id": cid, "version": 1}
    assert run["state"] == "handoff" and run["snapshot"][0]["revision"] == 2
    assert run["config"]["sample_ids"] == ["MC-01"] and "gate" not in run
    expect(page.locator("[data-issue]")).to_contain_text(cid)
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_manual_freeze_recovers_exact_issue_without_second_write(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    cid, submit = prepare(page, fdg_url)
    base = fdg_url + "/api/optimization"
    created = []

    def lose(route):
        if route.request.method != "POST":
            route.continue_()
            return
        saved = route.fetch()
        assert saved.ok, saved.text()[:180]
        created.append(saved.json()["id"])
        route.fulfill(status=503, json={"detail": "合成写后丢包"})

    page.route(base, lose)
    page.route(
        base + "/creation-receipt",
        lambda r: r.fulfill(status=503, json={"detail": "合成回读中断"}),
        times=1,
    )
    submit.click()
    expect(page.locator("[data-opt-error]")).to_contain_text(
        "暂时无法核实建任务回执", timeout=2500
    )
    assert len(created) == 1
    rid = created[0]
    expect(submit).to_be_disabled()
    change(tmp_path / "browser.sqlite3")
    retry = page.get_by_role("button", name="重新读取建任务回执", exact=True)
    screenshot(page, f"round18-freeze-{MODE}-uncertain-{width}")
    with page.expect_response(base + "/creation-receipt") as check:
        retry.click()
    assert check.value.ok and check.value.json()["run_id"] == rid
    expect(page.locator(".opt-kicker").first).to_contain_text(rid)
    page.reload()
    expect(page.locator("[data-issue]")).to_contain_text(cid)
    expect(
        page.locator("[data-objective]").get_by_text("不符合", exact=True)
    ).to_have_count(2)
    assert len(created) == 1
    run = request(page, fdg_url, "/" + rid).json()
    assert run["snapshot"][0]["revision"] == 1 and run["state"] == "handoff"
    assert run["config"]["issue"] == {"id": cid, "version": 1}
    assert len(request(page, fdg_url, "").json()["runs"]) == 1
    page.get_by_role("link", name="返回原问题单").click()
    link = page.locator(f'a[href="#optimization/{rid}"]')
    expect(link).to_have_count(1)
    page.reload()
    expect(link).to_have_count(1)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM opt_history WHERE action='create'"
            ).fetchone()[0]
            == 1
        )
        assert db.execute("SELECT count(*) FROM opt_run_requests").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM opt_automations").fetchone()[0] == 0
        issue = db.execute(
            "SELECT version,state FROM cases WHERE tenant='jc' AND id=?", (cid,)
        ).fetchone()
        assert tuple(issue) == (1, "new")
    fits(page)
    screenshot(page, f"round18-freeze-{MODE}-return-{width}")
    (EVIDENCE / f"round18-freeze-{MODE}-return-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                actor="fde",
                issue=cid,
                issue_version=1,
                issue_state="new",
                run=rid,
                sample="MC-01",
                frozen_revision=1,
                current_revision=2,
                objective=run["field"],
                writes=len(created),
                audit=1,
                failed_checks=2,
                queued=0,
                receipt=check.value.json(),
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_reimported_rule_reply_requires_one_explicit_version_per_request(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_cap_browser import button, go, save
    from fdg.opt_rules import CONFIRM, decide

    page = logged_page(width=width)
    batches = []
    for repair in (False, False, True):
        go(page, fdg_url, "connections", "数据接入与工具")
        button(page, "填入示例").click()
        content = page.locator("#cap-source [name=content]")
        row = json.loads(content.input_value())[0]
        row.update(request_id="RETURN-1801", environment="test")
        for event in row["events"]:
            event["environment"] = "test"
        row["events"][0]["status"] = "PENDING"
        if repair:
            row["reply"] = decide("PENDING", CONFIRM)["reply"]
        content.fill(json.dumps([row], ensure_ascii=False))
        button(page, "探测字段").click()
        with page.expect_response("**/imports/commit") as saved:
            save(page)
        batch = saved.value.json()
        assert batch["stats"]["false_claims"] == int(not repair)
        batches.append(batch)
    original, again, corrected = batches
    assert again["duplicate"] and original["id"] == again["id"] != corrected["id"]
    page.goto(fdg_url + "/#optimization/new")
    page.locator("[data-all]").uncheck()
    rows = page.locator(".opt-sample").filter(has_text="RETURN-1801")
    expect(rows).to_have_count(2)
    for item in (original, corrected):
        page.locator(f'[data-scope-sample="{item["first_sample"]}"]').check()
    submit = page.locator("[data-plan] button[type=submit]")
    expect(submit).to_be_disabled(timeout=1800)
    expect(page.locator("[data-count]")).to_contain_text("1 个请求选中了多个版本")
    expect(rows.filter(has_text="同一请求保留一版")).to_have_count(2)
    expect(rows.filter(has_text=original["id"])).to_have_count(1)
    expect(rows.filter(has_text=corrected["id"])).to_have_count(1)
    screenshot(page, f"round18-freeze-{MODE}-duplicate-{width}")
    page.locator(f'[data-scope-sample="{original["first_sample"]}"]').uncheck()
    expect(submit).to_be_enabled()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/api/optimization")
    ) as result:
        submit.click()
    run = result.value.json()
    assert len(run["snapshot"]) == 1
    selected = run["snapshot"][0]
    assert (
        selected["source"] == corrected["id"]
        and selected["id"] == corrected["first_sample"]
    )
    assert (
        selected["status"] == "PENDING" and selected["observed_verdict"] == "withheld"
    )
    assert run["observed"]["false_claims"] == 0 and run["baseline"]["false_claims"] == 1
    expect(page.locator(".opt-kicker").first).to_contain_text(run["id"])
    page.reload()
    expect(page.locator(".opt-kicker").first).to_contain_text(run["id"])
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM cap_links WHERE tenant='jc' AND request_id='RETURN-1801'"
            ).fetchone()[0]
            == 2
        )
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 1
    fits(page)
    (EVIDENCE / f"round18-freeze-{MODE}-reimport-{width}.json").write_text(
        json.dumps(
            dict(
                request=selected["request_id"],
                tenant="jc",
                actor="fde",
                target=selected["source_target"],
                environment=selected["source_environment"],
                batch_ids=[x["id"] for x in batches],
                status=selected["status"],
                turn=selected["turn"],
                replied_at=selected["replied_at"],
                run=run["id"],
                selected=selected["id"],
                observed_errors=0,
                simulated_errors=1,
                history_count=2,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_freeze_lost_before_write_only_retries_after_verified_absence(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    cid, submit = prepare(page, fdg_url)
    url = fdg_url + "/api/optimization"
    calls = []

    def lose_first(route):
        if route.request.method != "POST":
            route.continue_()
            return
        calls.append(route.request.post_data_json["operation"])
        if len(calls) == 1:
            route.abort()
        else:
            route.continue_()

    page.route(url, lose_first)
    with page.expect_response(url + "/creation-receipt") as check:
        submit.click()
    assert check.value.ok and check.value.json() == {
        "operation": calls[0],
        "run_id": None,
    }
    expect(page.locator("[data-opt-error]")).to_contain_text("未查到本次建任务回执")
    expect(submit).to_be_enabled()
    assert len(calls) == 1
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM opt_runs").fetchone()[0] == 0
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url == url
    ) as reply:
        submit.click()
    assert reply.value.ok and calls[0] == calls[1]
    run = reply.value.json()
    assert run["config"]["issue"] == {"id": cid, "version": 1}
    expect(page.locator(".opt-kicker").first).to_contain_text(run["id"])
    assert [x["id"] for x in request(page, fdg_url, "").json()["runs"]] == [run["id"]]
    fits(page)
