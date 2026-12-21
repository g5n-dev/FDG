"""Trace a truncated answer from a local model through the accounting desks."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser import test_model_handoff as screens
from tests.browser.test_cap_browser import button, fits, go
from tests.test_model_finish_closure import FRAGMENT, reply
from tests.test_model_partial_closure import partial_endpoint as local_endpoint

partial_endpoint = local_endpoint


@pytest.mark.parametrize(
    "width,scenario",
    [
        pytest.param(
            width,
            scenario,
            id=str(width) if scenario == "length" else f"{scenario}-{width}",
        )
        for scenario in ("length", "user_echo", "outer_partial")
        for width in (390, 1440)
    ],
)
def test_truncated_model_reply_is_not_a_business_result(
    logged_page, fdg_url, tmp_path, monkeypatch, partial_endpoint, width, scenario
):
    server = partial_endpoint
    monkeypatch.setattr(screens, "EP", server.url)
    reason = "length" if scenario == "length" else "stop"
    server.reply = reply(finish_reason=reason)
    if scenario == "outer_partial":
        server.reply["status"] = "partial"
    if scenario == "user_echo":
        server.reply["choices"][0]["message"]["role"] = "user"
    admin = logged_page("admin", width=width)
    model = screens.setup(admin, fdg_url)
    fde = logged_page(width=width)
    assert bool(fde.locator('script[src*="/_next/"]').count()) == (
        screens.MODE == "next"
    )
    go(fde, fdg_url, "models/try", "单次试判")
    fde.locator("select[name=model_id]").select_option(model)
    fde.locator("textarea").fill("合成退款仍在审核，不能承诺到账。")
    with fde.expect_response("**/models/infer") as response:
        button(fde, "执行并计量").click()
    assert response.value.ok and server.calls == server.once
    result = response.value.json()
    request = response.value.request.post_data_json
    rid = result["reservation"]
    panel = fde.locator("#cap-answer")
    expect(panel).to_contain_text(rid)
    screens.DEST.mkdir(exist_ok=True, parents=True)
    prefix = "round34-model" if scenario == "length" else "round46-model-role"
    if scenario == "outer_partial":
        prefix = "round63-model-partial"
    stem = screens.DEST / f"{prefix}-{screens.MODE}-{width}"
    fits(fde)
    fde.screenshot(path=stem.with_suffix(".png"), full_page=True, animations="disabled")
    assert FRAGMENT not in panel.inner_text() and "output" not in result
    assert result["status"] == "unconfirmed" and result["reported"] == 37
    assert result["operation_id"] == request["operation_id"]
    expect(panel).to_contain_text("未返回试判结果")
    expect(panel).to_contain_text("回执 37 Token")
    fde.get_by_role("link", name="查看额度台账", exact=False).click()
    expect(fde.locator("tbody")).to_contain_text(rid)
    fde.reload()
    expect(fde.locator("tbody")).to_contain_text("管理员核实")
    go(admin, fdg_url, "models/ledger/open/0", "预留与结算")
    expect(admin.locator("tbody")).to_contain_text(rid)
    expect(admin.locator("tbody")).to_contain_text("回执 37")
    admin.get_by_label("回执用量", exact=True).fill("37")
    with admin.expect_response("**/models/settle") as confirmation:
        button(admin, "确认回执用量").click()
    assert confirmation.value.ok
    assert confirmation.value.request.post_data_json == {
        "reservation": rid,
        "reported": "37",
        "actual": "37",
    }
    expect(admin.locator(".cap-ledger")).to_contain_text("暂无待处理记录")
    fde.reload()
    expect(fde.locator("tbody")).to_contain_text(rid)
    expect(fde.locator("tbody")).to_contain_text("已结算")
    expect(fde.locator("tbody")).to_contain_text("回执 37")
    fits(fde)
    fde.screenshot(
        path=stem.with_suffix(".ledger.png"), full_page=True, animations="disabled"
    )
    go(fde, fdg_url, "models", "当前资源")
    plan = fde.locator(".cap-plan").filter(has_text="合成判定器")
    expect(plan).to_contain_text("可用 963")
    expect(plan).to_contain_text("已使用 37")
    with connect(tmp_path / "browser.sqlite3") as db:
        (row,) = db.execute("""
            SELECT l.tenant,l.actor_id,l.id,l.operation_id,l.model_id,l.kind,l.status,
                   l.reserved,l.actual,l.created_at,l.completed_at,c.reported,c.received_at,
                   json_extract(m.spec,'$.revision') AS revision
            FROM cap_ledger l JOIN cap_models m ON l.tenant=m.tenant AND l.model_id=m.id
            JOIN cap_usage_conflicts c ON c.tenant=l.tenant AND c.reservation=l.id
        """).fetchall()
        assert tuple(row)[:9] == (
            "jc",
            "fde",
            rid,
            request["operation_id"],
            model,
            "inference",
            "settled",
            result["reserved"],
            37,
        )
        assert row["reported"] == "37" and row["revision"] == "1"
        assert row["created_at"] <= row["received_at"] <= row["completed_at"]
        events = [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ]
    assert events == ["model.reserve", "model.reconcile", "model.settle"]
    assert server.calls == server.once
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "ledger": dict(row),
                "events": events,
                "finish_reason": reason,
                "role": server.reply["choices"][0]["message"].get("role"),
                "available": 963,
                "local_calls": len(server.calls),
                "output": False,
                "mode": screens.MODE,
                "width": width,
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_dashboard_routes_to_unresolved_model_usage_and_clears_after_review(
    logged_page, fdg_url, tmp_path, monkeypatch, partial_endpoint, width
):
    server = partial_endpoint
    monkeypatch.setattr(screens, "EP", server.url)
    server.reply = dict(reply(finish_reason="stop"), status="partial")
    admin = logged_page("admin", width=width)
    model = screens.setup(admin, fdg_url)
    fde = logged_page(width=width)
    assert bool(fde.locator('script[src*="/_next/"]').count()) == (
        screens.MODE == "next"
    )
    go(fde, fdg_url, "models/try", "单次试判")
    fde.locator("select[name=model_id]").select_option(model)
    fde.locator("textarea").fill("退款仍在审核，不能承诺到账。")
    with fde.expect_response("**/models/infer") as response:
        button(fde, "执行并计量").click()
    result = response.value.json()
    rid = result["reservation"]
    assert result["status"] == "unconfirmed" and result["reported"] == 37
    expect(fde.locator("#cap-answer")).to_contain_text("回执 37 Token")
    with fde.expect_response("**/api/dashboard") as board:
        go(fde, fdg_url, "dashboard", "FDE 大盘")
    expect(fde.get_by_label("分析指标")).to_be_visible()
    fits(fde)
    capture = screens.DEST / f"round64-usage-{screens.MODE}-{width}"
    screens.DEST.mkdir(exist_ok=True, parents=True)
    fde.screenshot(path=capture.with_suffix(".png"), animations="disabled")
    warning = fde.get_by_role("region", name="模型用量待核对")
    expect(warning).to_contain_text("1 笔用量争议", timeout=2000)
    assert (
        next(r for r in board.value.json()["portfolio"] if r["id"] == "jc")[
            "model_disputes"
        ]
        == 1
    )
    fde.get_by_label("分析指标").select_option(label="模型用量争议")
    expect(fde.locator("[data-aggregate], .wb-analytics output")).to_contain_text(
        "1 笔"
    )
    link = warning.get_by_role("link", name="查看争议台账")
    assert link.bounding_box()["height"] >= 44
    with fde.expect_response("**/models?*usage=disputes*"):
        link.press("Enter")
    expect(fde.locator("tbody tr")).to_have_count(1)
    expect(fde.locator("tbody")).to_contain_text(rid)
    fde.reload()
    expect(fde.locator(".cap-ledger")).to_contain_text("用量争议")
    expect(fde.locator("tbody")).to_contain_text("管理员核实")
    fits(fde)
    fde.screenshot(path=capture.with_suffix(".detail.png"), animations="disabled")
    expect(fde.locator("tbody")).to_contain_text("版本 1", timeout=1000)
    go(admin, fdg_url, "models/ledger/open/0", "预留与结算")
    expect(admin.locator("tbody")).to_contain_text(rid)
    admin.get_by_label("回执用量", exact=True).fill("37")
    button(admin, "确认回执用量").click()
    expect(admin.locator(".cap-ledger")).to_contain_text("暂无待处理记录")
    fde.reload()
    expect(fde.locator(".cap-ledger")).to_contain_text("暂无用量争议")
    fde.get_by_role("link", name="返回 FDE 大盘", exact=True).click()
    expect(fde.get_by_label("分析指标")).to_be_visible()
    expect(warning).to_have_count(0)
    fde.get_by_label("分析指标").select_option(label="模型用量争议")
    expect(fde.locator("[data-aggregate], .wb-analytics output")).to_contain_text(
        "0 笔"
    )
    assert server.calls == server.once
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT tenant, model_id, actual, usage_source FROM cap_ledger"
            )
        ] == [("jc", model, 37, "reconciled")]
