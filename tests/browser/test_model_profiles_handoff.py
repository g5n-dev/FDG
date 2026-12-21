"""Configure from scratch, review a local model's suggestion and verify the actual dispatch."""

import os
import json
from pathlib import Path
import pytest
from playwright.sync_api import expect
from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.test_model_profiles_closure import ASR, CHAT, PNG, clip, gateway
from tests.test_model_recovery_closure import API


def shot(page, width, key):
    fits(page)
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    assert bool(page.locator('script[src*="/_next/"]').count()) == (mode == "next")
    path = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
    path.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=path / f"round61-profile-{mode}-{width}-{key}.png",
        full_page=True,
        animations="disabled",
    )


def save_profile(page, url):
    page.locator("[name=endpoint]").fill(url)
    page.locator("[name=terms_confirmed]").check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(API)
    ) as ack:
        button(page, "保存资源").click()
    assert ack.value.ok, ack.value.text()
    expect(page.locator(".cap-plan").first).to_be_visible()
    return ack.value.json()["id"]


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_assisted_profile_preview_and_real_media_receipt(
    logged_page, fdg_url, monkeypatch, tmp_path, width
):
    with gateway(monkeypatch) as server:
        admin = logged_page("admin", width=width)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        shot(admin, width, "entry")
        assert button(admin, "配置助手").count() == 1
        button(admin, "配置助手").click()
        admin.get_by_label("资源名称").fill("本地配置助手")
        admin.locator("input[name=model]").fill("draft-llm")
        admin.locator("[name=quota]").fill("10000")
        admin.locator("[name=unit]").select_option("tokens")
        agent = save_profile(admin, server.url + CHAT)
        assert not server.calls
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        task = admin.get_by_label("配置需求", exact=True)
        task.fill("语音转写，模型 whisper-1，按请求 600 次")
        button(admin, "解析到表单").click()
        expect(admin.locator("input[name=model]")).to_have_value("whisper-1")
        expect(admin.locator("[name=adapter]")).to_have_value("openai_transcription")
        expect(admin.locator("[name=quota]")).to_have_value("600")
        expect(admin.locator("[name=terms_confirmed]")).not_to_be_checked()
        admin.get_by_label("资源名称").fill("录音转写")
        speech = save_profile(admin, server.url + ASR)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        task.fill("请按五万 Token 设计一个看图质检方案")
        server.answer = json.dumps(
            {
                "model": "vision-v2",
                "name": "图文质检",
                "feature": "vision",
                "unit": "tokens",
                "quota": 50000,
            }
        )
        admin.locator("[name=assistant_id]").select_option(agent)
        with admin.expect_response("**/models/infer") as ack:
            button(admin, "调用助手并计量").click()
        assert ack.value.ok and ack.value.json()["actual"] == 37
        expect(admin.locator("[data-model-preview]")).to_contain_text("vision-v2")
        expect(admin.locator("[name=terms_confirmed]")).not_to_be_checked()
        expect(admin.locator("input[name=endpoint]")).to_have_value("")
        expect(admin.locator("input[name=model]")).to_have_value("vision-v2")
        with connect(tmp_path / "browser.sqlite3") as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM cap_models WHERE tenant='jc'"
                ).fetchone()[0]
                == 3
            )
        assert len(server.calls) == 1
        expect(admin.locator("[data-price]")).to_contain_text("可用 9,963 Token")
        shot(admin, width, "preview")
        # A change event on blur must not replace the button between
        # pointerdown and click. One click restores the pre-assistant draft.
        admin.locator("input[name=quota]").fill("7500")
        expect(admin.locator("[data-model-preview]")).to_contain_text("7500")
        button(admin, "撤销填入").click()
        expect(admin.locator("input[name=model]")).to_have_value("claim-rules")
        expect(admin.locator("input[name=quota]")).to_have_value("480")
        expect(button(admin, "解析到表单")).to_be_focused()
        task.fill("多模态，模型 vision-v2，Token Plan 50000，上下文 8192")
        button(admin, "解析到表单").click()
        expect(admin.locator("input[name=model]")).to_have_value("vision-v2")
        expect(admin.locator("[name=unit]")).to_have_value("tokens")
        expect(admin.locator("[name=quota]")).to_have_value("50000")
        admin.get_by_label("资源名称").fill("图文质检")
        vision = save_profile(admin, server.url + CHAT)
        admin.reload()
        expect(admin.locator(".cap-plan").filter(has_text="vision-v2")).to_contain_text(
            "50,000"
        )
        fde = logged_page(width=width)
        go(fde, fdg_url, "models/try", "单次试判")
        assert (
            fde.locator("select[name=model_id] option")
            .filter(has_text="draft-llm")
            .count()
            == 0
        )
        for mid, feature, name, mime, raw in [
            (speech, "transcribe", "case.wav", "audio/wav", clip()),
            (vision, "vision", "case.png", "image/png", PNG),
        ]:
            fde.locator("select[name=model_id]").select_option(mid)
            expect(fde.locator("[name=capability]")).to_have_value(feature)
            fde.locator("textarea").fill("合成质检输入")
            fde.locator("input[type=file]").set_input_files(
                {"name": name, "mimeType": mime, "buffer": raw}
            )
            server.answer = "合成结果 " + feature
            with fde.expect_response("**/models/infer") as receipt:
                button(fde, "执行并计量").click()
            assert receipt.value.ok
            result = receipt.value.json()
            expect(fde.locator("#cap-answer")).to_contain_text(server.answer)
            assert result["model_id"] == mid and result["actual"] == (
                37 if mid == vision else 1
            )
            shot(fde, width, feature)
            fde.reload()
            expect(fde.locator("#cap-infer")).to_be_visible()
        assert [x[0] for x in server.calls] == [CHAT, ASR, CHAT]
        go(fde, fdg_url, "models/ledger", "预留与结算")
        fde.reload()
        expect(fde.locator("tbody")).to_contain_text(result["reservation"])
        with connect(tmp_path / "browser.sqlite3") as db:
            assert [
                tuple(row)
                for row in db.execute(
                    "SELECT actor_id,model_id,status,actual FROM cap_ledger WHERE tenant='jc' ORDER BY rowid"
                )
            ] == [
                ("admin", agent, "settled", 37),
                ("fde", speech, "settled", 1),
                ("fde", vision, "settled", 37),
            ]
        fits(fde)


