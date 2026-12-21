"""A closed browser page must not turn an unacknowledged charge into another call."""

import json

import pytest
from playwright.sync_api import expect

from fdg import cap_models
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_model_handoff import DEST, MODE, ledger, setup
from tests.test_model_recovery_closure import API, EP


def reopen(context, base, action):
    page = context.new_page()
    page.set_default_timeout(5000)
    if action == "infer":
        go(page, base, "models/try", "单次试判")
    else:
        go(page, base, "models", "当前资源")
    return page


def prepare(page, action, model, prompt):
    if action == "infer":
        page.locator("select[name=model_id]").select_option(model)
        page.locator("textarea").fill(prompt)
        return button(page, "执行并计量")
    page.get_by_label("样本数", exact=True).fill("4")
    button(page, "预检依赖与额度").click()
    return button(page, "预留额度")


def interrupt(page, action, model, prompt, *, committed):
    submit = prepare(page, action, model, prompt)
    attempts = []

    def lose(route):
        attempts.append(route.request.url.rsplit("/", 1)[-1])
        if committed and len(attempts) == 1:
            assert route.fetch().ok
        route.fulfill(status=503, json={"detail": "合成服务中断"})

    page.route("**/models/" + action, lose)
    page.route("**/models/receipt", lose)
    with page.expect_response("**/models/" + action) as sent:
        submit.click()
    label = "试判" if action == "infer" else "预留"
    expect(button(page, "核对" + label + "结果")).to_be_visible()
    assert attempts == [action, "receipt"] and sent.value.status == 503
    original = sent.value.request.post_data_json
    storage = page.evaluate("JSON.stringify([sessionStorage,localStorage])")
    assert prompt not in storage and model not in storage
    page.close()
    return original


