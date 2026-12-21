"""A draft must never move to another metric when the available scope changes."""

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor


@pytest.mark.parametrize("width", [390, 1440])
def test_withdrawn_metric_draft_never_moves_or_revives(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=844)
    open_editor(page, fdg_url)
    box = dialog(page)
    button(box, "合同指标").click()
    metric = box.get_by_label("订阅指标", exact=True)
    channel = box.get_by_label("通知渠道", exact=True)
    threshold = box.get_by_label("触发阈值", exact=True)
    metric.select_option("autonomous_rate")
    threshold.fill("53")
    channel.select_option("preview-email")
    expect(button(box, "添加订阅")).to_be_enabled()

    def change_scope(mode):
        with connect(tmp_path / "browser.sqlite3", write=True) as db:
            assert (
                db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,)).rowcount
                == 1
            )
        with page.expect_response("**/replays/metrics?*") as refreshed:
            button(box, "刷新订阅").click()
        assert refreshed.value.ok
        return [
            m["key"]
            for m in refreshed.value.json()["metrics"]
            if m["scope"] == "contract"
        ]

    remaining = change_scope("io")
    assert remaining and "autonomous_rate" not in remaining
    expect(box.locator('option[value="autonomous_rate"]')).to_have_count(0)
    expect(button(box, "添加订阅")).to_be_disabled()
    expect(channel).to_have_value("")
    expect(threshold).not_to_have_value("53")
    expect(box).to_contain_text("原指标已不可用")
    assert "autonomous_rate" in change_scope("full")
    expect(box.locator('option[value="autonomous_rate"]')).to_have_count(1)
    expect(channel).to_have_value("")
    expect(threshold).not_to_have_value("53")
    expect(button(box, "添加订阅")).to_be_disabled()
    metric.select_option("autonomous_rate")
    expect(threshold).to_have_value("80")
    channel.select_option(":workbench")
    with page.expect_request(
        lambda req: req.method == "POST" and req.url.endswith("/replays/metrics")
    ) as sent:
        button(box, "添加订阅").click()
    assert sent.value.post_data_json == {
        "channel_id": ":workbench",
        "metric": "autonomous_rate",
        "threshold": 80,
        "op": "lt",
    }
    expect(box.get_by_label("我的指标订阅")).to_contain_text("自主解决率")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(row)
            for row in db.execute(
                "SELECT tenant,metric,channel_id,threshold FROM replay_metric_subs"
            )
        ] == [("jc", "autonomous_rate", ":workbench", 80)]
    fits_screen(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_retired_metric_preserves_cancel_without_inventing_zero_history(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=844)
    open_editor(page, fdg_url)
    box = dialog(page)
    button(box, "合同指标").click()
    box.get_by_label("订阅指标", exact=True).select_option("autonomous_rate")
    box.get_by_label("通知渠道", exact=True).select_option(":workbench")
    button(box, "添加订阅").click()
    items = box.get_by_label("我的指标订阅")
    expect(items).to_contain_text("自主解决率")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        assert (
            db.execute(
                "UPDATE replay_metric_subs SET metric='retired_metric' WHERE tenant='jc'"
            ).rowcount
            == 1
        )
    button(box, "刷新订阅").click()
    expect(items).to_contain_text("历史指标已不可用")
    expect(items).not_to_contain_text("已触发 0 次", timeout=1500)
    expect(items).not_to_contain_text("未触发")
    expect(items).not_to_contain_text("仅会话接入")
    expect(items).not_to_contain_text("retired_metric")
    expect(button(items, "修改条件")).to_have_count(0)
    expect(box.get_by_label("最近指标事件")).to_contain_text("当前范围内尚无触发记录")
    button(items, "取消订阅").click()
    expect(items).to_contain_text("本版合同暂无指标订阅")
    page.reload()
    expect(dialog(page).get_by_label("我的指标订阅")).to_contain_text(
        "本版合同暂无指标订阅"
    )
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM replay_metric_subs").fetchone()[0] == 0
    fits_screen(page)