def test_offline_gateway_proposal_is_editable_before_real_save(
    logged_page, fdg_url, monkeypatch
):
    from tests.test_mock_model_gateway import gateway as demo_gateway

    with demo_gateway(monkeypatch) as demo:
        admin = logged_page("admin", width=390)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        button(admin, "配置助手").click()
        admin.get_by_label("资源名称").fill("本机模拟助手")
        admin.locator("input[name=model]").fill("fdg-demo-agent")
        agent = save_profile(admin, demo.url + CHAT)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        admin.locator("[name=assistant_id]").select_option(agent)
        task = admin.get_by_label("配置需求", exact=True)
        task.fill("配置一个图文模型")
        button(admin, "调用助手并计量").click()
        expect(admin.locator("[data-agent-result]")).to_contain_text("未得到可用配置")
        expect(admin.locator("input[name=model]")).to_have_value("claim-rules")
        task.fill("帮我生成多模态大模型配置，50000 Token")
        button(admin, "调用助手并计量").click()
        expect(admin.locator("[data-model-preview]")).to_contain_text("fdg-demo-vision")
        admin.locator("input[name=quota]").fill("7500")
        expect(admin.locator("[data-model-preview]")).to_contain_text("7500")
        vision = save_profile(admin, demo.url + CHAT)
        fde = logged_page(width=390)
        go(fde, fdg_url, "models/try", "单次试判")
        fde.locator("[name=model_id]").select_option(vision)
        fde.locator("textarea").fill("合成图文请求")
        fde.locator("input[type=file]").set_input_files(
            {"name": "synthetic.png", "mimeType": "image/png", "buffer": PNG}
        )
        button(fde, "执行并计量").click()
        expect(fde.locator("#cap-answer")).to_contain_text("模拟")
        go(fde, fdg_url, "models", "当前资源")
        expect(
            fde.locator(".cap-plan").filter(has_text="fdg-demo-vision")
        ).to_contain_text("可用 7,463")
        fits(fde)


