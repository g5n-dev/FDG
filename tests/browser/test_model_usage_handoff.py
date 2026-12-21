"""Two desks, a closed caller tab and a delayed synthetic usage receipt."""

from threading import Event

import pytest
from playwright.sync_api import expect

from fdg import cap_models
from fdg.core import connect
from tests.browser import conftest
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_model_handoff import DEST, MODE, setup
from tests.test_model_recovery_closure import EP


# The other app serves the same temporary database with its own write queue.
second_url = conftest.fdg_url


def capture(page, stage, width):
    fits(page)
    DEST.mkdir(exist_ok=True, parents=True)
    page.screenshot(
        path=DEST / f"round15-model-{MODE}-{stage}-{width}.png",
        full_page=True,
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_closed_model_tab_and_stale_admin_form_cannot_erase_late_usage(
    logged_page, fdg_url, second_url, monkeypatch, tmp_path, width
):
    monkeypatch.setenv("FDG_MODEL_ENDPOINTS_JC", EP)
    sent, release, completed = Event(), Event(), Event()
    calls = []

    def provider(plan, prompt):
        calls.append(prompt)
        sent.set()
        assert release.wait(25)
        return "延迟回执仅合成", 551

    monkeypatch.setattr(cap_models, "_local_completion", provider)
    finish = cap_models._finish_dispatch

    def done(request, db):
        finish(request, db)
        completed.set()

    monkeypatch.setattr(cap_models, "_finish_dispatch", done)
    admin = logged_page("admin", width=width)
    model = setup(admin, fdg_url)
    caller = logged_page(width=width)
    assert fdg_url != second_url
    go(caller, second_url, "models/try", "单次试判")
    caller.locator("select[name=model_id]").select_option(model)
    button(caller, "执行并计量").click()
    try:
        assert sent.wait(5)
        path = tmp_path / "browser.sqlite3"
        with connect(path, write=True) as db:
            [rid] = db.execute(
                "SELECT id FROM cap_ledger WHERE status='pending'"
            ).fetchone()
            db.execute(
                "UPDATE cap_ledger SET created_at='2020-01-01T00:00:00+00:00' WHERE id=?",
                (rid,),
            )
        caller.close()
        peer = admin.context.new_page()
        peer.set_viewport_size({"width": width, "height": 900})
        for p in [admin, peer]:
            go(p, fdg_url, "models/ledger", "预留与结算")
            expect(p.locator("tbody")).to_contain_text(rid)
            p.get_by_label("实际用量").fill("0")
        button(admin, "结算").click()
        expect(admin.locator("tbody")).to_contain_text("已结算")
    finally:
        release.set()
    assert completed.wait(5)
    admin.reload()
    expect(admin.locator("tbody")).to_contain_text("用量争议", timeout=1800)
    expect(admin.locator("tbody")).to_contain_text("回执 551")
    expect(admin.locator("tbody")).to_contain_text("原结算 0")
    with peer.expect_response("**/models/settle") as stale:
        button(peer, "结算").click()
    assert stale.value.status == 409
    expect(peer.locator("[data-cap-errors]")).to_contain_text("回执")
    peer.reload()
    expect(peer.locator("tbody")).to_contain_text("用量争议")
    capture(admin, "pending", width)
    fde = logged_page(width=width)
    go(fde, fdg_url, "models", "当前资源")
    expect(fde.locator(".cap-plan").filter(has_text="合成判定器")).to_contain_text(
        "用量争议"
    )
    go(fde, fdg_url, "models/ledger", "预留与结算")
    expect(fde.locator("tbody")).to_contain_text("管理员核实")
    expect(button(fde, "确认回执用量")).to_have_count(0)
    admin.get_by_label("回执用量", exact=True).fill("551")
    with admin.expect_response("**/models/settle") as settled:
        button(admin, "确认回执用量").click()
    assert (
        settled.value.ok and settled.value.request.post_data_json["reported"] == "551"
    )
    expect(admin.locator("tbody")).to_contain_text("已结算")
    peer.reload()
    expect(peer.locator("tbody")).to_contain_text("已结算")
    capture(peer, "settled", width)
    go(fde, fdg_url, "models", "当前资源")
    expect(fde.locator(".cap-plan").filter(has_text="合成判定器")).to_contain_text(
        "可用 449"
    )
    with connect(path) as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT id,status,actual FROM cap_ledger WHERE tenant='jc'"
            )
        ] == [(rid, "settled", 551)]
        assert [
            r[0]
            for r in db.execute(
                "SELECT action FROM events WHERE tenant='jc' AND resource=? ORDER BY id",
                (rid,),
            )
        ] == ["model.reserve", "model.settle", "model.reconcile", "model.settle"]
    assert len(calls) == 1
