"""A reused receipt never completes an unrelated call without an explicit order ID."""

import json
from functools import partial
from pathlib import Path
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_order_handoff import INTENT, card, configure, contract_report
from tests.test_voice_quality import speech

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def inbound(page, board, idx, receipt):
    payload = dict(
        title=f"无编号退款来电 {idx}",
        external_id=f"local-request-{idx}",
        started_at=f"2026-05-12T08:0{idx}:00+08:00",
        duration_ms=4700,
        segments=[
            speech(200, 1200, "这笔订单申请退款。"),
            speech(1400, 2300, "已受理。", "agent"),
            speech(2600, 4200, "请核对退款进度。"),
        ],
        resolved=True,
        transferred=False,
        receipt=receipt,
    )
    page.goto(board + "/import")
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "refund.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    with page.expect_response("**/api/voice/calls") as sent:
        button(page, "导入通话").click()
    reply = sent.value
    assert reply.ok and reply.request.headers["x-tenant"] == "jc"
    raw = reply.json()
    assert (
        raw["receipt"] == receipt
        and raw["contract_version"] == 1
        and raw["external_id"] == payload["external_id"]
    )
    expect(page.get_by_text("请核对退款进度。", exact=True)).to_be_visible()
    return raw


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("origin", ["manual", "import"])
def test_two_calls_without_identifiers_must_not_share_one_business_receipt(
    logged_page, fdg_url, tmp_path, width, origin
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    first = inbound(page, board, 1, "RAW-101")
    second = inbound(
        page, board, 2, "ｒａｗ-１０１" if origin == "import" else "RAW-102"
    )
    assert first["project_id"] == second["project_id"]
    baseline = contract_report(page, second)
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round31-voice-{origin}-{width}"
    writes = []
    if origin == "import":
        configure(page, board)
    else:
        page.goto(board + "/flows/" + quote(INTENT))
        button(page, "使用示例流程").click()
        page.get_by_label("触发依据", exact=True).select_option("predicted")
        for _ in range(2):
            button(page, "删除第 1 步").click()
        with page.expect_response("**/flows/publish") as enabled:
            button(page, "启用流程").click()
        assert enabled.value.ok
        page.get_by_role("link", name="跟踪处理", exact=True).click()
    a, b = [card(page, row["title"]) for row in [first, second]]

    def register(row, target, value, code):
        target.get_by_role("textbox").fill(value)
        with page.expect_response("**/flows/work/" + row["id"]) as sent:
            button(target, "登记并继续").click()
        response = sent.value
        assert (
            response.request.headers["x-tenant"] == "jc"
            and response.request.post_data_json["value"] == value
        )
        writes.append(response.status)
        assert response.status == code, response.text()

    if origin == "manual":
        register(first, a, "MAN-81", 200)
        expect(a.locator("header .badge")).to_have_text("已满足本地条件")
        register(second, b, "ｍａｎ-８１", 409)
        expect(b.get_by_role("alert")).to_contain_text("其他订单")
        expect(b.get_by_role("textbox")).to_have_value("ｍａｎ-８１")
    else:
        expect(a.locator("header .badge")).to_have_text("待补充", timeout=1700)
        expect(a).to_contain_text("同一回执")
    expect(b.locator("header .badge")).to_have_text("待补充")
    fits_screen(page)
    b.scroll_into_view_if_needed()
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    with page.expect_response("**/flows/work?*") as reread:
        page.reload()
    response = reread.value.json()
    assert (
        response["active_version"] == 1
        and response["rule_version"] == 0
        and response["intent"] == INTENT
    )
    rows = {row["id"]: row for row in response["items"]}
    assert (
        rows[second["id"]]["facts"] == {}
        and rows[second["id"]]["result"]["status"] == "waiting"
    )
    expect(b.locator("header .badge")).to_have_text("待补充")
    if origin == "manual":
        register(second, b, "MAN-82", 200)
        page.reload()
        for target in (a, b):
            expect(target.locator("header .badge")).to_have_text("已满足本地条件")
    else:
        assert rows[first["id"]]["result"]["status"] == "waiting"
    fits_screen(page)
    with connect(tmp_path / "browser.sqlite3") as db:
        saved = db.execute(
            "SELECT count(*) FROM voice_work WHERE tenant='jc' AND call_id IN (?,?)",
            (first["id"], second["id"]),
        ).fetchone()[0]
        audit = db.execute(
            "SELECT count(*) FROM events WHERE action='voice.work.record' AND resource IN (?,?)",
            (first["id"], second["id"]),
        ).fetchone()[0]
        assert saved == audit == (2 if origin == "manual" else 0)
    page.goto(board)
    expect(page.get_by_role("link", name="导入通话", exact=True)).to_be_visible()
    assert contract_report(page, second) == baseline
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                width=width,
                origin=origin,
                calls=[first["id"], second["id"]],
                project=first["project_id"],
                tenant="jc",
                contract=1,
                flow=1,
                rule=0,
                posts=writes,
                saved=saved,
                audit=audit,
                reloaded_waiting=True,
                report_unchanged=True,
                total=baseline["total"],
            ),
            indent=2,
        )
    )