def test_lost_agent_reply_only_recovers_cost_and_never_reapplies(
    logged_page, fdg_url, monkeypatch
):
    with gateway(monkeypatch) as server:
        admin = logged_page("admin", width=390)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        button(admin, "配置助手").click()
        admin.get_by_label("资源名称").fill("本地助手")
        admin.locator("input[name=model]").fill("test-agent")
        agent = save_profile(admin, server.url + CHAT)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        server.answer = json.dumps({"feature": "transcribe", "model": "not-applied"})

        def lose(route):
            assert route.fetch().ok
            route.abort()

        admin.route("**/models/infer", lose, times=1)
        admin.locator("[name=assistant_id]").select_option(agent)
        task = admin.get_by_label("配置需求", exact=True)
        task.fill("语音转写，200 次")
        button(admin, "调用助手并计量").click()
        expect(button(admin, "核对助手回执")).to_be_visible()
        task.fill("多模态，模型 manual-v1，Token Plan 2000")
        button(admin, "解析到表单").click()
        expect(button(admin, "核对助手回执")).to_be_visible()
        expect(button(admin, "调用助手并计量")).to_be_disabled()
        button(admin, "核对助手回执").click()
        expect(admin.locator("[data-agent-result]")).to_contain_text("已核对用量")
        expect(admin.locator("input[name=model]")).to_have_value("manual-v1")
        expect(admin.locator("[data-price]")).to_contain_text("可用 479 次请求")
        assert len(server.calls) == 1
        admin.reload()
        expect(admin.locator("input[name=model]")).to_have_value("claim-rules")
        expect(button(admin, "核对助手回执")).to_have_count(0)


def test_unreceived_agent_request_retries_same_operation_only_on_explicit_click(
    logged_page, fdg_url, monkeypatch
):
    with gateway(monkeypatch) as server:
        admin = logged_page("admin", width=390)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        button(admin, "配置助手").click()
        admin.get_by_label("资源名称").fill("离线助手")
        admin.locator("input[name=model]").fill("test-agent")
        agent = save_profile(admin, server.url + CHAT)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        server.answer = json.dumps({"feature": "vision", "model": "review-vision"})
        seen = []
        admin.on(
            "request",
            lambda request: (
                seen.append(request.post_data_json["operation_id"])
                if request.url.endswith("/models/infer")
                else None
            ),
        )
        admin.route("**/models/infer", lambda route: route.abort(), times=1)
        admin.locator("[name=assistant_id]").select_option(agent)
        task = admin.get_by_label("配置需求", exact=True)
        task.fill("多模态，5000 Token")
        button(admin, "调用助手并计量").click()
        expect(button(admin, "核对助手回执")).to_be_visible()
        admin.reload()
        button(admin, "核对助手回执").click()
        expect(button(admin, "沿用原操作号")).to_be_visible()
        assert len(seen) == 1 and not server.calls
        button(admin, "沿用原操作号").click()
        expect(task).to_have_value("")
        admin.locator("[name=assistant_id]").select_option(agent)
        task.fill("多模态，5000 Token")
        assert len(seen) == 1 and not server.calls
        button(admin, "调用助手并计量").click()
        expect(admin.locator("[data-model-preview]")).to_contain_text("review-vision")
        expect(admin.locator("[data-price]")).to_contain_text("可用 479 次请求")
        assert len(seen) == 2 and seen[0] == seen[1] and len(server.calls) == 1


