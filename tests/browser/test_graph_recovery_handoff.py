"""Evidence must stay bound to the selected request and the current access scope."""

import json
import os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go, save
from tests.browser.test_result_access import grant, setup, tenant

DEST = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
GRAPH = "**/api/capabilities/ontology?*"


def capture(page, width, stage):
    fits(page)
    DEST.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=DEST / f"round16-graph-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


def start(page, url, target=None):
    go(page, url, "connections", "数据接入与工具")
    if target:
        page.locator("#cap-source select[name=target]").select_option(target)
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    with page.expect_response("**/imports/commit") as response:
        save(page)
    batch = response.value.json()
    assert batch["stats"]["requests"] == 3 and batch["stats"]["unknown"] == 1
    assert batch["stats"]["eligible"] == 2 and batch["stats"]["false_claims"] == 1
    page.locator("[name=selected]").select_option(label="预约 · A-1001")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    return batch


@pytest.mark.parametrize("width", [390, 1440])
def test_failed_selection_cannot_invoke_old_request_and_retries_exact_sample(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    batch = start(page, fdg_url)
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    selected = page.locator("[name=selected]")
    first = selected.input_value()
    second = selected.locator("option", has_text="A-1002").get_attribute("value")
    assert first != second
    page.route(
        GRAPH,
        lambda route: route.fulfill(status=503, json={"detail": "合成读取中断"}),
        times=1,
    )
    with page.expect_response(GRAPH) as response:
        selected.select_option(second)
    assert response.value.status == 503
    sent = parse_qs(urlsplit(response.value.url).query)
    assert sent["batch"] == [batch["id"]] and sent["sample_id"] == [second]
    expect(page.get_by_text("合成读取中断", exact=False).first).to_be_visible()
    expect(page.locator("[data-node=receipt]")).to_have_count(0, timeout=1000)
    expect(button(page, "读取证据")).to_have_count(0)
    capture(page, width, "interrupted")
    with page.expect_response(GRAPH) as retry:
        button(page, "重新核对").click()
    assert retry.value.ok and parse_qs(urlsplit(retry.value.url).query) == sent
    expect(selected).to_have_value(second)
    expect(page.locator("[data-node=receipt]")).to_contain_text("已确认")
    assert page.url.endswith("/" + second)
    page.locator("[name=tool]").select_option("alignment")
    with page.expect_response("**/tools/alignment/invoke") as invocation:
        button(page, "读取证据").click()
    response = invocation.value
    assert response.ok and response.request.post_data_json["sample_id"] == second
    result = response.json()
    assert result["external_calls"] == 0 and not result["external_verified"]
    assert result["output"]["status_at_reply"] == "CONFIRMED"
    assert result["output"]["request_ref"] == "A-1002"
    expect(page.locator("#cap-receipt")).to_contain_text("CONFIRMED")
    capture(page, width, "retry")
    page.reload()
    expect(selected).to_have_value(second)
    expect(page.locator("[data-node=request]")).to_contain_text("A-1002")
    with connect(tmp_path / "browser.sqlite3") as db:
        events = db.execute(
            "SELECT * FROM events WHERE tenant='jc' AND action='tool.invoke'"
        ).fetchall()
        assert (
            len(events) == 1
            and second in str(tuple(events[0]))
            and first not in str(tuple(events[0]))
        )
    page.locator("[name=batch]").select_option("")
    expect(button(page, "读取证据")).to_have_count(0)
    page.locator("[name=q]").fill("不存在的合成单")
    button(page, "查找").click()
    expect(page.locator("#cap-result")).to_contain_text("没有匹配")
    page.reload()
    expect(page.locator("#cap-result")).to_contain_text("没有匹配")
    expect(button(page, "读取证据")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_tool_refusal_refreshes_trace_impact_and_access_after_restoration(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    batch = start(page, fdg_url)
    sid = page.locator("[name=selected]").input_value()
    page.locator("[data-node=rule]").click()
    expect(page.locator("[data-impact]")).to_contain_text("本批次 2 笔")
    page.locator("[name=tool]").select_option("alignment")
    button(page, "读取证据").click()
    expect(page.locator("#cap-receipt")).to_contain_text("PENDING")
    path = tmp_path / "browser.sqlite3"
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE targets SET mode='io' WHERE id='booking' AND tenant='jc'"
            ).rowcount
            == 1
        )
    with page.expect_response("**/tools/alignment/invoke") as refused:
        button(page, "读取证据").click()
    assert refused.value.status in (403, 409)
    expect(
        page.locator("[data-node=rule], [data-node=receipt], [data-impact]")
    ).to_have_count(0, timeout=1600)
    expect(page.locator("#cap-result")).not_to_contain_text("事后可见")
    expect(page.locator("[name=selected]")).to_have_value(sid)
    expect(page.locator("[name=tool] option[value=alignment]")).to_have_count(0)
    expect(page.locator("[name=batch]")).not_to_contain_text("预约会话")
    capture(page, width, "restricted")
    with connect(path, write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE id='booking' AND tenant='jc'")
    with page.expect_response(GRAPH) as restored:
        button(page, "重新核对").click()
    assert (
        restored.value.ok
        and restored.value.json()["impact_scope"]["batch_id"] == batch["id"]
    )
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    expect(page.locator("[name=selected]")).to_have_value(sid)
    expect(page.locator("[name=tool] option[value=alignment]")).to_have_count(1)
    expect(page.locator("#cap-receipt")).to_be_empty()
    with connect(path) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='tool.invoke' AND tenant='jc'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("width", [390, 1440])
def test_return_to_result_graph_rechecks_grant_and_keeps_sample(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    source = setup(admin, fdg_url)
    page = logged_page(width=width)
    tenant(page, fdg_url)
    start(page, fdg_url, source)
    sid = page.locator("[name=selected]").input_value()
    expect(page.locator("[data-result-check]")).to_contain_text("待确认")
    button(admin, "停用结果读取").click()
    expect(button(admin, "恢复结果读取")).to_be_visible()
    # Headless Chromium keeps tabs visible. Deliver the same foreground event
    # and require a fresh server response from the actual temporary workspace.
    with page.expect_response(GRAPH, timeout=2200) as response:
        page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert response.value.ok and response.value.json()["evidence"]["mode"] == "io"
    expect(page.locator("[data-result-check]")).to_have_count(0)
    expect(page.locator("[name=selected]")).to_have_value(sid)
    expect(page.locator("#cap-result")).not_to_contain_text("待确认")
    with page.expect_download() as dl:
        button(page, "下载补证清单").click()
    (row,) = json.loads(dl.value.path().read_text())
    assert (
        row["sample_id"] == sid
        and row["request_id"] == "A-1001"
        and row["events"] == []
    )
    capture(page, width, "handoff")
    button(admin, "恢复结果读取").click()
    expect(button(admin, "停用结果读取")).to_be_visible()
    # A new grant cannot restore data collected against the previous version.
    with page.expect_response(GRAPH) as reread:
        button(page, "重新核对").click()
    assert reread.value.ok and "result_check" not in reread.value.json()["evidence"]
    expect(button(page, "下载补证清单")).to_be_visible()
    expect(page.locator("[data-result-check]")).to_have_count(0)
    expect(page.locator("[name=selected]")).to_have_value(sid)
    page.reload()
    expect(button(page, "下载补证清单")).to_be_visible()
    expect(page.locator("[data-result-check]")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_foreground_recheck_keeps_tool_choice_and_discards_late_receipt(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    start(page, fdg_url)
    tool = page.locator("[name=tool]")
    chosen = "receipts" if tool.input_value() == "alignment" else "alignment"
    tool.select_option(chosen)
    paused = []

    def delay(route):
        paused.append((route, route.fetch()))
        page.evaluate("() => { window.__graphReplyHeld = true }")

    page.route("**/tools/*/invoke", delay, times=1)
    with page.expect_request("**/tools/*/invoke"):
        button(page, "读取证据").click()
    with page.expect_response(GRAPH) as checked:
        page.evaluate("window.dispatchEvent(new Event('focus'))")
    assert (
        checked.value.ok and checked.value.json()["evidence"]["request_ref"] == "A-1001"
    )
    expect(tool).to_have_value(chosen, timeout=1200)
    # The graph read can finish before the independent invoke handler's fetch.
    # Keep that race, but require the actual held response before releasing it.
    page.wait_for_function("() => window.__graphReplyHeld === true", timeout=1200)
    ((route, reply),) = paused
    assert reply.ok and "PENDING" in reply.text()
    with page.expect_response("**/tools/*/invoke"):
        route.fulfill(response=reply)
    expect(page.locator("#cap-receipt")).to_be_empty()
    page.locator("[name=selected]").select_option(label="预约 · A-1002")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1002")
    expect(page.locator("#cap-receipt")).to_be_empty()


@pytest.mark.parametrize("width", [390, 1440])
def test_same_number_with_opposite_receipts_is_distinguishable_before_invocation(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    samples = {}
    for environment, status in (("test", "CONFIRMED"), ("production", "PENDING")):
        go(page, fdg_url, "connections", "数据接入与工具")
        button(page, "填入示例").click()
        content = page.locator("#cap-source [name=content]")
        record = json.loads(content.input_value())[0]
        record.update(request_id="SAME-1601", environment=environment)
        record["events"][0].update(status=status, environment=environment)
        record["events"][1].update(environment=environment)
        content.fill(json.dumps([record], ensure_ascii=False))
        button(page, "探测字段").click()
        with page.expect_response("**/imports/commit") as response:
            save(page)
        batch = response.value.json()
        assert batch["stats"]["false_claims"] == int(status == "PENDING")
        samples[environment] = batch["first_sample"]
    # Delay the opening read until after typing. Its wider result must neither
    # replace the draft nor be accepted as the receipt for the filtered search.
    opening = []

    def hold_opening(route):
        opening.append(route)
        page.evaluate("() => { window.__openingHeld = true }")

    page.route(GRAPH, hold_opening, times=1)
    with page.expect_request(GRAPH):
        go(page, fdg_url, "ontology", "本体与图谱")
    page.wait_for_function("() => window.__openingHeld === true")
    (unfiltered,) = opening
    listing = unfiltered.fetch()
    assert listing.ok and len(listing.json()["items"]) > 2
    query = page.get_by_label("查询样本")
    query.fill("SAME-1601")

    def submitted_search(reply):
        url = urlsplit(reply.url)
        return (
            reply.request.method == "GET"
            and url.path == "/api/capabilities/ontology"
            and parse_qs(url.query) == {"q": ["SAME-1601"]}
        )

    with page.expect_response(submitted_search) as response:
        with page.expect_response(GRAPH) as initial:
            unfiltered.fulfill(response=listing)
        assert not parse_qs(urlsplit(initial.value.url).query).get("q")
        expect(query).to_have_value("SAME-1601")
        expect(page.locator("[name=selected]")).to_have_count(0)
        button(page, "查找").click()
    assert response.value.ok and response.value.request.headers["x-tenant"] == "jc"
    assert len(response.value.json()["items"]) == 2
    assert {row["id"] for row in response.value.json()["items"]} == set(
        samples.values()
    )
    selected = page.locator("[name=selected]")
    expect(selected.locator("option")).to_have_count(2)
    labels = selected.locator("option").all_text_contents()
    assert len(set(labels)) == 2, labels
    audit = {}
    for env, expected in (("test", "CONFIRMED"), ("production", "PENDING")):
        (label,) = [s for s in labels if env in s and "booking" in s]
        selected.select_option(label=label)
        expect(page.locator("[data-graph-scope]")).to_contain_text(env)
        expect(selected).to_have_value(samples[env])
        page.locator("[name=tool]").select_option("alignment")
        with page.expect_response("**/tools/alignment/invoke") as invocation:
            button(page, "读取证据").click()
        result = invocation.value.json()
        assert invocation.value.request.post_data_json["sample_id"] == samples[env]
        assert result["output"]["status_at_reply"] == expected
        assert result["external_calls"] == 0
        expect(page.locator("#cap-receipt")).to_contain_text(expected)
        audit[env] = dict(
            sample=samples[env],
            status=expected,
            external_calls=result["external_calls"],
        )
    page.reload()
    expect(selected).to_have_value(samples["production"])
    expect(page.locator("[data-graph-scope]")).to_contain_text("production")
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    page.locator("[data-node=rule]").click()
    expect(page.locator("[data-impact]")).to_contain_text("同实例同环境 1 笔")
    expect(page.locator("[data-impact]")).to_contain_text("全局 2 笔")
    capture(page, width, "scope")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='tool.invoke'"
            ).fetchone()[0]
            == 2
        )
    (DEST / f"round16-graph-{MODE}-flow-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                request="SAME-1601",
                target="booking",
                calls=audit,
                impact=2,
                per_domain=1,
            ),
            indent=2,
        )
    )
