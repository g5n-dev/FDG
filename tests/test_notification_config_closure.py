"""Only synthetic values and the public documentation example. No transports."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from fdg import replay_notify as notify
from tests import test_replay_notify as delivery

configure = delivery.configure
offline = delivery.offline


def documented():
    guide = Path(__file__).resolve().parents[1] / "manual/replay-notifications.md"
    sample = json.loads(
        guide.read_text()
        .split("## 管理员配置正式渠道", 1)[1]
        .split("```json", 1)[1]
        .split("```", 1)[0]
    )
    assert {c["kind"] for c in sample["jc"]} == {
        "feishu",
        "dingtalk",
        "wecom",
        "webhook",
        "email",
    }
    return sample["jc"]


def test_documented_channels_require_replacing_placeholder_values(
    configure, monkeypatch
):
    monkeypatch.setenv("FDG_REPLAY_WEBHOOK_HOSTS", "events.example.com")
    examples = documented()
    configure(*examples, hl=[delivery.BOT])
    assert [c["mode"] for c in notify.channels("jc")] == ["preview"] * 4
    assert notify.channels("hl")[4]["id"] == delivery.BOT["id"]
    assert delivery.send("preview-feishu")["status"] == "preview"


@pytest.mark.parametrize(
    "kind,field",
    [
        ("feishu", "token"),
        ("feishu", "secret"),
        ("dingtalk", "token"),
        ("dingtalk", "secret"),
        ("email", "password"),
        ("wecom", "token"),
        ("webhook", "secret"),
    ],
)
def test_partial_placeholder_cannot_reach_a_transport_after_queueing(
    configure, monkeypatch, kind, field
):
    outbound = Mock()
    monkeypatch.setattr(notify, "_post", outbound)
    monkeypatch.setattr(notify, "_email", outbound)
    monkeypatch.setenv("FDG_REPLAY_WEBHOOK_HOSTS", "events.example.com")
    channel = next(item for item in documented() if item["kind"] == kind)
    synthetic = {
        k: (
            "synthetic_" + k + "_only_for_configuration_replay"
            if k in {"password", "secret", "token"}
            else v
        )
        for k, v in channel.items()
    }
    ident = channel["id"]
    configure(synthetic)
    version = notify.recipient_version("jc", ident)
    assert version and notify.channels("jc")[-1]["mode"] == "live"
    configure({**synthetic, field: channel[field]})
    result = notify.deliver(
        "jc", ident, delivery.MESSAGE, "test-placeholder", expected_version=version
    )
    assert (result["status"], outbound.call_count) == ("failed", 0)
    assert notify.recipient_version("jc", ident) == ""
    assert "REPLACE_WITH" not in json.dumps(result)
    configure(synthetic)
    restored = notify.deliver(
        "jc", ident, delivery.MESSAGE, "test-recovery", expected_version=version
    )
    assert (restored["status"], outbound.call_count) == ("sent", 1)