def transition_shot(page, width, step):
    fits(page)
    mode = os.environ.get("FDG_TEST_FRONTEND", "native")
    assert bool(page.locator('script[src*="/_next/"]').count()) == (mode == "next")
    if path := os.getenv("FDG_PROFILE_TRANSITION_SHOTS"):
        page.screenshot(
            path=Path(path) / f"{step}-{mode}-{width}.png",
            full_page=True,
            animations="disabled",
        )


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_profile_switch_requires_new_identity_before_transcription(
    logged_page, fdg_url, monkeypatch, tmp_path, width
):
    from tests.test_mock_model_gateway import gateway as demo_gateway

    with demo_gateway(monkeypatch) as demo:
        admin = logged_page("admin", width=width)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        task = admin.get_by_label("配置需求", exact=True)
        model = admin.locator("input[name=model]")
        revision = admin.locator("input[name=revision]")
        endpoint = admin.locator("input[name=endpoint]")
        ref = admin.locator("input[name=credential_ref]")
        terms = admin.locator("[name=terms_confirmed]")
        button(admin, "多模态").click()
        admin.get_by_label("资源名称").fill("合成质检")
        model.fill("fdg-demo-vision")
        revision.fill("7")
        task.fill("按请求 600 次")
        button(admin, "解析到表单").click()
        expect(model).to_have_value("fdg-demo-vision")
        expect(revision).to_have_value("7")
        endpoint.fill(demo.url + CHAT)
        ref.fill("FDG_CRED_JC_SYNTHETIC")
        terms.check()
        task.fill('{"feature":"transcribe","unit":"requests","quota":600}')
        button(admin, "解析到表单").press("Enter")
        expect(admin.locator("[name=adapter]")).to_have_value("openai_transcription")
        transition_shot(admin, width, "change")
        assert (model.input_value(), revision.input_value()) == ("", "1")
        expect(endpoint).to_have_value("")
        expect(ref).to_have_value("")
        expect(terms).not_to_be_checked()
        expect(admin.locator("[data-model-preview]")).to_contain_text("未填写")
        button(admin, "撤销填入").click()
        expect(model).to_have_value("fdg-demo-vision")
        expect(revision).to_have_value("7")
        expect(endpoint).to_have_value("")
        expect(ref).to_have_value("")
        expect(terms).not_to_be_checked()
        button(admin, "语音转写").press("Enter")
        expect(button(admin, "语音转写")).to_be_focused()
        jump = button(admin, "填写模型标识")
        expect(jump).to_be_visible()
        assert jump.bounding_box()["height"] >= 44
        jump.press("Enter")
        expect(model).to_be_focused()
        expect(model).to_have_value("")
        expect(revision).to_have_value("1")
        endpoint.fill(demo.url + ASR)
        terms.check()
        button(admin, "保存资源").click()
        expect(model).to_be_focused()
        with connect(tmp_path / "browser.sqlite3") as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='model.register'"
                ).fetchone()[0]
                == 0
            )
        task.fill("语音转写，模型 fdg-demo-asr，版本 2，按请求 600 次")
        button(admin, "解析到表单").click()
        expect(model).to_have_value("fdg-demo-asr")
        expect(revision).to_have_value("2")
        expect(terms).not_to_be_checked()
        mid = save_profile(admin, demo.url + ASR)
        fde = logged_page(width=width)
        go(fde, fdg_url, "models/try", "单次试判")
        fde.locator("[name=model_id]").select_option(mid)
        expect(fde.locator("[name=capability]")).to_have_value("transcribe")
        fde.locator("input[type=file]").set_input_files(
            {"name": "case.wav", "mimeType": "audio/wav", "buffer": clip()}
        )
        with fde.expect_response("**/models/infer") as receipt:
            button(fde, "执行并计量").click()
        assert receipt.value.ok
        reply = receipt.value.json()
        assert (reply["model_id"], reply["actual"], reply["status"]) == (
            mid,
            1,
            "settled",
        )
        expect(fde.locator("#cap-answer")).to_contain_text("语音请求已收到")
        rid = reply["reservation"]
        go(fde, fdg_url, "models/ledger", "预留与结算")
        fde.reload()
        expect(fde.locator(".cap-ledger")).to_contain_text(rid)
        transition_shot(fde, width, "receipt")
        go(fde, fdg_url, "models", "当前资源")
        fde.reload()
        expect(
            fde.locator(".cap-plan").filter(has_text="fdg-demo-asr")
        ).to_contain_text("可用 599")
        with connect(tmp_path / "browser.sqlite3") as db:
            spec = json.loads(
                db.execute(
                    "SELECT spec FROM cap_models WHERE tenant='jc' AND id=?", (mid,)
                ).fetchone()[0]
            )
            assert (
                spec["model"],
                spec["revision"],
                spec["endpoint"],
                spec["unit"],
                spec["quota"],
            ) == ("fdg-demo-asr", "2", demo.url + ASR, "requests", 600)
            assert [
                tuple(row)
                for row in db.execute(
                    "SELECT tenant,actor_id,id,model_id,status,actual FROM cap_ledger"
                )
            ] == [("jc", "fde", rid, mid, "settled", 1)]
            assert [
                row[0]
                for row in db.execute(
                    "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY rowid",
                    (rid,),
                )
            ] == ["model.reserve", "model.settle"]


