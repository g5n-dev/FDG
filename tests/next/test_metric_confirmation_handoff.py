"""A changed notification destination requires a new, explicit human choice."""

import socket
from types import SimpleNamespace

import pytest
from playwright.sync_api import expect

from fdg import replay_notify
from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor


@pytest.fixture
def recipients(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    monkeypatch.delenv("FDG_REPLAY_WEBHOOK_HOSTS", raising=False)
    first = replay_notify._Bot(
        kind="feishu", id="slot", name="合成值班群", token="synthetic-first"
    )
    second = first.model_copy(update={"token": "synthetic-second"})
    catalog = {"slot": first}
    posted = []
    original = socket.socket.connect
    resolver = socket.getaddrinfo
    external = []

    def local_only(sock, address):
        if isinstance(address, tuple) and address[0] not in ("127.0.0.1", "::1"):
            external.append("socket")
            raise AssertionError("Only loopback requests are allowed")
        return original(sock, address)

    def local_name(host, *args, **kwargs):
        if host not in ("localhost", "127.0.0.1", "::1", None):
            external.append("dns")
            raise AssertionError("No external DNS")
        return resolver(host, *args, **kwargs)

    def synthetic_post(channel, message, key):
        assert channel == first or channel == second
        posted.append(("original" if channel == first else "replacement", message, key))

    def change():
        catalog["slot"] = second

    monkeypatch.setattr(socket.socket, "connect", local_only)
    monkeypatch.setattr(socket, "getaddrinfo", local_name)
    monkeypatch.setattr(
        replay_notify, "_live", lambda tenant: catalog if tenant == "jc" else {}
    )
    monkeypatch.setattr(replay_notify, "_post", synthetic_post)
    yield SimpleNamespace(change=change, posted=posted)
    assert external == []


def choose_metric(box):
    box.get_by_label("订阅指标", exact=True).select_option("turns")
    box.get_by_label("比较方式", exact=True).select_option("gte")
    box.get_by_label("触发阈值", exact=True).fill("1")
    target = box.get_by_label("通知渠道", exact=True)
    target.select_option("slot")
    return target


def post_metrics(response):
    return response.request.method == "POST" and response.url.endswith(
        "/replays/metrics"
    )


def mark(page, box, note):
    button(box, "关闭").click()
    expect(page.get_by_role("textbox", name="修订说明", exact=True)).to_have_value(note)
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)
    box = dialog(page)
    history = box.get_by_label("最近指标事件")
    expect(history.get_by_text("已发送", exact=True)).to_have_count(1, timeout=12000)
    expect(history).to_contain_text("标注修订 1")
    return history


@pytest.mark.parametrize("width", [390, 1440])
def test_metric_confirmation_must_stay_bound_to_the_reviewed_group(
    recipients, logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width, height=880)
    project, version = open_editor(page, fdg_url)
    note = "合成草稿，不应随通知发出"
    page.get_by_role("textbox", name="修订说明", exact=True).fill(note)
    with page.expect_response(
        lambda r: r.request.method == "GET" and "/replays/metrics?" in r.url
    ) as received:
        box = dialog(page)
    assert received.value.ok
    catalog = received.value.json()
    assert not catalog["items"]
    channel = choose_metric(box)
    writes = []
    page.on(
        "request",
        lambda req: (
            writes.append(req.post_data_json)
            if req.method == "POST" and req.url.endswith("/replays/metrics")
            else None
        ),
    )
    prompts = []

    def change_before_accept(prompt):
        prompts.append(prompt.message)
        recipients.change()
        prompt.accept()

    page.once("dialog", change_before_accept)
    with page.expect_response(post_metrics) as creation:
        button(box, "添加订阅").click()
    assert len(prompts) == 1 and "合成值班群" in prompts[0]
    assert len(writes) == 1 and writes[0]["confirm_live"] is True
    assert creation.value.request.headers["x-tenant"] == "jc"
    assert creation.value.url.endswith(
        f"/projects/{project}/contracts/{version}/replays/metrics"
    )
    if creation.value.ok:
        # Collect concrete delivery evidence as well, rather than treating HTTP 200 as a send.
        mark(page, box, note)
        pytest.fail(f"旧确认写入成功，实际模拟投向 {[p[0] for p in recipients.posted]}")
    assert creation.value.status == 409, creation.value.text()
    expect(box.get_by_role("alert")).to_contain_text("重新选择")
    expect(channel).to_have_value("")
    expect(box.get_by_label("触发阈值", exact=True)).to_have_value("1")
    expect(button(box, "添加订阅")).to_be_disabled()
    expect(box.get_by_label("我的指标订阅")).to_contain_text("暂无指标订阅")
    assert not recipients.posted
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM replay_metric_subs").fetchone()[0] == 0
        assert (
            db.execute("SELECT count(*) FROM replay_metric_events").fetchone()[0] == 0
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action='voice.metric.subscribe'"
            ).fetchone()[0]
            == 0
        )
    first = next(c for c in catalog["channels"] if c["id"] == "slot")
    assert writes[0]["confirmation_id"] == first["confirmation_id"]
    fits_screen(page)
    screenshot(page, f"round10-metric-ui-review-{width}")
    channel.select_option("slot")
    page.once("dialog", lambda prompt: prompt.dismiss())
    button(box, "添加订阅").click()
    assert len(writes) == 1
    page.once("dialog", lambda prompt: prompt.accept())
    with page.expect_response(post_metrics) as accepted:
        button(box, "添加订阅").click()
    assert accepted.value.ok, accepted.value.text()
    subscription_id = accepted.value.json()["id"]
    assert len(writes) == 2
    assert writes[1]["confirmation_id"] != writes[0]["confirmation_id"]
    assert writes[1]["channel_id"] == "slot" and writes[1]["confirm_live"] is True
    assert "synthetic-" not in str(writes)
    expect(box.get_by_label("我的指标订阅")).to_contain_text("合成值班群")
    history = mark(page, box, note)
    expect(history).not_to_contain_text(note)
    page.reload()
    box = dialog(page)
    expect(box.get_by_label("我的指标订阅")).to_contain_text("已触发 1 次")
    expect(
        box.get_by_label("最近指标事件").get_by_text("已发送", exact=True)
    ).to_have_count(1)
    fits_screen(page)
    assert box.evaluate("el => el.scrollWidth <= el.clientWidth")
    assert [p[0] for p in recipients.posted] == ["replacement"]
    assert note not in str(recipients.posted)
    assert writes[1]["confirmation_id"] not in box.inner_text()
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute("""SELECT s.id,s.tenant,s.project,s.ver,s.actor,s.channel_id,e.call_id,e.revision,e.status
        FROM replay_metric_subs s JOIN replay_metric_events e ON e.sub=s.id AND e.tenant=s.tenant
        AND e.project=s.project AND e.ver=s.ver AND e.actor=s.actor AND e.channel_id=s.channel_id""").fetchall()
        assert [tuple(row) for row in rows] == [
            (
                subscription_id,
                "jc",
                project,
                version,
                "fde",
                "slot",
                catalog["call_id"],
                1,
                "sent",
            )
        ]
    screenshot(page, f"round10-metric-ui-confirmed-{width}")


