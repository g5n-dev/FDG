"""Real annotation and import events, with isolated, never-external delivery."""

import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from fdg import replay_metrics as metrics
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import call, cycles, ok, project
from tests.test_voice_quality import edit, path, save, speech


@pytest.fixture
def env(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    app = fresh_app()
    owner = client_for(app)
    try:
        contract = project(
            owner, guards=[{"key": "response_p95_ms", "threshold": 1000}]
        )
        base = cycles(contract).removesuffix("/cycles")
        yield SimpleNamespace(
            app=app,
            connect=app.state.connect,
            c=owner,
            contract=contract,
            base=base,
            url=base + "/replays/metrics",
        )
    finally:
        owner.close()
        app.state.tmpdir.cleanup()


def settings(env, client=None):
    return ok((client or env.c).get(env.url))


def sub(metric="turns", op="gte", threshold=1, channel_id="preview-email", **other):
    return {
        "channel_id": channel_id,
        "metric": metric,
        "op": op,
        "threshold": threshold,
        **other,
    }


def add(env, *args, **kwargs):
    if kwargs.get("confirm_live"):
        kwargs["confirmation_id"] = next(
            c["confirmation_id"]
            for c in settings(env)["channels"]
            if c["id"] == kwargs["channel_id"]
        )
    return ok(env.c.post(env.url, json=sub(*args, **kwargs)))["id"]


def drain(env):
    for _ in range(70):
        if not metrics.deliver_once(env.connect):
            return
    pytest.fail("指标队列未在预定次数内清空。")


def hide(env, raw):
    with env.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.family','metric-protected') WHERE tenant='jc' AND id=?",
            (raw["sample_id"],),
        )
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.family','metric-protected','$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )


def test_listing_uses_only_contract_goals_and_visible_aggregate(env):
    initial = settings(env)
    catalog = {m["key"]: m for m in initial["metrics"]}
    assert set(catalog) == {
        "turns",
        "intent_errors",
        "response_ms",
        "silence_ms",
        "interruptions",
        "cer",
        "autonomous_rate",
        "response_p95_ms",
    }
    assert catalog["autonomous_rate"] == {
        "key": "autonomous_rate",
        "label": "自主解决率",
        "scope": "contract",
        "threshold": 80,
        "unit": "%",
        "value": None,
        "op": "lt",
    }
    assert catalog["response_p95_ms"]["op"] == "gt"
    assert catalog["response_ms"]["threshold"] == 1500
    assert {c["id"]: c["mode"] for c in initial["channels"]} == {
        ":workbench": "local",
        "preview-email": "preview",
        "preview-wecom": "preview",
        "preview-feishu": "preview",
        "preview-dingtalk": "preview",
    }
    call(env.c, env.contract, "import-1")
    call(env.c, env.contract, "import-2", resolved=False)
    report = ok(env.c.get(env.base))["report"]
    after = {m["key"]: m for m in settings(env)["metrics"]}
    for goal in (report["north_star"], *report["guards"]):
        assert after[goal["key"]]["value"] == goal["value"]
    assert not metrics.deliver_once(env.connect)


def test_each_saved_label_uses_its_own_revision_and_never_guesses_missing_evidence(env):
    raw = call(env.c, env.contract, "transcript-private")
    for name in (
        "turns",
        "response_ms",
        "silence_ms",
        "cer",
        "intent_errors",
        "interruptions",
    ):
        add(env, name, "gte", 0)
    first = edit(env.c, raw)
    first["segments"][0].update(text="改", intent="人工复核")
    first["segments"][1].update(text="改", start_ms=850)
    assert (
        save(env.c, raw, first)["revision"] == save(env.c, raw, first)["revision"] == 1
    )
    second = edit(env.c, raw)
    second["segments"] = second["segments"][:1]
    second["segments"][0].update(text="如何申请退款", intent="")
    assert save(env.c, raw, second)["revision"] == 2
    assert not settings(env)["recent"]
    drain(env)
    data = settings(env)
    seen = {(r["revision"], r["metric"]): r["value"] for r in data["recent"]}
    assert len(seen) == len(data["recent"]) == 10
    assert (1, "intent_errors") in seen and seen[1, "intent_errors"] == 1
    assert (2, "intent_errors") not in seen and (2, "response_ms") not in seen
    assert seen[1, "interruptions"] == 1 and seen[2, "interruptions"] == 0
    assert seen[1, "response_ms"] == 0 and seen[2, "turns"] == 1
    for revision in (1, 2):
        quality = ok(env.c.get(path(raw) + "/quality", params={"revision": revision}))
        assert seen[revision, "cer"] == quality["comparison"]["cer"]
        assert seen[revision, "silence_ms"] == quality["longest_ms"]
    assert seen[1, "cer"] > 100
    assert all(
        x["call_id"] == raw["id"]
        and x["status"] == "preview"
        and "未向外部发送" in x["detail"]
        for x in data["recent"]
    )
    assert all(
        x["scope"] == "call" and x["last_status"] == "preview" for x in data["items"]
    )
    assert sum(x["events"] for x in data["items"]) == 10
    assert "如何申请退款" not in json.dumps(data, ensure_ascii=False)


