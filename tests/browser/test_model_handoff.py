"""Real model screens, isolated SQLite and an in-process synthetic adapter."""

import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg import cap_models
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.test_model_recovery_closure import API, EP

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
DEST = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def capture(page, tag, width):
    DEST.mkdir(exist_ok=True, parents=True)
    fits(page)
    page.screenshot(
        path=DEST / f"round12-model-{MODE}-{tag}-{width}.png",
        full_page=True,
        animations="disabled",
    )


def setup(page, base):
    go(page, base, "models/new", "登记模型与额度方案")
    page.get_by_label("资源名称").fill("合成判定器")
    page.locator("select[name=adapter]").select_option("openai_local")
    page.locator("input[name=model]").fill("offline-engine")
    page.locator("input[name=endpoint]").fill(EP)
    page.locator("select[name=unit]").select_option("tokens")
    page.get_by_label("本期总额").fill("1000")
    page.locator("[name=terms_confirmed]").check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(API)
    ) as saved:
        button(page, "保存资源").click()
    assert saved.value.ok, saved.value.text()
    expect(page.locator(".cap-plan").filter(has_text="合成判定器")).to_be_visible()
    return saved.value.json()["id"]


def ledger(tmp):
    with connect(tmp / "browser.sqlite3") as db:
        return [
            dict(x)
            for x in db.execute(
                "SELECT * FROM cap_ledger WHERE tenant='jc' ORDER BY rowid"
            )
        ]


