"""Exercise the boundary between unclaimed work and an actual mock request."""

import json
from contextlib import closing
from pathlib import Path
from threading import Event

import pytest
from playwright.sync_api import expect

from fdg import replay_metrics as metrics, replay_notify
from fdg.core import connect
from fdg.main import create_app
from tests.next import test_metric_confirmation_handoff as ui
from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_metric_subscriptions_ui import dialog, open_editor
from tests.support import client_for
from tests.test_metric_membership_closure import restore, suspend
from tests.test_metric_upgrade_closure import legacy_queue

recipients = ui.recipients
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


@pytest.mark.parametrize(
    "width,legacy",
    [
        pytest.param(width, old, id=f"{width}-upgrade" if old else str(width))
        for old in (False, True)
        for width in (390, 1440)
    ],
)
def test_member_change_before_claim_and_after_mock_acceptance(
    recipients, logged_page, fdg_url, tmp_path, monkeypatch, width, legacy
):
    path = tmp_path / "browser.sqlite3"
    owner = logged_page(width=width, height=880)
    project, version = open_editor(owner, fdg_url)
    link = owner.url
    app = create_app(path, testing=True)
    first_claim, allow_claim, first_done = Event(), Event(), Event()
    accepted, allow_reply, second_done = Event(), Event(), Event()
    deliver, post = metrics._deliver, replay_notify._post
    observed = []

    def claim(db, key):
        observed.append(key)
        if len(observed) == 1:
            first_claim.set()
            assert allow_claim.wait(20)
        deliver(db, key)
        (first_done if len(observed) == 1 else second_done).set()

    def late(*args):
        post(*args)
        if len(observed) > 1:
            accepted.set()
            assert allow_reply.wait(20)

    monkeypatch.setattr(metrics, "_deliver", claim)
    monkeypatch.setattr(replay_notify, "_post", late)
    box = dialog(owner)
    ui.choose_metric(box)
    owner.once("dialog", lambda prompt: prompt.accept())
    with owner.expect_response(ui.post_metrics) as initial:
        button(box, "添加订阅").click()
    assert initial.value.ok and initial.value.request.headers["x-tenant"] == "jc"
    sid = initial.value.json()["id"]
    expect(box.get_by_label("我的指标订阅")).to_contain_text("合成值班群")

    def annotate(page, revision):
        button(page.get_by_role("dialog", name="指标订阅"), "关闭").click()
        page.get_by_role("textbox", name="修订说明", exact=True).fill(
            f"仅供合成核验{revision}"
        )
        button(page, "保存标注").click()
        expect(
            page.get_by_label("修订历史").locator(f"option[value='{revision}']")
        ).to_have_count(1)

    def reopen():
        page = logged_page(width=width, height=880)
        page.goto(link)
        return page, dialog(page)

    def rows():
        with connect(path) as db:
            return [
                dict(row)
                for row in db.execute(
                    """SELECT id,tenant,project,ver,actor,revision,call_id,status
                 FROM replay_metric_events WHERE sub=? ORDER BY revision""",
                    (sid,),
                )
            ]

    with closing(client_for(app, "admin")) as admin:
        try:
            annotate(owner, 1)
            assert first_claim.wait(10)
            assert rows()[0]["status"] == "queued"
            if legacy:
                legacy_queue(app.state.connect)
            suspend(admin, False)
            restore(admin, False)
            if legacy:
                assert rows()[0]["status"] == "queued"
                create_app(path, testing=True)
            allow_claim.set()
            assert first_done.wait(10)
            assert not recipients.posted
            page, box = reopen()
            recent = box.get_by_label("最近指标事件")
            expect(recent).to_contain_text("已取消")
            expect(recent).to_contain_text("未发送")
            expect(recent).to_contain_text("标注修订 1")
            annotate(page, 2)
            assert accepted.wait(10)
            assert [r["status"] for r in rows()] == ["cancelled", "sending"]
            suspend(admin, False)
            restore(admin, False)
            allow_reply.set()
            assert second_done.wait(10)
        finally:
            allow_claim.set()
            allow_reply.set()

    final, box = reopen()
    expect(box.get_by_label("最近指标事件")).to_contain_text("标注修订 2")
    button(box, "关闭").click()
    expect(box).not_to_be_visible()
    # Reload starts a read for the annotation strip. Opening the dialog
    # cancels that read and starts another one at the same URL. Consume the
    # first response before opening the dialog so the lookup is unambiguous.
    endpoint = "**/replays/metrics?*"
    with final.expect_response(endpoint) as strip:
        final.reload()
    assert strip.value.ok and strip.value.json()["revision"] == 2
    with final.expect_response(endpoint) as lookup:
        box = dialog(final)
    assert lookup.value.ok
    data = lookup.value.json()
    mine = next(item for item in data["items"] if item["id"] == sid)
    assert (mine["events"], mine["unconfirmed"], mine["last_status"]) == (2, 0, "sent")
    recent = box.get_by_label("最近指标事件")
    expect(recent.get_by_text("已发送", exact=True)).to_have_count(1)
    expect(recent.get_by_text("已取消", exact=True)).to_have_count(1)
    expect(recent).to_contain_text("标注修订 2")
    fits_screen(final)
    assert box.evaluate("box=>box.scrollWidth<=box.clientWidth")
    recent.scroll_into_view_if_needed()
    stored = rows()
    assert [r["status"] for r in stored] == ["cancelled", "sent"]
    assert [r["revision"] for r in stored] == [1, 2]
    assert (
        [r["id"] for r in stored]
        == observed
        == [r["id"] for r in reversed(data["recent"])]
    )
    assert all(
        (r["tenant"], r["actor"], r["project"], r["ver"], r["call_id"])
        == ("jc", "fde", project, version, data["call_id"])
        for r in stored
    )
    assert len(recipients.posted) == 1 and recipients.posted[0][0] == "original"
    assert "仅供合成核验" not in str(recipients.posted)
    with connect(path) as db:
        assert [
            r[0] for r in db.execute("SELECT event FROM replay_metric_receipts")
        ] == [observed[1]]
    OUT.mkdir(parents=True, exist_ok=True)
    base = OUT / (
        f"round37-upgrade-{width}" if legacy else f"round36-membership-{width}"
    )
    final.screenshot(path=base.with_suffix(".png"), animations="disabled")
    base.with_suffix(".json").write_text(
        json.dumps(
            dict(
                width=width,
                subscription=sid,
                events=stored,
                mock_posts=1,
                external_calls=0,
                before_claim="queued",
                before_late_reply="sending",
                unconfirmed=mine["unconfirmed"],
                reloaded=True,
            ),
            indent=2,
        )
    )