def test_contract_crossing_uses_each_import_cutoff_even_if_worker_runs_later(env):
    call(env.c, env.contract, "baseline")
    ident = add(env, "autonomous_rate", "lt", 50)
    assert ident == add(env, "autonomous_rate", "lt", 50)
    assert not metrics.deliver_once(env.connect)
    samples = []
    for i, ok_call in enumerate((False, False, False, True, True, False)):
        samples.append(call(env.c, env.contract, f"c-{i}", resolved=ok_call))
    assert call(env.c, env.contract, "c-5", resolved=False)["id"] == samples[-1]["id"]
    save(env.c, samples[-1], edit(env.c, samples[-1]))
    drain(env)
    data = settings(env)
    assert len(data["items"]) == 1 and data["items"][0]["events"] == 2
    rows = data["recent"]
    assert [(x["call_id"], x["revision"]) for x in rows] == [
        (samples[5]["id"], 0),
        (samples[1]["id"], 0),
    ]
    assert [x["value"] for x in rows] == pytest.approx([300 / 7, 100 / 3])
    assert all(x["status"] == "preview" for x in rows)
    assert all(x["threshold"] == 50 and x["op"] == "lt" for x in rows)


def test_subscription_update_or_removal_cancels_unprocessed_work(env):
    raw = call(env.c, env.contract, "base")
    ident = add(env)
    save(env.c, raw, edit(env.c, raw))
    assert add(env, "turns", "gt", 1) == ident
    assert not metrics.deliver_once(env.connect)
    save(env.c, raw, edit(env.c, raw))
    drain(env)
    assert settings(env)["recent"] == []
    add(env)
    save(env.c, raw, edit(env.c, raw))
    with env.connect() as db:
        event = db.execute(
            "SELECT * FROM replay_metric_events WHERE status='pending'"
        ).fetchone()
    metrics._process(env.connect, event)
    assert settings(env)["recent"][0]["status"] == "queued"
    assert ok(env.c.post(env.url + f"/{ident}/delete", json={})) == {"ok": True}
    assert not metrics.deliver_once(env.connect)
    data = settings(env)
    assert not data["items"] and data["recent"][0]["status"] == "cancelled"
    assert env.c.post(env.url + f"/{ident}/delete", json={}).status_code == 404
    save(env.c, raw, edit(env.c, raw))
    assert not metrics.deliver_once(env.connect)


def test_no_cross_user_project_version_tenant_or_role_access(env):
    ident = add(env)
    with env.connect(write=True) as db:
        db.execute(
            "UPDATE memberships SET role='fde' WHERE user_id='expert1' AND tenant='jc'"
        )
    other = client_for(env.app, "expert1")
    assert settings(env, other)["items"] == []
    assert other.post(env.url + f"/{ident}/delete", json={}).status_code == 404
    assert client_for(env.app, "fde", "hl").get(env.url).status_code == 404
    assert client_for(env.app, "admin").post(env.url, json=sub()).status_code == 403
    assert (
        env.c.get(env.url.replace("/contracts/1/", "/contracts/2/")).status_code == 404
    )
    alternate = project(
        env.c, "其他项目", operation="contract-other", contract_no="VC-alt"
    )
    raw = call(env.c, alternate, "other")
    save(env.c, raw, edit(env.c, raw))
    assert not metrics.deliver_once(env.connect)
    raw = call(env.c, env.contract, "current")
    save(env.c, raw, edit(env.c, raw))
    drain(env)
    assert settings(env)["items"][0]["events"] == 1
    assert settings(env, other)["recent"] == []


@pytest.mark.parametrize(
    "bad",
    [
        sub("transfer_rate"),
        sub("arbitrary"),
        sub("turns", threshold=-1),
        sub("turns", threshold=1001),
        sub("autonomous_rate", threshold=100.01),
        sub("response_ms", threshold=7200001),
        sub(channel_id="custom-url"),
        sub(url="https://attacker.example.com"),
        sub(op="="),
        sub(threshold=True),
    ],
)
def test_only_known_metrics_ranges_and_registered_channels(env, bad):
    assert env.c.post(env.url, json=bad).status_code == 422
    assert not settings(env)["items"]


