"""Scoped rule details must remain navigable as other sources change."""

import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save
from tests.browser.test_graph_recovery_handoff import GRAPH, start
from tests.browser.test_target_binding_handoff import BIND, fill

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")


def import_rows(page, url, target, count, confirmed):
    go(page, url, "connections", "数据接入与工具")
    page.locator("#cap-source [name=target]").select_option(target)
    button(page, "填入示例").click()
    content = page.get_by_label("数据内容")
    row = json.loads(content.input_value())[int(confirmed)]
    rows = [
        dict(
            row,
            request_id=f"PAGE-{i:04}",
            target_instance_id=target,
            environment="test",
        )
        for i in range(count)
    ]
    content.fill(json.dumps(rows, ensure_ascii=False))
    button(page, "探测字段").click()
    with page.expect_response("**/imports/commit") as response:
        save(page)
    result = response.value.json()
    assert result["stats"]["requests"] == count
    assert result["stats"]["false_claims"] == (0 if confirmed else count)
    return result


@pytest.mark.parametrize("width", [390, 1440])
def test_graph_reopens_visible_impact_after_other_source_shrinks(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "connections/tools", "目标实例")
    fill(admin)
    with admin.expect_response(BIND) as response:
        button(admin, "绑定本地文件来源").click()
    target = response.value.json()["id"]
    page = logged_page(width=width)
    other = import_rows(page, fdg_url, target, 41, True)
    current = import_rows(page, fdg_url, "booking", 1, False)
    page.locator("[data-node=rule]").click()
    details = page.locator("[data-impact]")
    expect(details).to_contain_text("1–20 / 42")
    pages = []
    for offset in (20, 40):
        with page.expect_response(GRAPH) as step:
            button(page, "下一页").click()
        scope = step.value.json()["impact_scope"]
        assert scope["offset"] == offset and scope["global"] == 42
        assert scope["batch_id"] == current["id"] and scope["batch"] == 1
        pages.append(scope)
        expect(details).to_contain_text(f"{offset + 1}–{min(offset + 20, 42)} / 42")
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id=?", (target,)
            ).rowcount
            == 1
        )
    reads = []

    def collect(reply):
        if urlsplit(reply.url).path == "/api/capabilities/ontology":
            reads.append(reply)

    page.on("response", collect)
    with page.expect_response(GRAPH) as refreshed:
        button(page, "重新核对").click()
    scoped = refreshed.value.json()["impact_scope"]
    assert scoped["global"] == 1 and scoped["batch"] == scoped["domain"] == 1
    expect(details).to_contain_text("1–1 / 1", timeout=1800)
    page.remove_listener("response", collect)
    assert len(reads) == 2
    queries = [parse_qs(urlsplit(response.url).query) for response in reads]
    assert queries[0].pop("impact_offset") == ["40"]
    assert (
        queries[0]
        == queries[1]
        == {"sample_id": [current["first_sample"]], "batch": [current["id"]]}
    )
    recovered = reads[1].json()["impact_scope"]
    assert recovered["offset"] == 0 and len(recovered["items"]) == 1
    assert recovered["items"][0]["sample_id"] == current["first_sample"]
    expect(details.get_by_role("link", name="PAGE-0000")).to_have_count(1)
    expect(details).not_to_contain_text(target)
    expect(button(page, "上一页")).to_have_count(0)
    expect(button(page, "下一页")).to_have_count(0)
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    artifact = OUT / f"round34-graph-{MODE}-{width}"
    page.screenshot(
        path=artifact.with_suffix(".png"), full_page=True, animations="disabled"
    )
    page.locator("[name=tool]").select_option("alignment")
    with page.expect_response("**/tools/alignment/invoke") as invoked:
        button(page, "读取证据").click()
    result = invoked.value.json()
    assert invoked.value.request.post_data_json["sample_id"] == current["first_sample"]
    assert result["output"]["status_at_reply"] == "PENDING"
    assert not result["external_verified"] and result["external_calls"] == 0
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    page.reload()
    expect(page.locator("[name=selected]")).to_have_value(current["first_sample"])
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    page.locator("[data-node=rule]").click()
    expect(details).to_contain_text("1–1 / 1")
    with connect(path) as db:
        saved = db.execute(
            """SELECT b.target,s.meta ->> '$.environment',s.revision,l.sample
            FROM cap_imports b JOIN cap_links l ON b.id=l.batch AND b.tenant=l.tenant
            JOIN samples s ON s.id=l.sample AND s.tenant=l.tenant
            WHERE b.tenant='jc' AND b.id=? AND l.request_id='PAGE-0000'""",
            (current["id"],),
        ).fetchall()
        assert [tuple(r) for r in saved] == [
            ("booking", "test", 1, current["first_sample"])
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='tool.invoke'"
            ).fetchone()[0]
            == 1
        )
    artifact.with_suffix(".json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "target": target,
                "other": other["id"],
                "current": current,
                "pages": pages,
                "refreshed": scoped,
                "recovered": recovered,
                "saved": list(saved[0]),
                "tool": result,
            },
            ensure_ascii=False,
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("late", [False, True], ids=["retry", "switch"])
def test_graph_invalid_page_recovery_honors_newer_source_or_retries(
    logged_page, fdg_url, tmp_path, width, late
):
    admin = logged_page("admin", width=width)
    go(admin, fdg_url, "connections/tools", "目标实例")
    fill(admin)
    with admin.expect_response(BIND) as response:
        button(admin, "绑定本地文件来源").click()
    target = response.value.json()["id"]
    page = logged_page(width=width)
    other = import_rows(page, fdg_url, target, 20, True)
    current = import_rows(page, fdg_url, "booking", 1, False)
    page.locator("[data-node=rule]").click()
    details = page.locator("[data-impact]")
    expect(details).to_contain_text("1–20 / 21")

    def mode(value):
        with connect(tmp_path / "browser.sqlite3", write=True) as db:
            assert (
                db.execute(
                    "UPDATE targets SET mode=? WHERE tenant='jc' AND id=?",
                    (value, target),
                ).rowcount
                == 1
            )

    mode("io")
    held = []

    def recovery(req):
        return (
            urlsplit(req.url).path == "/api/capabilities/ontology"
            and "impact_offset" not in req.url
        )

    def pause(route):
        if recovery(route.request):
            held.append(route)
            page.evaluate("window.__impactHeld = true")
        else:
            route.continue_()

    page.route(GRAPH, pause, times=2)
    with page.expect_request(recovery):
        button(page, "下一页").click()
    page.wait_for_function("() => window.__impactHeld === true")
    (route,) = held
    prior = route.fetch()
    assert prior.ok and prior.json()["evidence"]["sample_id"] == current["first_sample"]
    assert prior.json()["impact_scope"]["global"] == 1
    if late:
        mode("full")
        page.locator("[name=batch]").select_option("")
        page.get_by_label("查询样本").fill("PAGE-0019")
        with page.expect_response(GRAPH) as switched:
            button(page, "查找").click()
        reply = switched.value.json()
        assert (
            reply["impact_scope"]["target_id"] == target
            and reply["impact_scope"]["global"] == 21
        )
        sid = reply["evidence"]["sample_id"]
        expect(page.locator("[data-node=receipt]")).to_contain_text("已确认")
        with page.expect_response(GRAPH):
            route.fulfill(response=prior)
        expect(page.locator("[data-graph-scope]")).to_contain_text(target)
        page.locator("[name=batch]").select_option(other["id"])
        with page.expect_response(GRAPH):
            button(page, "查找").click()
        expect(page.locator("[name=selected]")).to_have_value(sid)
        page.reload()
        expect(page.locator("[name=batch]")).to_have_value(other["id"])
        expect(page.locator("[name=selected]")).to_have_value(sid)
        expect(page.locator("[data-node=receipt]")).to_contain_text("已确认")
        page.locator("[data-node=rule]").click()
        expect(details).to_contain_text("本批次 20 笔")
        expect(details).to_contain_text("1–20 / 21")
    else:
        route.fulfill(status=503, json={"detail": "合成补读中断"})
        expect(page.locator("#cap-result")).to_contain_text("合成补读中断")
        expect(details).to_have_count(0)
        expect(button(page, "读取证据")).to_have_count(0)
        with page.expect_response(GRAPH) as retry:
            button(page, "重新核对").click()
        assert retry.value.url == prior.url
        expect(page.locator("[name=selected]")).to_have_value(current["first_sample"])
        expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
        page.locator("[data-node=rule]").click()
        expect(details).to_contain_text("1–1 / 1")
    fits(page)
    OUT.mkdir(exist_ok=True, parents=True)
    case = "switch" if late else "retry"
    artifact = OUT / f"round34-graph-{MODE}-{case}-{width}"
    page.screenshot(
        path=artifact.with_suffix(".png"), full_page=True, animations="disabled"
    )
    artifact.with_suffix(".json").write_text(
        json.dumps(
            {
                "initial": current["id"],
                "other": other["id"],
                "old_sample": current["first_sample"],
                "new_sample": page.locator("[name=selected]").input_value(),
                "active_batch": page.locator("[name=batch]").input_value(),
                "case": case,
                "impact": details.inner_text(),
            },
            ensure_ascii=False,
            indent=2,
        )
    )