def capture(page, label, width, **facts):
    path = DEST / f"round26-model-{MODE}-{label}-{width}"
    DEST.mkdir(exist_ok=True, parents=True)
    fits(page)
    page.screenshot(
        path=path.with_suffix(".png"), animations="disabled", full_page=True
    )
    path.with_suffix(".json").write_text(
        json.dumps(dict(tenant="jc", actor="fde", **facts), indent=2)
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("action", ["reserve", "infer"])
def test_model_closed_tab_recovers_receipt_without_another_application(
    logged_page, fdg_url, tmp_path, monkeypatch, action, width
):
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", EP)
    calls = []

    def local(plan, prompt):
        calls.append(prompt)
        return "不应恢复的旧回答", 27

    monkeypatch.setattr(cap_models, "_local_completion", local)
    model = (
        setup(logged_page("admin", width=width), fdg_url)
        if action == "infer"
        else "local-rules"
    )
    prompt = "合成预约号等待人工复核"
    first = logged_page(width=width)
    context = first.context
    page = reopen(context, fdg_url, action)
    first.close()
    original = interrupt(page, action, model, prompt, committed=True)
    rid = ledger(tmp_path)[0]["id"]
    requests = []
    context.on(
        "request",
        lambda req: (
            requests.append((req.url.rsplit("/", 1)[-1], req.post_data_json))
            if req.method == "POST" and API + "/" in req.url
            else None
        ),
    )
    resumed = reopen(context, fdg_url, action)
    # With no hint at all, re-entering the same application used to dispatch twice.
    if not resumed.locator("[data-model-recovery]").count():
        with resumed.expect_response("**/models/" + action):
            prepare(resumed, action, model, prompt).click()
    assert len(ledger(tmp_path)) == 1 and len(calls) == int(action == "infer"), (
        "重开后重填导致重复预留或重复调用"
    )
    panel = resumed.locator("[data-model-recovery]")
    expect(panel).to_contain_text(rid)
    expect(panel).to_contain_text("已结算" if action == "infer" else "待结算")
    expect(panel).not_to_contain_text("不应恢复的旧回答")
    assert requests == [
        (
            "receipt",
            {
                "kind": "inference" if action == "infer" else "manual",
                "operation_id": original["operation_id"],
            },
        )
    ]
    if action == "infer":
        expect(panel).to_contain_text("27 Token")
        expect(resumed.locator("textarea")).not_to_have_value(prompt)
    fits(resumed)
    panel.get_by_role("link", name="查看这笔台账").click()
    expect(resumed.locator(".cap-ledger tbody")).to_contain_text(rid)
    resumed.reload()
    expect(resumed.locator(".cap-ledger tbody")).to_contain_text(rid)
    if action == "reserve":
        resumed.get_by_label("实际用量").fill("2")
        button(resumed, "结算").click()
    expect(resumed.locator(".cap-ledger tbody")).to_contain_text("已结算")
    resumed.reload()
    expect(resumed.locator(".cap-ledger tbody")).to_contain_text("已结算")
    (row,) = ledger(tmp_path)
    assert row["id"] == rid and row["operation_id"] == original["operation_id"]
    assert row["actual"] == (27 if action == "infer" else 2)
    assert (
        row["model_id"] == model
        and row["actor_id"] == "fde"
        and row["completed_at"] >= row["created_at"]
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        events = [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ]
    assert events == ["model.reserve", "model.settle"]
    data = resumed.request.get(fdg_url + API, headers={"X-Tenant": "jc"}).json()
    plan = next(x for x in data["items"] if x["id"] == model)
    assert (
        plan["held"] == 0
        and plan["spent"] == row["actual"]
        and plan["available"] == plan["quota"] - row["actual"]
    )
    assert original["operation_id"] not in resumed.evaluate(
        "JSON.stringify([localStorage,sessionStorage])"
    )
    capture(
        resumed,
        action,
        width,
        reservation=rid,
        model=model,
        actual=row["actual"],
        held=0,
        available=plan["available"],
        events=events,
        mock_calls=len(calls),
        after_reopen=[x[0] for x in requests],
    )


@pytest.mark.parametrize("scenario", ["missing", "late", "different"])
def test_model_reentry_retries_same_operation_even_if_the_original_arrives_late(
    logged_page, fdg_url, tmp_path, scenario
):
    page = logged_page(width=390)
    ctx = page.context
    go(page, fdg_url, "models/try", "单次试判")
    original = interrupt(
        page, "infer", "local-rules", "原申请尚未确认", committed=False
    )
    resumed = reopen(ctx, fdg_url, "infer")
    panel = resumed.locator("[data-model-recovery]")
    expect(panel).to_contain_text("尚未查到原申请")
    expect(button(resumed, "执行并计量")).not_to_be_visible()
    assert not ledger(tmp_path)
    writes = []

    def race(route):
        writes.append(route.request.post_data_json)
        if scenario != "missing":
            assert route.fetch(post_data=original).json()["status"] == "settled"
        route.continue_()

    resumed.route("**/models/infer", race)
    button(resumed, "沿用原操作号").click()
    prompt = "另一段合成输入" if scenario == "different" else original["text"]
    with resumed.expect_response("**/models/infer") as result:
        prepare(resumed, "infer", "local-rules", prompt).click()
    assert result.value.status == (409 if scenario == "different" else 200)
    (row,) = ledger(tmp_path)
    assert row["operation_id"] == original["operation_id"] and writes == [
        original | {"text": prompt}
    ]
    if scenario == "different":
        expect(panel).to_contain_text(row["id"])
        expect(resumed.locator("#cap-answer")).to_contain_text("本次填写与原申请不同")
        expect(resumed.locator("textarea")).to_have_value(prompt)
        expect(button(resumed, "执行并计量")).not_to_be_visible()
    else:
        expect(resumed.locator("#cap-answer")).to_contain_text(row["id"])
        if scenario == "late":
            expect(resumed.locator("#cap-answer")).to_contain_text("未重复调用")
            assert result.value.json()["duplicate"]
    assert row["actual"] == 1 and row["status"] == "settled"
    capture(
        resumed,
        scenario,
        390,
        reservation=row["id"],
        status=result.value.status,
        attempts=len(writes),
        actual=row["actual"],
        preserved_id=True,
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_model_open_peer_checks_pending_charge_before_any_new_dispatch(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    ctx = page.context
    go(page, fdg_url, "models/try", "单次试判")
    peer = reopen(ctx, fdg_url, "infer")
    prompt = "这段合成输入只存在另一个标签页"
    peer.locator("textarea").fill(prompt)
    op = interrupt(page, "infer", "local-rules", "第一段合成输入", committed=True)
    (row,) = ledger(tmp_path)
    attempts = []

    def partial(route):
        attempts.append(route.request.url.rsplit("/", 1)[-1])
        if len(attempts) == 1 and attempts[0] == "receipt":
            response = route.fetch()
            data = response.json()
            assert data.pop("operation_id") == op["operation_id"]
            return route.fulfill(json=data)
        route.continue_()

    peer.route("**/models/*", partial)
    button(peer, "执行并计量").click()
    expect(button(peer, "重新核对原申请")).to_be_visible()
    expect(button(peer, "执行并计量")).not_to_be_visible()
    assert attempts == ["receipt"] and len(ledger(tmp_path)) == 1
    button(peer, "重新核对原申请").click()
    panel = peer.locator("[data-model-recovery]")
    expect(panel).to_contain_text(row["id"])
    expect(peer.locator("textarea")).to_have_value(prompt)
    assert attempts == ["receipt", "receipt"]
    capture(
        peer,
        "peer",
        width,
        first=row["id"],
        writes=0,
        lookups=2,
        stale_read_rejected=True,
    )
    button(peer, "已核对，继续").click()
    expect(peer.locator("textarea")).to_have_value(prompt)
    with peer.expect_response("**/models/infer") as result:
        button(peer, "执行并计量").click()
    assert result.value.ok and attempts == ["receipt", "receipt", "infer"]
    expect(peer.locator("#cap-answer")).to_contain_text(
        result.value.json()["reservation"]
    )
    rows = ledger(tmp_path)
    assert len(rows) == len({r["operation_id"] for r in rows}) == 2
    assert sum(r["actual"] for r in rows) == 2


@pytest.mark.parametrize("action", ["infer", "reserve"])
def test_unrelated_model_success_never_confirms_the_active_application(
    logged_page, fdg_url, tmp_path, action
):
    owner = logged_page(width=390)
    page = reopen(owner.context, fdg_url, action)
    submit = prepare(page, action, "local-rules", "只核对这一笔")
    attempts = []

    def unrelated(route):
        attempts.append(route.request.url.rsplit("/", 1)[-1])
        result = route.fetch()
        assert result.ok
        data = result.json()
        if len(attempts) <= 2:
            data.update(
                operation_id="another-operation", reservation="quota" + "x" * 20
            )
            if action == "infer":
                data["output"] = "他人回执不得呈现"
            return route.fulfill(json=data)
        route.fulfill(response=result)

    page.route("**/models/" + action, unrelated)
    page.route("**/models/receipt", unrelated)
    submit.click()
    verify = button(page, "核对试判结果" if action == "infer" else "核对预留结果")
    expect(verify).to_be_visible(timeout=1800)
    assert attempts == [action, "receipt"]
    expect(page.locator("body")).not_to_contain_text("他人回执不得呈现")
    expect(page.locator("body")).not_to_contain_text("quota" + "x" * 20)
    verify.click()
    (row,) = ledger(tmp_path)
    expect(page.locator("body")).to_contain_text(row["id"])
    assert attempts == [action, "receipt", "receipt"]
    assert len(ledger(tmp_path)) == 1