def test_live_opt_in_is_required_and_delivery_is_outside_write_transaction(
    env, tmp_path, monkeypatch
):
    raw = call(
        env.c,
        env.contract,
        "private-reference",
        segments=[speech(0, 200, "绝不能外发的正文")],
    )
    config = tmp_path / "private.json"
    config.write_text(
        json.dumps(
            {
                "jc": [
                    {
                        "kind": "wecom",
                        "name": "告警群",
                        "id": "office",
                        "token": "private-test-token",
                    }
                ]
            }
        )
    )
    config.chmod(0o600)
    monkeypatch.setenv("FDG_REPLAY_CHANNELS_FILE", str(config))
    delivered = []

    def local_only(tenant, channel_id, message, delivery_id, *, expected_version):
        assert expected_version == metrics.replay_notify.recipient_version(
            tenant, channel_id
        )
        with env.connect(write=True) as db:
            assert (
                db.execute(
                    "SELECT status FROM replay_metric_events WHERE id=?", (delivery_id,)
                ).fetchone()[0]
                == "sending"
            )
        assert tenant == "jc" and channel_id == "office"
        delivered.append((delivery_id, message))
        return {"status": "sent", "detail": "测试替身已受理。"}

    monkeypatch.setattr(metrics.replay_notify, "deliver", local_only)
    assert env.c.post(env.url, json=sub(channel_id="office")).status_code == 409
    add(env, channel_id="office", confirm_live=True)
    save(env.c, raw, edit(env.c, raw))
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(lambda _: metrics.deliver_once(env.connect), range(3)))
    drain(env)
    assert len(delivered) == 1
    text = json.dumps(delivered, ensure_ascii=False)
    for private in (
        raw["id"],
        raw["sample_id"],
        "private-reference",
        "绝不能外发的正文",
        "private-test-token",
        env.contract["project_id"],
    ):
        assert private not in text
    assert "客户轮数" in text and "1轮" in text
    assert settings(env)["recent"][0]["status"] == "sent"


def test_holdout_is_rechecked_for_both_historical_aggregates_and_pending_labels(
    env, monkeypatch
):
    baseline = call(env.c, env.contract, "first")
    add(env, "autonomous_rate", "lt", 80)
    add(env, "turns")
    after = call(env.c, env.contract, "second", resolved=False)
    save(env.c, baseline, edit(env.c, baseline))
    drain(env)
    assert len(settings(env)["recent"]) == 2
    save(env.c, baseline, edit(env.c, baseline))
    hide(env, baseline)
    notifier = Mock(side_effect=AssertionError("不得投递已隔离证据"))
    monkeypatch.setattr(metrics.replay_notify, "deliver", notifier)
    drain(env)
    assert not notifier.called
    data = settings(env)
    assert data["recent"] == [] and all(
        s["events"] == 0 and not s["last_status"] for s in data["items"]
    )
    assert after["id"] not in str(data)


def test_role_loss_or_uncertain_delivery_prevents_duplicate_notifications(
    env, monkeypatch
):
    raw = call(env.c, env.contract, "queued")
    add(env)
    save(env.c, raw, edit(env.c, raw))
    save(env.c, raw, edit(env.c, raw))
    with env.connect(write=True) as db:
        db.execute(
            "UPDATE replay_metric_events SET status='sending',updated='2000' WHERE revision=1"
        )
        db.execute(
            "UPDATE memberships SET role='expert' WHERE user_id='fde' AND tenant='jc'"
        )
    notifier = Mock(side_effect=AssertionError("未重新授权不得发送"))
    monkeypatch.setattr(metrics.replay_notify, "deliver", notifier)
    drain(env)
    assert not notifier.called
    with env.connect() as db:
        assert dict(db.execute("SELECT revision,status FROM replay_metric_events")) == {
            1: "failed",
            2: "cancelled",
        }