def graph_capture(page, width, stage):
    fits(page)
    if not (path := os.getenv("FDG_GRAPH_SHOTS")):
        return
    folder = Path(path)
    folder.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=folder / f"{MODE}-{stage}-{width}.png",
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_graph_snapshot_tool_requires_same_source_until_read(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    batch = start(page, fdg_url)
    selected = page.locator("[name=selected]")
    sample = selected.input_value()
    tool = page.locator("[name=tool]")
    tool.select_option("receipts")
    page.reload()
    expect(tool).to_have_value("receipts")
    expect(selected).to_have_value(sample)
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    page.evaluate("scrollTo(0,0)")
    graph_capture(page, width, "overview")
    page.locator("[data-node=receipt]").focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-node=receipt]")).to_have_attribute(
        "aria-pressed", "true"
    )
    page.locator(".cap-graph-wrap").evaluate("el=>el.scrollIntoView({block:'start'})")
    graph_capture(page, width, "evidence")
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE targets SET config=json_set(config,'$.source','after-selection') "
                "WHERE tenant='jc' AND id='booking'"
            ).rowcount
            == 1
        )
    endpoint = "**/tools/receipts/invoke"
    with page.expect_response(endpoint) as stale:
        button(page, "读取证据").click()
    assert stale.value.status == 409
    expect(tool).to_have_value("")
    expect(page.locator("#cap-receipt")).to_be_empty()
    expect(page.locator("[data-cap-errors]")).to_contain_text("绑定")
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.invoke'"
            ).fetchone()[0]
            == 0
        )
    tool.select_option("receipts")
    with page.expect_response(endpoint) as current:
        button(page, "读取证据").click()
    assert current.value.ok
    actual = current.value.json()
    sent = current.value.request.post_data_json
    assert (
        sent["expected_binding"]
        != stale.value.request.post_data_json["expected_binding"]
    )
    assert sent["sample_id"] == actual["sample_id"] == sample
    assert sent["expected_binding"] == actual["binding_digest"]
    assert actual["tool_id"] == "receipts" and actual["external_calls"] == 0
    assert [x["status"] for x in actual["output"]["events"]] == ["PENDING", "CONFIRMED"]
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    page.reload()
    expect(selected).to_have_value(sample)
    expect(tool).to_have_value("receipts")
    expect(page.locator("#cap-receipt")).to_be_empty()
    with connect(path) as db:
        records = db.execute(
            "SELECT * FROM events WHERE tenant='jc' AND action='tool.invoke'"
        ).fetchall()
        assert len(records) == 1 and sample in str(tuple(records[0]))
        assert (
            db.execute(
                "SELECT sample FROM cap_links WHERE tenant='jc' AND batch=? AND request_id='A-1001'",
                (batch["id"],),
            ).fetchone()[0]
            == sample
        )
    controls = page.locator(
        ".cap-search input, .cap-search select, .cap-search button, "
        "#cap-result button, #cap-result select, .cap-graph-wrap a"
    )
    assert controls.count() >= 12
    for control in controls.all():
        box = control.bounding_box()
        assert box and box["height"] >= 44 and 0 <= box["x"] <= width - box["width"] + 1
    page.locator("[name=q]").focus()
    page.keyboard.press("Tab")
    expect(button(page, "查找")).to_be_focused()
    assert button(page, "查找").evaluate(
        "el=>getComputedStyle(el).outlineStyle!=='none'"
    )
    fits(page)