@pytest.mark.parametrize("change", ["adapter", "feature", "model", "draft", "rule"])
def test_profile_identity_does_not_inherit_foreign_revision(
    logged_page, fdg_url, change
):
    admin = logged_page("admin", width=390)
    go(admin, fdg_url, "models/new", "登记模型与额度方案")
    model = admin.locator("input[name=model]")
    version = admin.locator("input[name=revision]")
    task = admin.get_by_label("配置需求", exact=True)
    if change == "rule":
        task.fill('{"revision":"7","quota":501}')
        button(admin, "解析到表单").click()
        assert version.input_value() == "1"
        expect(admin.locator("[name=quota]")).to_have_value("480")
        expect(admin.locator("[data-local-result]")).to_contain_text("内置")
        return
    button(admin, "配置助手").click()
    model.fill("assistant-a")
    version.fill("7")
    admin.locator("[name=terms_confirmed]").check()
    if change == "adapter":
        admin.locator("[name=adapter]").select_option("openai_transcription")
    elif change == "feature":
        admin.locator("[name=feature]").select_option("vision")
    elif change == "model":
        model.fill("assistant-b")
    else:
        task.fill('{"model":"assistant-b"}')
        button(admin, "解析到表单").click()
    switched = change in {"feature", "adapter"}
    assert (model.input_value(), version.input_value()) == (
        "" if switched else "assistant-b",
        "1",
    )
    expect(admin.locator("[name=terms_confirmed]")).not_to_be_checked()
    expect(admin.locator("[name=purpose]")).to_have_value(
        "batch" if switched else "interactive"
    )
    fits(admin)


def test_partial_agent_suggestion_clears_wrong_model_and_keeps_plan_identity(
    logged_page, fdg_url, monkeypatch
):
    with gateway(monkeypatch) as server:
        admin = logged_page("admin", width=390)
        agents = []
        for quota in [100, 250]:
            go(admin, fdg_url, "models/new", "登记模型与额度方案")
            button(admin, "配置助手").click()
            admin.get_by_label("资源名称").fill("同名助手")
            admin.locator("input[name=model]").fill("draft-llm")
            admin.locator("input[name=quota]").fill(str(quota))
            agents.append(save_profile(admin, server.url + CHAT))
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        button(admin, "多模态").click()
        admin.locator("input[name=model]").fill("vision-v2")
        admin.locator("[name=revision]").fill("7")
        server.answer = json.dumps({"feature": "transcribe", "quota": 600})
        admin.locator("[name=assistant_id]").select_option(agents[1])
        admin.get_by_label("配置需求", exact=True).fill("换成语音转写，600 次")
        with admin.expect_response("**/models/infer") as ack:
            button(admin, "调用助手并计量").click()
        assert ack.value.ok and ack.value.json()["model_id"] == agents[1]
        expect(admin.locator("[data-agent-result]")).to_contain_text("已填入助手建议")
        assert admin.locator("input[name=model]").input_value() == ""
        expect(admin.locator("[name=revision]")).to_have_value("1")
        expect(admin.locator("[name=quota]")).to_have_value("600")
        expect(admin.locator("[data-price]")).to_contain_text("可用 249 次请求")
        admin.locator("[name=assistant_id]").select_option(agents[0])
        expect(admin.locator("[data-price]")).to_contain_text(agents[0])
        assert agents[1] in admin.locator("[data-agent-result]").inner_text()
        transition_shot(admin, 390, "agent")
        for mid, quota in zip(agents, [100, 250], strict=True):
            option = admin.locator(f'[name=assistant_id] option[value="{mid}"]')
            expect(option).to_contain_text(mid)
            expect(option).to_contain_text(f"{quota} 次请求")
        assert len(server.calls) == 1
        fits(admin)