def test_metric_legacy_channel_cannot_enable_an_unbound_confirmation(
    recipients, logged_page, fdg_url
):
    page = logged_page()
    attempts = []

    def old_service(route):
        if route.request.method == "GET":
            response = route.fetch()
            payload = response.json()
            for item in payload["channels"]:
                item.pop("confirmation_id", None)
            route.fulfill(response=response, json=payload)
        else:
            attempts.append("write")
            route.fulfill(status=409, json={"detail": "未授权"})

    page.route("**/replays/metrics*", old_service)
    open_editor(page, fdg_url)
    page.once("dialog", lambda prompt: prompt.accept())
    box = dialog(page)
    choose_metric(box)
    expect(button(box, "添加订阅")).to_be_disabled()
    expect(box).to_contain_text("升级")
    screenshot(page, "round10-metric-ui-legacy-disabled")
    assert not attempts and not recipients.posted


def test_metric_refresh_cannot_silently_replace_a_selected_destination(
    recipients, logged_page, fdg_url
):
    page = logged_page(width=390)
    open_editor(page, fdg_url)
    box = dialog(page)
    channel = choose_metric(box)
    recipients.change()
    with page.expect_response(
        lambda r: r.request.method == "GET" and "/replays/metrics?" in r.url
    ):
        button(box, "刷新订阅").click()
    expect(channel).to_have_value("")
    expect(box.get_by_role("alert")).to_contain_text("重新选择")
    expect(button(box, "添加订阅")).to_be_disabled()
    assert not recipients.posted


def test_failed_catalog_recheck_does_not_repeat_subscription_or_discard_draft(
    recipients, logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    open_editor(page, fdg_url)
    note = page.get_by_role("textbox", name="修订说明", exact=True)
    note.fill("保留当前修订备注")
    box = dialog(page)
    target = choose_metric(box)
    writes = []
    failures = []

    def intercept(route):
        if route.request.method == "POST":
            writes.append(route.request.post_data_json)
            route.continue_()
        elif writes and not failures:
            failures.append("one failure")
            route.fulfill(status=503, json={"detail": "合成渠道清单暂不可用。"})
        else:
            route.continue_()

    page.route("**/replays/metrics*", intercept)

    def change_target(prompt):
        recipients.change()
        prompt.accept()

    page.once("dialog", change_target)
    with page.expect_response(post_metrics) as rejected:
        button(box, "添加订阅").click()
    assert rejected.value.status == 409
    expect(box).to_contain_text("合成渠道清单暂不可用。")
    expect(button(box, "添加订阅")).to_have_count(0)
    expect(button(box, "重试")).to_be_visible()
    screenshot(page, "round10-metric-ui-offline-390")
    button(box, "重试").click()
    expect(target).to_have_value("")
    expect(box.get_by_label("触发阈值", exact=True)).to_have_value("1")
    expect(button(box, "添加订阅")).to_be_disabled()
    assert len(writes) == len(failures) == 1 and not recipients.posted
    button(box, "关闭").click()
    expect(note).to_have_value("保留当前修订备注")
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM replay_metric_subs").fetchone()[0] == 0