@pytest.mark.parametrize("fault", ["other_request", "timeout"])
def test_graph_recheck_rejects_unmatched_or_stalled_response(
    logged_page, fdg_url, tmp_path, fault
):
    page = logged_page(width=390)
    batch = start(page, fdg_url)
    selected = page.locator("[name=selected]")
    first = selected.input_value()
    second = selected.locator("option", has_text="A-1002").get_attribute("value")
    assert second and first != second
    with page.expect_response(GRAPH) as original:
        button(page, "重新核对").click()
    actual = original.value
    assert actual.ok and actual.json()["evidence"]["request_ref"] == "A-1001"
    expect(selected).to_have_value(first)
    payload = actual.json()
    headers = {"X-FDG-View": actual.headers["x-fdg-view"]}
    held = []
    page.clock.install()

    def interrupt(route):
        held.append(route)
        page.evaluate("console.debug('response-held')")
        if fault == "other_request":
            route.fulfill(json=payload, headers=headers)

    page.route(GRAPH, interrupt, times=1)
    with (
        page.expect_console_message(lambda m: m.text == "response-held"),
        page.expect_request(GRAPH) as read_request,
    ):
        selected.select_option(second)
    assert parse_qs(urlsplit(read_request.value.url).query)["batch"] == [batch["id"]]
    assert parse_qs(urlsplit(read_request.value.url).query)["sample_id"] == [second]
    if selected.count():
        assert selected.input_value() != second
    assert len(held) == 1
    if fault == "timeout":
        page.clock.fast_forward(16000)
    result = page.locator("#cap-result")
    expect(result).to_contain_text("未能核对当前请求", timeout=1800)
    expect(result).to_contain_text("超时" if fault == "timeout" else "不一致")
    expect(button(page, "读取证据")).to_have_count(0)
    expect(page.locator("[data-node]")).to_have_count(0)
    with page.expect_response(GRAPH) as retried:
        button(page, "重新核对").click()
    assert retried.value.url == read_request.value.url and retried.value.ok
    expect(selected).to_have_value(second)
    if fault == "timeout":
        held[0].fulfill(json=payload, headers=headers)
    expect(page.locator("[data-node=request]")).to_contain_text("A-1002")
    page.locator("[name=tool]").select_option("alignment")
    endpoint = "**/tools/alignment/invoke"
    with page.expect_response(endpoint) as receipt:
        button(page, "读取证据").click()
    assert receipt.value.json()["output"]["request_ref"] == "A-1002"
    expect(page.locator("#cap-receipt")).to_contain_text("CONFIRMED")
    page.reload()
    expect(selected).to_have_value(second)
    expect(page.locator("[data-node=receipt]")).to_contain_text("已确认")
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute("SELECT * FROM events WHERE action='tool.invoke'").fetchall()
        assert (
            len(rows) == 1
            and second in str(tuple(rows[0]))
            and first not in str(tuple(rows[0]))
        )