def receipt_queue(page, board, path, project, *, manual=False):
    from fdg.core import dump, now
    from tests.test_voice_work import workflow

    # Seed an existing single-step version, without a publish action.
    step = workflow()["steps"][-1]
    if manual:
        step["field"] = "核验凭证"
    definition = dump({"name": "退款回执核对", "trigger": "predicted", "steps": [step]})
    with connect(path, write=True) as db:
        db.execute(
            "INSERT INTO voice_flows VALUES ('jc',?,1,?,1,1,NULL)",
            (project, INTENT),
        )
        db.execute(
            "INSERT INTO voice_flow_versions VALUES ('jc',?,1,?,1,?,?,'fde')",
            (project, INTENT, definition, now()),
        )
    with page.expect_response("**/flows/work?*") as opened:
        page.goto(board + "/work/" + quote(INTENT))
    response = opened.value
    assert response.ok, response.text()
    return response


@pytest.mark.parametrize("width", [390, 1440])
def test_work_resume_withdraws_verified_status_when_new_call_reuses_receipt(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    first = inbound(page, board, 1, "RAW-101")
    opened = receipt_queue(
        page, board, tmp_path / "browser.sqlite3", first["project_id"]
    )
    old = card(page, first["title"])
    expect(old.locator("header .badge")).to_have_text("已满足本地条件")
    methods = []
    page.on(
        "request",
        lambda req: methods.append(req.method) if "/flows/work" in req.url else None,
    )
    page.evaluate("""() => {
        Object.defineProperty(document, 'hidden', {configurable:true, value:true});
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    other = logged_page(width=width)
    second = inbound(other, board, 2, "ｒａｗ-１０１")
    response = page.request.get(opened.url, headers={"X-Tenant": "jc"})
    assert response.ok
    data = response.json()
    assert data["total"] == opened.json()["total"] + 1
    rows = {row["id"]: row for row in data["items"]}
    for raw in (first, second):
        assert rows[raw["id"]]["result"]["status"] == "waiting"
    page.evaluate("""() => {
        delete document.hidden;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    expect(old.locator("header .badge")).to_have_text("待补充", timeout=2400)
    expect(card(page, second["title"])).to_contain_text("同一回执")
    assert methods == ["GET"]
    fits_screen(page)
    with page.expect_response("**/flows/work?*") as reload:
        page.reload()
    assert reload.value.json() == data
    expect(old.locator("header .badge")).to_have_text("待补充")
    assert methods == ["GET", "GET"]


@pytest.mark.parametrize("width", [390, 1440])
def test_work_list_timeout_retries_same_intent_without_losing_order_draft(
    logged_page, fdg_url, tmp_path, width
):
    from tests.next.test_voice_order_handoff import import_refund

    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    raw = import_refund(page, board, True)
    opened = receipt_queue(
        page, board, tmp_path / "browser.sqlite3", raw["project_id"], manual=True
    )
    current = card(page, raw["title"])
    selector = current.get_by_label("选择核验订单", exact=True)
    selector.select_option("2")
    current.get_by_role("textbox").fill("待核对-2002")
    page.clock.install()
    held = []
    page.route("**/flows/work?*", lambda route: held.append(route), times=1)
    with page.expect_request(opened.url):
        button(page, "刷新待办").click()
    expect(current).to_have_count(0)
    assert len(held) == 1 and held[0].request.method == "GET"
    page.clock.fast_forward(16_000)
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "超时", timeout=2000
    )
    retry = button(page, "重试")
    retry.focus()
    page.keyboard.press("Tab")
    page.keyboard.press("Shift+Tab")
    expect(retry).to_be_focused()
    assert retry.evaluate(
        "el=>el.getBoundingClientRect().height>=44 && getComputedStyle(el).outlineStyle!=='none'"
    )
    with page.expect_response(opened.url) as recovered:
        page.keyboard.press("Enter")
    assert recovered.value.ok and recovered.value.request.method == "GET"
    assert recovered.value.json() == opened.json()
    expect(selector).to_have_value("2")
    expect(current.get_by_role("textbox")).to_have_value("待核对-2002")
    selector.select_option("1")
    expect(current.get_by_role("textbox")).to_have_value("")
    fits_screen(page)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert not db.execute(
            "SELECT 1 FROM events WHERE action='voice.work.record' AND resource=?",
            (raw["id"],),
        ).fetchone()


@pytest.mark.parametrize("width", [390, 1440])
def test_flow_operation_never_looks_like_contact_data_on_save_and_retry(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    page.goto(page.url + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    title = page.get_by_label("流程名称", exact=True)
    title.fill("合成核验流程")
    # A valid UUIDv4 can have a phone-shaped run of digits in the last group.
    page.evaluate("""() => {
        const original = crypto.randomUUID.bind(crypto)
        crypto.randomUUID = () => original().slice(0, 24) + 'a13800138000'
    }""")
    requests = []
    codes = []

    def save(route):
        requests.append(route.request.post_data_json)
        response = route.fetch()
        codes.append(response.status)
        if len(codes) == 1 and response.ok:
            route.fulfill(status=503, json={"detail": "合成回执中断"})
        else:
            route.fulfill(response=response)

    page.route("**/flows/draft", save)
    for expected in [503, 200]:
        with page.expect_response("**/flows/draft") as result:
            button(page, "保存草稿").click()
        assert result.value.status == expected, result.value.text()
    expect(page.locator("[data-flow-status]")).to_have_text("已存草稿")
    assert requests[0] == requests[1] and codes == [200, 200]
    page.reload()
    expect(title).to_have_value("合成核验流程")
    title.fill("合成核验流程 13800138000")
    with page.expect_response("**/flows/draft") as rejected:
        button(page, "保存草稿").click()
    assert rejected.value.status == 422
    assert "个人联系方式" in rejected.value.json()["detail"]
    assert requests[2]["operation"] != requests[0]["operation"]
    page.reload()
    expect(title).to_have_value("合成核验流程")
    fits_screen(page)
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT revision,active_version FROM voice_flows WHERE tenant='jc' AND intent=?",
                (INTENT,),
            )
        ] == [(1, None)]
        assert (
            db.execute(
                "SELECT COUNT(*) FROM voice_flow_operations WHERE tenant='jc'"
            ).fetchone()[0]
            == 1
        )


def check_flow_feedback(page, message):
    status = page.get_by_role("status").filter(has_text=message)
    expect(status).to_be_visible()
    # Inspect immediately. A retrying count assertion can wait out a transient overlay.
    expect(status).to_be_in_viewport(ratio=1)
    for name in ["保存草稿", "启用流程", "暂停流程", "重新载入最新配置"]:
        action = button(page, name)
        if not action.count():
            continue
        assert action.evaluate("""el => {
            const r = el.getBoundingClientRect()
            const overlap = [...document.querySelectorAll('.toast')].some(t => {
                const b = t.getBoundingClientRect()
                return b.left < r.right && b.right > r.left && b.top < r.bottom && b.bottom > r.top
            })
            return !overlap && r.height >= 44 && r.top >= 0 && r.bottom <= innerHeight &&
                [r.top + 4, r.bottom - 4].every(y => {
                    const hit = document.elementFromPoint(r.left + r.width/2, y)
                    // Disabled buttons deliberately ignore pointer events in globals.css.
                    return el.disabled ? hit === el.parentElement : el.contains(hit)
                })
        }"""), name
    assert page.get_by_text(message, exact=True).count() == 1
    fits_screen(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_flow_feedback_keeps_actions_accessible_on_success_and_readback_failure(
    browser, logged_page, fdg_url, tmp_path, width, monkeypatch
):
    if width == 390:
        monkeypatch.setattr(
            browser, "new_context", partial(browser.new_context, has_touch=True)
        )
    page = logged_page(width=width, height=844)
    open_demo(page, fdg_url)
    page.goto(page.url + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    title = page.get_by_label("流程名称", exact=True)
    title.fill("合成核验流程")
    page.evaluate("window.scrollTo(0, document.documentElement.scrollHeight)")
    publish = button(page, "启用流程")
    with page.expect_response("**/flows/publish") as sent:
        if width == 390:
            publish.tap()
        else:
            publish.press("Enter")
    assert sent.value.ok and sent.value.request.headers["x-tenant"] == "jc"
    state = page.locator("[data-flow-status]")
    expect(state).to_have_text("已启用 v1")
    check_flow_feedback(page, "已启用流程 v1")
    expect(button(page, "暂停流程")).to_be_enabled()
    expect(page.get_by_role("link", name="跟踪处理", exact=True)).to_be_visible()

    page.reload()
    expect(state).to_have_text("已启用 v1")
    expect(title).to_have_value("合成核验流程")
    page.route(
        "**/flows",
        lambda route: route.fulfill(status=503, json={"detail": "合成目录回读中断"}),
        times=1,
    )
    pause = button(page, "暂停流程")
    pause.focus()
    with page.expect_response("**/flows/pause") as paused:
        page.keyboard.press("Enter")
    assert paused.value.ok
    expect(
        page.get_by_role("alert").filter(has_text="合成目录回读中断")
    ).to_be_in_viewport()
    check_flow_feedback(page, "流程已暂停")
    expect(state).to_have_text("待重新载入")
    expect(page.get_by_label("选择意图", exact=True)).to_be_disabled()
    expect(button(page, "保存草稿")).to_be_disabled()
    expect(page.get_by_role("link", name="跟踪处理", exact=True)).to_have_count(0)
    expect(page.get_by_text("修订 1 · 保存草稿不会影响当前启用版本")).to_have_count(0)
    expect(publish).to_be_disabled()
    retry = button(page, "重新载入最新配置")
    expect(retry).to_be_focused()
    assert retry.evaluate("el => getComputedStyle(el).outlineStyle !== 'none'")
    with page.expect_response("**/flows") as reloaded:
        page.keyboard.press("Enter")
    assert reloaded.value.ok and reloaded.value.request.method == "GET"
    expect(state).to_have_text("已暂停")
    expect(retry).to_have_count(0)
    expect(page.get_by_label("选择意图", exact=True)).to_be_enabled()
    expect(publish).to_be_enabled()
    page.reload()
    expect(state).to_have_text("已暂停")
    expect(title).to_have_value("合成核验流程")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT revision,active_version FROM voice_flows WHERE tenant='jc' AND intent=?",
                (INTENT,),
            )
        ] == [(2, None)]