@pytest.mark.parametrize(
    "width,field",
    [
        (390, "revision"),
        (1440, "revision"),
        (390, "max_cents_per_call"),
        (390, "name"),
        (390, "context"),
        (390, "purpose"),
        (390, "expires_at"),
        (390, "duplicate"),
        (390, "interrupted"),
    ],
)
def test_registration_rechecks_original_plan_without_a_second_save(
    logged_page, fdg_url, monkeypatch, tmp_path, width, field
):
    with gateway(monkeypatch) as server:
        admin = logged_page("admin", width=width)
        go(admin, fdg_url, "models/new", "登记模型与额度方案")
        mode = os.getenv("FDG_TEST_FRONTEND", "native")
        assert bool(admin.locator('script[src*="/_next/"]').count()) == (mode == "next")
        admin.get_by_label("配置需求", exact=True).fill(
            "多模态，模型 demo-vision，版本 7，额度 500 分，单次费用上限 7 分"
        )
        button(admin, "解析到表单").click()
        admin.get_by_label("资源名称").fill("合成图文质检")
        admin.locator("[name=endpoint]").fill(server.url + CHAT)
        admin.locator("[name=terms_confirmed]").check()
        writes, reads = [], []

        def readback(route):
            if route.request.method == "POST":
                writes.append(route.request.post_data_json)
                route.continue_()
                return
            response = route.fetch()
            data = response.json()
            (row,) = [item for item in data["items"] if item["name"] == "合成图文质检"]
            assert row["revision"] == "7" and row["max_cents_per_call"] == 7
            reads.append(row["id"])
            if len(reads) == 1:
                if field == "interrupted":
                    route.fulfill(status=503, json={"detail": "合成读取中断"})
                    return
                if field == "duplicate":
                    data["items"].append(dict(row))
                else:
                    row[field] = {
                        "revision": "6",
                        "max_cents_per_call": 1,
                        "name": "合成旧方案",
                        "context": 2048,
                        "purpose": "interactive",
                        "expires_at": "2030-01-01T00:00:00.000Z",
                    }[field]
            route.fulfill(
                status=200,
                headers={"x-fdg-view": response.headers["x-fdg-view"]},
                json=data,
            )

        admin.route(fdg_url + API, readback)
        with admin.expect_response(
            lambda r: r.request.method == "POST" and r.url.endswith(API)
        ) as saved:
            button(admin, "保存资源").click()
        assert saved.value.ok
        mid = saved.value.json()["id"]
        admin.wait_for_function(
            "() => document.querySelector('.cap-plan, [data-registration-retry]') || "
            "document.querySelector('[data-cap-errors]')?.textContent"
        )
        if field == "revision" and (folder := os.getenv("FDG_REGISTRATION_SHOTS")):
            admin.screenshot(
                path=Path(folder) / f"{mode}-{width}.png",
                animations="disabled",
                full_page=True,
            )
        assert admin.url.endswith("#models/new") and reads == [mid]
        expect(button(admin, "保存资源")).to_have_count(0)
        retry = button(admin, "核对登记结果")
        expect(retry).to_be_visible(timeout=1800)
        expect(retry).to_be_focused()
        assert "未保存" not in admin.locator("[data-model-preview]").inner_text()
        assert retry.bounding_box()["height"] >= 44
        expect(admin.locator("[data-registration-status]")).to_contain_text(mid)
        expect(admin.locator("[data-registration-status]")).to_contain_text("版本 7")
        expect(admin.locator("[data-registration-status]")).to_contain_text("7 分")
        expect(admin.locator("[name=revision]")).to_be_disabled()
        expect(button(admin, "撤销填入")).to_be_disabled()
        fits(admin)
        retry.press("Enter")
        card = admin.locator(".cap-plan").filter(has_text=mid)
        expect(card).to_contain_text("版本 7")
        admin.reload()
        expect(card).to_contain_text("合成图文质检")
        assert reads[:2] == [mid, mid] and len(writes) == 1 and not server.calls
        with connect(tmp_path / "browser.sqlite3") as db:
            assert (
                db.execute(
                    "SELECT count(*) FROM events WHERE action='model.register' AND tenant='jc'"
                ).fetchone()[0]
                == 1
            )
            spec = json.loads(
                db.execute(
                    "SELECT spec FROM cap_models WHERE id=? AND tenant='jc'", (mid,)
                ).fetchone()[0]
            )
            assert (spec["revision"], spec["max_cents_per_call"]) == ("7", 7)
        fits(admin)


def test_lost_registration_ack_offers_only_a_list_read(logged_page, fdg_url, tmp_path):
    page = logged_page(width=390)
    go(page, fdg_url, "models/new", "登记模型与额度方案")
    page.get_by_label("资源名称").fill("初次合成登记")
    ids = []

    def lose(route):
        response = route.fetch()
        assert response.ok
        ids.append(response.json()["id"])
        route.fulfill(status=503, json={"detail": "合成登记回包中断"})

    page.route(fdg_url + API, lose, times=1)
    button(page, "保存资源").click()
    expect(page.locator("[data-registration-status]")).to_contain_text("未取得登记凭证")
    expect(button(page, "保存资源")).to_have_count(0)
    button(page, "查看当前资源").press("Enter")
    expect(page.locator(".cap-plan").filter(has_text=ids[0])).to_contain_text(
        "初次合成登记"
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='model.register' AND tenant='jc'"
            ).fetchone()[0]
            == 1
        )