@pytest.mark.parametrize("fault", ["wrong_sample", "timeout"])
def test_graph_call_ignores_other_sample_or_stalled_tool(
    logged_page, fdg_url, tmp_path, fault
):
    page = logged_page(width=390)
    start(page, fdg_url)
    tool = page.locator("[name=tool]")
    tool.select_option("alignment")
    selected = page.locator("[name=selected]")
    first = selected.input_value()
    second = selected.locator("option", has_text="A-1002").get_attribute("value")
    endpoint = "**/tools/alignment/invoke"
    with page.expect_response(endpoint) as original:
        button(page, "读取证据").click()
    prior = original.value.json()
    assert prior["output"]["request_ref"] == "A-1001"
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    selected.select_option(second)
    expect(page.locator("[data-node=request]")).to_contain_text("A-1002")
    expect(tool).to_have_value("alignment")
    page.clock.install()
    held = []

    def interrupt(route):
        held.append(route)
        page.evaluate("console.debug('response-held')")
        if fault == "wrong_sample":
            route.fulfill(json=prior)

    page.route(endpoint, interrupt, times=1)
    with (
        page.expect_console_message(lambda m: m.text == "response-held"),
        page.expect_request(endpoint) as read_request,
    ):
        button(page, "读取证据").click()
    assert read_request.value.post_data_json["sample_id"] == second != first
    assert len(held) == 1
    if fault == "timeout":
        page.clock.fast_forward(16000)
    receipt = page.locator("#cap-receipt")
    expect(receipt).to_contain_text(
        "超时" if fault == "timeout" else "不一致", timeout=1800
    )
    expect(receipt).not_to_contain_text("PENDING")
    with page.expect_response(endpoint) as retry:
        button(page, "读取证据").click()
    assert retry.value.ok and retry.value.json()["output"]["request_ref"] == "A-1002"
    expect(receipt).to_contain_text("CONFIRMED")
    if fault == "timeout":
        held[0].fulfill(json=prior)
    expect(receipt).not_to_contain_text("PENDING")
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            "SELECT * FROM events WHERE action='tool.invoke' ORDER BY rowid"
        ).fetchall()
        assert (
            len(rows) == 2
            and first in str(tuple(rows[0]))
            and second in str(tuple(rows[1]))
        )


def test_graph_open_recovers_when_catalog_never_arrives(logged_page, fdg_url):
    page = logged_page(width=320)
    batch = start(page, fdg_url)
    sample = page.locator("[name=selected]").input_value()
    page.clock.install()
    held = []
    catalog = "**/api/capabilities/catalog"

    def stall(route):
        held.append(route)
        page.evaluate("console.debug('catalog-held')")

    page.route(catalog, stall, times=1)
    with (
        page.expect_console_message(lambda m: m.text == "catalog-held"),
        page.expect_request(catalog),
    ):
        page.reload()
    assert len(held) == 1
    assert held[0].fetch().ok
    page.clock.fast_forward(16000)
    expect(page.locator("#cap-result")).to_contain_text("超时", timeout=1800)
    expect(button(page, "读取证据")).to_have_count(0)
    with page.expect_response(catalog) as retry:
        button(page, "重新核对").click()
    assert retry.value.ok
    expect(page.locator("[name=batch]")).to_have_value(batch["id"])
    expect(page.locator("[name=selected]")).to_have_value(sample)
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    fits(page)