@pytest.mark.parametrize("width", [390, 1440])
def test_model_lost_receipt_is_read_back_without_repeating_inference(
    logged_page, fdg_url, monkeypatch, tmp_path, width
):
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", EP)
    requests = []

    def local(plan, prompt):
        requests.append(prompt)
        return "合成输出不得落库", 27

    monkeypatch.setattr(cap_models, "_local_completion", local)
    admin = logged_page("admin", width=width)
    model = setup(admin, fdg_url)
    page = logged_page(width=width)
    go(page, fdg_url, "models/try", "单次试判")
    page.locator("select[name=model_id]").select_option(model)
    text = "合成预约正在等待确认。"
    page.locator("textarea").fill(text)

    attempts = []

    def lose(route):
        action = route.request.url.rsplit("/", 1)[-1]
        attempts.append((action, route.request.post_data_json))
        if len(attempts) > 1:
            route.continue_()
            return
        assert action == "infer"
        response = route.fetch()
        assert response.ok and response.json()["actual"] == 27
        route.fulfill(status=503, json={"detail": "合成回执中断"})

    page.route("**/models/*", lose)
    with page.expect_response("**/models/infer") as dropped:
        button(page, "执行并计量").click()
    assert dropped.value.status == 503
    expect(
        page.locator("[data-cap-errors]")
        .filter(has_text="合成回执中断")
        .or_(page.locator("#cap-answer").filter(has_text="已结算"))
        .first
    ).to_be_visible()
    if page.locator("[data-cap-errors]").inner_text().strip():
        with page.expect_response(
            lambda r: r.request.method == "POST" and "/models/" in r.url
        ):
            button(page, "执行并计量").click()
    assert requests == [text], "丢回执后一次试判被执行多次"
    assert attempts == [("infer", attempts[0][1]), ("receipt", attempts[0][1])]
    rows = ledger(tmp_path)
    assert len(rows) == 1 and rows[0]["status"] == "settled" and rows[0]["actual"] == 27
    rid = rows[0]["id"]
    answer = page.locator("#cap-answer")
    expect(answer).to_contain_text(rid)
    expect(answer).to_contain_text("27 Token")
    expect(answer).to_contain_text("未重复调用")
    expect(answer).not_to_contain_text("合成输出")
    expect(page.locator("textarea")).to_have_value(text)
    capture(page, "recovered", width)
    page.get_by_role("link", name="查看额度台账", exact=False).click()
    page.reload()
    expect(page.locator("tbody")).to_contain_text(rid)
    expect(page.locator("tbody")).to_contain_text("已结算")
    go(page, fdg_url, "models", "当前资源")
    expect(page.locator(".cap-plan").filter(has_text="合成判定器")).to_contain_text(
        "可用 973"
    )
    go(admin, fdg_url, "audit", "操作审计")
    admin.locator("input[name=q]").fill(rid)
    admin.locator("input[name=q]").press("Enter")
    expect(admin.get_by_text(rid, exact=True)).to_have_count(2)
    capture(admin, "audit", width)
    with connect(tmp_path / "browser.sqlite3") as db:
        audit = [
            tuple(x)
            for x in db.execute(
                "SELECT actor,action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ]
        assert audit == [("fde", "model.reserve"), ("fde", "model.settle")]


@pytest.mark.parametrize("width", [390, 1440])
def test_manual_reservation_lost_before_write_retries_only_after_confirmed_absence(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "models", "当前资源")
    page.get_by_label("样本数", exact=True).fill("4")
    button(page, "预检依赖与额度").click()
    attempts = []

    def interrupt(route):
        step = route.request.url.rsplit("/", 1)[-1]
        attempts.append((step, route.request.post_data_json))
        if len(attempts) <= 2:
            route.fulfill(status=503, json={"detail": "合成写入或回查中断"})
        else:
            route.continue_()

    page.route("**/models/*", interrupt)
    with page.expect_response("**/models/reserve") as first:
        button(page, "预留额度").click()
    assert first.value.status == 503
    expect(button(page, "核对预留结果")).to_be_visible(timeout=2500)
    assert not ledger(tmp_path)
    button(page, "核对预留结果").click()
    expect(button(page, "按原申请重试")).to_be_visible()
    assert not ledger(tmp_path)
    with page.expect_response("**/models/reserve") as retry:
        button(page, "按原申请重试").click()
    assert retry.value.request.post_data_json == first.value.request.post_data_json
    assert attempts == [
        (k, first.value.request.post_data_json)
        for k in ["reserve", "receipt", "receipt", "reserve"]
    ]
    expect(page.locator("tbody")).to_contain_text("待结算")
    rid = retry.value.json()["reservation"]
    expect(page.locator("tbody")).to_contain_text(rid)
    assert len(ledger(tmp_path)) == 1
    page.get_by_label("实际用量").fill("2")
    button(page, "结算").click()
    expect(page.locator("tbody")).to_contain_text("已结算")
    page.reload()
    expect(page.locator("tbody")).to_contain_text(rid)
    assert ledger(tmp_path)[0]["actual"] == 2
    capture(page, "manual", width)


@pytest.mark.parametrize("width", [390, 1440])
def test_timed_out_inference_found_beyond_first_page_and_reconciled_once(
    logged_page, fdg_url, monkeypatch, tmp_path, width
):
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", EP)
    calls = []

    def timeout(plan, prompt):
        calls.append(prompt)
        raise TimeoutError

    monkeypatch.setattr(cap_models, "_local_completion", timeout)
    admin = logged_page("admin", width=width)
    model = setup(admin, fdg_url)
    page = logged_page(width=width)
    go(page, fdg_url, "models/try", "单次试判")
    page.locator("select[name=model_id]").select_option(model)
    with page.expect_response("**/models/infer") as first:
        button(page, "执行并计量").click()
    assert first.value.json()["status"] == "unconfirmed" and len(calls) == 1
    rid = first.value.json()["reservation"]
    headers = first.value.request.headers
    for i in range(61):
        result = page.request.post(
            fdg_url + API + "/infer",
            headers={k: headers[k] for k in ["x-tenant", "x-csrf-token"]},
            data=dict(model_id="local-rules", operation_id=f"ok-{i}", text="未确认。"),
        )
        assert result.ok and result.json()["status"] == "settled"
    go(admin, fdg_url, "models/ledger", "预留与结算")
    expect(admin.locator("tbody tr")).to_have_count(60)
    expect(admin.locator("tbody")).not_to_contain_text(rid)
    button(admin, "下一页").click()
    expect(admin.locator("tbody")).to_contain_text(rid)
    button(admin, "上一页").click()
    button(admin, "只看待处理").click()
    row = admin.locator("tbody tr").filter(has_text=rid)
    expect(row).to_contain_text("待对账")
    expect(admin.locator("tbody tr")).to_have_count(1)
    assert (
        admin.locator(".table-wrap")
        .filter(has=row)
        .evaluate("(wrap) => wrap.scrollWidth <= wrap.clientWidth + 1")
    ), "管理员必须能直接看到状态和结算操作"
    capture(admin, "open", width)
    expect(page.locator("#cap-answer")).to_contain_text(rid)
    page.get_by_role("link", name="查看额度台账", exact=False).click()
    button(page, "只看待处理").click()
    expect(page.locator("tbody")).to_contain_text("管理员核实")
    expect(button(page, "结算")).to_have_count(0)
    admin.get_by_label("实际用量").fill("24")
    button(admin, "结算").click()
    expect(admin.get_by_text("暂无待处理记录。", exact=True)).to_be_visible()
    page.reload()
    expect(page.get_by_text("暂无待处理记录。", exact=True)).to_be_visible()
    button(page, "全部记录").click()
    button(page, "下一页").click()
    expect(page.locator("tbody tr").filter(has_text=rid)).to_contain_text("已结算")
    go(page, fdg_url, "models", "当前资源")
    expect(page.locator(".cap-plan").filter(has_text="合成判定器")).to_contain_text(
        "可用 976"
    )
    assert len(calls) == 1 and ledger(tmp_path)[0]["actual"] == 24
    go(admin, fdg_url, "audit", "操作审计")
    admin.locator("input[name=q]").fill(rid)
    admin.locator("input[name=q]").press("Enter")
    expect(admin.get_by_text(rid, exact=True)).to_have_count(3)


def test_no_response_to_model_lookup_eventually_allows_read_only_recovery(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    go(page, fdg_url, "models/try", "单次试判")
    page.clock.install()
    attempts = []
    stalled = []

    def interrupt(route):
        action = route.request.url.rsplit("/", 1)[-1]
        attempts.append(action)
        if len(attempts) == 1:
            assert route.fetch().json()["status"] == "settled"
            route.fulfill(status=503, json={"detail": "已记账，响应中断"})
        elif len(attempts) == 2:
            stalled.append(route)
        else:
            route.continue_()

    page.route("**/models/*", interrupt)
    with page.expect_request("**/models/receipt"):
        button(page, "执行并计量").click()
    expect(page.locator("#cap-answer")).to_contain_text("正在核对")
    page.clock.fast_forward(31000)
    expect(button(page, "核对试判结果")).to_be_visible(timeout=2500)
    assert len(stalled) == 1
    stalled[0].abort()
    expect(button(page, "执行并计量")).not_to_be_visible()
    assert attempts == ["infer", "receipt"] and len(ledger(tmp_path)) == 1
    button(page, "核对试判结果").click()
    expect(page.locator("#cap-answer")).to_contain_text("未重复调用")
    assert attempts == ["infer", "receipt", "receipt"] and len(ledger(tmp_path)) == 1