@pytest.mark.parametrize("source", ["中文", "JSON", "助手"])
def test_partial_fee_suggestion_cannot_disappear_on_token_save(
    logged_page, fdg_url, monkeypatch, source
):
    with gateway(monkeypatch) as server:
        page = logged_page("admin", width=390)
        go(page, fdg_url, "models/new", "登记模型与额度方案")
        if source == "助手":
            button(page, "配置助手").click()
            page.get_by_label("资源名称").fill("合成助手")
            page.locator("[name=model]").fill("agent-config")
            agent = save_profile(page, server.url + CHAT)
            go(page, fdg_url, "models/new", "登记模型与额度方案")
            page.locator("[name=assistant_id]").select_option(agent)
        button(page, "多模态").click()
        page.locator("[name=model]").fill("vision-a")
        page.locator("[name=revision]").fill("7")
        page.locator("[name=unit]").select_option("tokens")
        task = page.get_by_label("配置需求", exact=True)
        instruction = "额度 500，单次费用上限 7 分"
        draft = '{"max_cents_per_call":7,"quota":500}'
        task.fill(draft if source == "JSON" else instruction)
        if source == "助手":
            server.answer = draft
            button(page, "调用助手并计量").click()
            expect(page.locator("[data-price]")).to_contain_text("可用 479")
            result = page.locator("[data-agent-result]")
            expect(result.get_by_role("link")).to_be_visible()
        else:
            button(page, "解析到表单").click()
            result = page.locator("[data-local-result]")
        assert "单次费用" in result.inner_text() and "金额" in result.inner_text()
        expect(page.locator("[name=quota]")).to_have_value("480")
        expect(page.locator("[data-model-preview]")).to_be_hidden()
        task.fill("按金额 500 分，单次费用上限 7 分")
        button(page, "解析到表单").click()
        cap = page.locator("[name=max_cents_per_call]")
        expect(cap).to_be_visible()
        expect(cap).to_have_value("7")
        task.fill(draft)
        button(page, "解析到表单").click()
        expect(cap).to_have_value("7")
        expect(page.locator("[name=revision]")).to_have_value("7")
        assert len(server.calls) == int(source == "助手")
        fits(page)


def test_agent_switch_to_tokens_does_not_validate_invisible_fee(
    logged_page, fdg_url, monkeypatch, tmp_path
):
    with gateway(monkeypatch) as server:
        page = logged_page("admin", width=390)
        go(page, fdg_url, "models/new", "登记模型与额度方案")
        button(page, "配置助手").click()
        page.get_by_label("资源名称").fill("合成助手")
        page.locator("[name=model]").fill("agent-config")
        agent = save_profile(page, server.url + CHAT)
        go(page, fdg_url, "models/new", "登记模型与额度方案")
        page.locator("[name=assistant_id]").select_option(agent)
        page.locator("[name=unit]").select_option("cents")
        cap = page.locator("[name=max_cents_per_call]")
        cap.fill("0")
        page.get_by_label("配置需求", exact=True).fill("改为图文理解，按 Token 5000")
        server.answer = json.dumps(
            dict(
                name="合成图文",
                model="vision-a",
                revision="7",
                feature="vision",
                unit="tokens",
                quota=5000,
            )
        )
        button(page, "调用助手并计量").click()
        expect(page.locator("[data-agent-result]")).to_contain_text("已填入助手建议")
        assert cap.is_hidden() and cap.is_disabled()
        expect(page.locator("[name=revision]")).to_have_value("7")
        mid = save_profile(page, server.url + CHAT)
        page.reload()
        expect(page.locator(".cap-plan").filter(has_text=mid)).to_contain_text("5,000")
        assert len(server.calls) == 1
        with connect(tmp_path / "browser.sqlite3") as db:
            plan = json.loads(
                db.execute(
                    "SELECT spec FROM cap_models WHERE tenant='jc' AND id=?", (mid,)
                ).fetchone()[0]
            )
            assert (plan["unit"], plan["quota"], plan["max_cents_per_call"]) == (
                "tokens",
                5000,
                0,
            )
