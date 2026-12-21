"""Use the local HTTP adapter, including its real response decoder, from both desks."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from fdg.main import create_app
from tests.browser import test_model_handoff as screens
from tests.browser.test_cap_browser import button, fits, go
from tests.support import client_for
from tests.test_model_partial_closure import partial_endpoint as local_endpoint
from tests.test_model_usage_closure import late

partial_endpoint = local_endpoint


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("amount,prior", [(551, 0), (29, None)])
def test_incomplete_model_answer_preserves_usage_across_both_desks(
    logged_page, fdg_url, tmp_path, monkeypatch, partial_endpoint, width, amount, prior
):
    server = partial_endpoint
    monkeypatch.setattr(screens, "EP", server.url)
    server.reply = {"choices": [], "usage": {"total_tokens": amount}}
    admin = logged_page("admin", width=width)
    model = screens.setup(admin, fdg_url)
    fde = logged_page(width=width)
    go(fde, fdg_url, "models/try", "单次试判")
    fde.locator("select[name=model_id]").select_option(model)
    fde.locator("textarea").fill("合成输入不落库")
    path = tmp_path / "browser.sqlite3"
    app = create_app(path, testing=True)
    with client_for(app, "admin") as peer:
        if prior is not None:
            server.before_reply = lambda: late(app, peer, prior)
        with fde.expect_response("**/models/infer") as reply:
            button(fde, "执行并计量").click()
        result = reply.value.json()
    assert server.calls == server.once
    assert result["status"] == "unconfirmed" and result["reported"] == amount
    assert "output" not in result and result["prior_actual"] == prior
    rid = result["reservation"]
    panel = fde.locator("#cap-answer")
    expect(panel).to_contain_text(rid)
    expect(panel).to_contain_text(f"回执 {amount} Token")
    expect(panel).to_contain_text("未返回试判结果")
    expect(panel).not_to_contain_text("已结算")
    stem = screens.DEST / f"round20-model-{screens.MODE}-{amount}-{width}"
    screens.DEST.mkdir(exist_ok=True, parents=True)
    fits(fde)
    fde.screenshot(path=stem.with_suffix(".png"), full_page=True, animations="disabled")
    fde.get_by_role("link", name="查看额度台账", exact=False).click()
    fde.reload()
    expect(fde.locator("tbody")).to_contain_text("管理员核实")
    expect(fde.locator("tbody")).to_contain_text(rid)
    go(admin, fdg_url, "models/ledger/open/0", "预留与结算")
    expect(admin.locator("tbody")).to_contain_text(f"回执 {amount}")
    expect(admin.locator("tbody")).to_contain_text(rid)
    if prior is not None:
        expect(admin.locator("tbody")).to_contain_text("原结算 0")
    expect(admin.locator("tbody")).to_contain_text("用量争议")
    fits(admin)
    admin.get_by_label("回执用量", exact=True).fill(str(amount))
    with admin.expect_response("**/models/settle") as confirmation:
        button(admin, "确认回执用量").click()
    assert confirmation.value.ok
    assert confirmation.value.request.post_data_json == {
        "reservation": rid,
        "reported": str(amount),
        "actual": str(amount),
    }
    expect(admin.locator(".cap-ledger")).to_contain_text("暂无待处理记录")
    fde.reload()
    expect(fde.locator("tbody")).to_contain_text("已结算")
    expect(fde.locator("tbody")).to_contain_text(f"回执 {amount}")
    go(fde, fdg_url, "models", "当前资源")
    plan = fde.locator(".cap-plan").filter(has_text="合成判定器")
    expect(plan).to_contain_text(f"可用 {1000 - amount}")
    expect(plan).to_contain_text(f"已使用 {amount}")
    with connect(path) as db:
        (row,) = db.execute(
            "SELECT tenant,id,model_id,kind,status,reserved,actual FROM cap_ledger"
        ).fetchall()
        assert tuple(row) == (
            "jc",
            rid,
            model,
            "inference",
            "settled",
            result["reserved"],
            amount,
        )
        actions = [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ]
    assert actions == ["model.reserve"] + (
        ["model.settle"] if prior is not None else []
    ) + ["model.reconcile", "model.settle"]
    assert server.calls == server.once
    stem.with_suffix(".json").write_text(
        json.dumps(
            {
                "ledger": dict(row),
                "events": actions,
                "reported": amount,
                "prior": prior,
                "available": 1000 - amount,
                "local_calls": len(server.calls),
                "output": False,
            },
            indent=2,
        )
    )
