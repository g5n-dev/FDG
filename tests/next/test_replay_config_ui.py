"""Use the notification manual in a temporary workspace and verify local delivery."""

import re
from unittest.mock import Mock

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect, load
from tests import test_replay_notify as delivery
from tests.test_notification_config_closure import documented
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo

configure = delivery.configure


@pytest.mark.parametrize("width", [390, 1440])
def test_replay_example_stays_local_across_configuration_replacement(
    monkeypatch, logged_page, fdg_url, tmp_path, width, configure
):
    transport = Mock(side_effect=AssertionError("No external transport allowed"))
    for attr in ("_post", "_email", "_connect"):
        monkeypatch.setattr(replay_notify, attr, transport)
    monkeypatch.setenv("FDG_REPLAY_WEBHOOK_HOSTS", "events.example.com")
    examples = documented()
    configure(*examples)
    page = logged_page(width=width)
    open_demo(page, fdg_url)

    def listing(first=False):
        with page.expect_response(
            lambda r: (
                r.request.method == "GET" and r.url.split("?")[0].endswith("/replays")
            )
        ) as reply:
            if first:
                page.get_by_role("link", name="评测任务", exact=True).click()
            else:
                page.reload()
        assert reply.value.ok
        channels = reply.value.json()["channels"]
        button(page, "新建回放任务").click()
        expect(
            page.get_by_role("checkbox", name=re.compile("飞书群机器人.*仅预览"))
        ).to_be_visible()
        assert "REPLACE_WITH_" not in str(channels)
        return channels

    initial = listing(True)
    fits_screen(page)
    screenshot(page, f"round15-oss-config-{width}")
    assert [c["mode"] for c in initial] == ["preview"] * 4
    expect(page.get_by_text("真实发送", exact=True)).to_have_count(0)
    bot = next(c for c in examples if c["kind"] == "feishu")
    configure({**bot, "token": "synthetic-feishu", "secret": "synthetic-signature"})
    live = listing()
    assert live[-1]["mode"] == "live" and live[-1]["confirmation_id"]
    assert "synthetic-" not in str(live)
    expect(page.get_by_text("真实发送", exact=True)).to_have_count(1)
    configure({**bot, "token": "synthetic-feishu"})
    assert listing() == initial
    expect(page.get_by_text("真实发送", exact=True)).to_have_count(0)
    page.get_by_label("任务名称", exact=True).fill("仅本地核对")
    page.get_by_role("checkbox", name=re.compile("飞书群机器人.*仅预览")).check()
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith("/replays")
    ) as response:
        button(page, "创建并运行").click()
    assert response.value.ok
    request = response.value.request.post_data_json
    assert request["channels"] == ["preview-feishu"] and not request.get("confirm_live")
    job = response.value.json()["id"]
    receipt = page.locator("details summary").filter(has_text="仅预览")
    expect(receipt).to_have_count(1, timeout=20000)
    page.reload()
    expect(receipt).to_have_count(1)
    with connect(tmp_path / "browser.sqlite3") as db:
        [row] = db.execute(
            "SELECT channel_id,status,doc FROM replay_outbox WHERE job=?", (job,)
        ).fetchall()
        assert row["channel_id"] == "preview-feishu" and row["status"] == "preview"
        assert "未向外部发送" in load(row["doc"])["detail"]
    fits_screen(page)
    screenshot(page, f"round15-oss-preview-{width}")
    assert transport.call_count == 0