def test_current_saved_annotation_metrics_are_visible_only_for_the_same_contract(
    env, monkeypatch
):
    from fdg import voice_evaluation

    raw = call(env.c, env.contract, "annotation-target")

    def saved_metrics(revision, **options):
        result = ok(env.c.get(env.url, params={"call_id": raw["id"], **options}))
        assert result["call_id"] == raw["id"] and result["revision"] == revision
        return {x["key"]: x["value"] for x in result["metrics"]}

    original = saved_metrics(0)
    assert original["turns"] == 1 and original["response_ms"] == 500
    assert original["cer"] is None and original["intent_errors"] is None
    changes = edit(env.c, raw)
    changes["segments"][0].update(text="我要投诉", intent="进度查询")
    changes["segments"][1]["start_ms"] = 2500
    save(env.c, raw, changes)
    official = ok(env.c.get(path(raw) + "/quality"))
    comparison = Mock(wraps=voice_evaluation.compare)
    monkeypatch.setattr(voice_evaluation, "compare", comparison)
    for flag in ("subscribed", "false"):
        assert saved_metrics(1, include_cer=flag)["cer"] is None
    comparison.assert_not_called()
    add(env, "cer", "gte", 0)
    for values in (saved_metrics(1, include_cer="subscribed"), saved_metrics(1)):
        assert values["cer"] == official["comparison"]["cer"]
        assert (
            values["response_ms"] == 1500
            and values["silence_ms"] == official["longest_ms"]
        )
        assert values["intent_errors"] == 1 and values["turns"] == 1
    assert comparison.call_count == 2
    assert settings(env)["recent"] == []
    alternate = project(
        env.c, "分离项目", operation="another-project", contract_no="VC-02"
    )
    other = call(env.c, alternate, "other-call")
    assert env.c.get(env.url, params={"call_id": other["id"]}).status_code == 404
    hide(env, raw)
    assert env.c.get(env.url, params={"call_id": raw["id"]}).status_code == 404


def test_live_email_recipient_change_needs_reconfirmation_and_cannot_retarget_old_events(
    env, tmp_path, monkeypatch
):
    config = tmp_path / "mail.json"

    def configure(recipient):
        config.write_text(
            json.dumps(
                {
                    "jc": [
                        {
                            "kind": "email",
                            "id": "ops",
                            "name": "质检订阅",
                            "host": "smtp.example.com",
                            "username": "service-user",
                            "password": "unused-app-password",
                            "sender": "alerts@example.com",
                            "recipients": [recipient],
                        }
                    ]
                }
            )
        )
        config.chmod(0o600)

    configure("first@example.com")
    monkeypatch.setenv("FDG_REPLAY_CHANNELS_FILE", str(config))
    # Exercise the production comparison, never the real SMTP transport.
    simulated_mail = Mock()
    monkeypatch.setattr(metrics.replay_notify, "_email", simulated_mail)
    ident = add(env, channel_id="ops", confirm_live=True)
    raw = call(env.c, env.contract, "recipient-bound")
    save(env.c, raw, edit(env.c, raw))
    configure("second@example.com")
    drain(env)
    assert not simulated_mail.called
    data = settings(env)
    assert (
        data["recent"][0]["status"] == "failed"
        and "目标已变化" in data["recent"][0]["detail"]
    )
    assert "example.com" not in json.dumps(data)
    save(env.c, raw, edit(env.c, raw))
    assert env.c.post(env.url, json=sub(channel_id="ops")).status_code == 409
    assert add(env, channel_id="ops", confirm_live=True) == ident
    drain(env)
    assert not simulated_mail.called
    save(env.c, raw, edit(env.c, raw))
    drain(env)
    simulated_mail.assert_called_once()
    assert simulated_mail.call_args.args[0].recipients == ["second@example.com"]
    assert settings(env)["recent"][0]["status"] == "sent"
    ok(env.c.post(env.url + f"/{ident}/delete", json={}))
    with env.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM replay_recipients WHERE ref=?", (ident,)
        ).fetchone()


def test_missing_evidence_does_not_block_other_pending_revisions(env):
    raw = call(env.c, env.contract, "missing-label")
    add(env, "response_ms", "gte", 0)
    for _ in range(2):
        save(env.c, raw, edit(env.c, raw))
    with env.connect(write=True) as db:
        db.execute(
            "DELETE FROM voice_labels WHERE tenant='jc' AND call_id=? AND revision=1",
            (raw["id"],),
        )
    drain(env)
    rows = settings(env)["recent"]
    assert [(item["revision"], item["status"]) for item in rows] == [(2, "preview")]
    with env.connect() as db:
        assert (
            db.execute(
                "SELECT status FROM replay_metric_events WHERE revision=1"
            ).fetchone()[0]
            == "failed"
        )


def test_workbench_only_never_invokes_transport(env, monkeypatch):
    send = Mock(
        side_effect=AssertionError(
            "No transport is involved in a workbench subscription"
        )
    )
    monkeypatch.setattr(metrics.replay_notify, "deliver", send)
    add(env, channel_id=":workbench")
    raw = call(env.c, env.contract, "local-event")
    save(env.c, raw, edit(env.c, raw))
    drain(env)
    view = settings(env)
    assert view["items"][0]["last_status"] == "recorded"
    assert [(e["status"], e["revision"], e["call_id"]) for e in view["recent"]] == [
        ("recorded", 1, raw["id"])
    ]
    assert not send.called
