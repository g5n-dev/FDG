"""A missing cross-tab signal must not strand a returning operator on the old desk."""

import json
import re

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import fits, go
from tests.browser.test_review_browser import claim, launch
from tests.browser.test_workspace_session_handoff import MODE, OUT, desk, events


def no_signals(page):
    page.context.add_init_script("""
        delete window.BroadcastChannel;
        window.blockedSignals = 0;
        const store = Storage.prototype.setItem;
        Storage.prototype.setItem = function (k, v) {
            if (k === 'fdg:session-change') {
                window.blockedSignals++;
                throw new DOMException('Storage unavailable', 'QuotaExceededError');
            }
            return store.call(this,k,v);
        };
    """)
    page.reload()
    expect(page.get_by_label("切换租户")).to_have_value("jc")
    assert page.evaluate("typeof BroadcastChannel === 'undefined'")


def capture(page, name, width, data):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round25-account-{MODE}-{name}-{width}"
    page.screenshot(path=dest.with_suffix(".png"), animations="disabled")
    dest.with_suffix(".json").write_text(json.dumps(data, ensure_ascii=False, indent=2))


@pytest.mark.parametrize("width", [390, 1440])
def test_no_session_signals_recheck_return_without_resetting_unchanged_draft(
    logged_page, fdg_url, tmp_path, width
):
    owner = logged_page(width=width)
    no_signals(owner)
    peer = owner.context.new_page()
    peer.set_default_timeout(4500)
    go(peer, fdg_url, "account", "账户设置")
    expect(peer.get_by_label("切换租户")).to_have_value("jc")
    draft = peer.get_by_label("新密码")
    draft.fill("Synthetic-unsaved-draft")
    owner.get_by_label("切换租户").select_option("hl")
    desk(owner, "hl")
    assert owner.evaluate("window.blockedSignals") == 1
    reads = []
    peer.on(
        "response",
        lambda r: reads.append(r.status) if r.url.endswith("/api/session") else None,
    )
    peer.evaluate("window.dispatchEvent(new Event('focus'))")
    desk(peer, "hl")
    assert reads and set(reads) == {200}
    expect(draft).to_have_count(0)
    go(peer, fdg_url, "account", "账户设置")
    draft.fill("Synthetic-unsaved-draft")
    with peer.expect_response("**/api/session") as current:
        peer.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    assert current.value.json()["user"]["tenant"] == "hl"
    expect(draft).to_have_value("Synthetic-unsaved-draft")
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    peer.reload()
    expect(peer.get_by_label("切换租户")).to_have_value("hl")
    expect(draft).to_have_value("")
    capture(
        peer,
        "switch",
        width,
        {
            "active": "hl",
            "same_draft_preserved": True,
            "reads": reads,
            "events": events(tmp_path),
        },
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("trigger", ["focus", "visibilitychange"])
def test_invitee_return_after_logout_no_signals_removes_old_question(
    logged_page, fdg_url, tmp_path, width, trigger
):
    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    expert = logged_page(campaign["packets"][0]["expert"], width=width)
    no_signals(expert)
    original = expert.context.new_page()
    original.set_default_timeout(5000)
    original.goto(fdg_url + "/#tasks")
    doc = claim(original)
    target = original.url
    assert "#invite/" in target and doc["revision"] == 0
    expect(original.locator(".rev-quote").last).to_have_text("往后推一天，还是这个点。")
    go(expert, fdg_url, "account", "账户设置")
    expert.locator("#out").click()
    expect(expert.get_by_label("账号", exact=True)).to_be_visible()
    assert expert.evaluate("window.blockedSignals") == 1
    original.evaluate(
        """kind => (kind === 'focus' ? window : document).dispatchEvent(new Event(kind))""",
        trigger,
    )
    expect(original.get_by_label("账号", exact=True)).to_be_visible(timeout=2200)
    expect(original.locator(".rev-quote,[data-answer]")).to_have_count(0)
    expect(original).not_to_have_url(re.compile(r"#invite/"), timeout=1800)
    original.goto(target)
    expect(original.get_by_label("账号", exact=True)).to_be_visible()
    expect(original.locator(".rev-quote,[data-answer]")).to_have_count(0)
    assert events(tmp_path) == [
        ["jc", campaign["packets"][0]["expert"], "session.logout"]
    ]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE action IN ('reviews.save','reviews.submit')"
            ).fetchone()[0]
            == 0
        )
    capture(
        original,
        "invite-" + trigger,
        width,
        {
            "questions_shown_after_logout": 0,
            "review_writes": 0,
            "events": events(tmp_path),
        },
    )


def test_disabled_broadcast_constructor_keeps_storage_handoff(
    logged_page, fdg_url, tmp_path
):
    owner = logged_page(width=390)
    owner.context.add_init_script("""
      window.attempts = 0;
      window.BroadcastChannel = class {
        constructor(name) {
          if(name === 'fdg:session-change') window.attempts++
          throw new DOMException('Disabled by browser', 'SecurityError')
        }
      }
    """)
    owner.reload()
    desk(owner, "jc")
    assert owner.evaluate("window.attempts") > 0
    peer = owner.context.new_page()
    peer.set_default_timeout(4500)
    peer.goto(fdg_url)
    desk(peer, "jc")
    assert peer.evaluate("window.attempts") > 0
    with peer.expect_response("**/api/session") as checked:
        owner.get_by_label("切换租户").select_option("hl")
    assert checked.value.json()["user"]["tenant"] == "hl"
    desk(peer, "hl")
    desk(owner, "hl")
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    capture(
        peer,
        "disabled",
        390,
        {
            "constructor_attempts": peer.evaluate("window.attempts"),
            "active": "hl",
            "events": events(tmp_path),
        },
    )


def test_return_with_delayed_previous_check_prefers_current_workspace(
    logged_page, fdg_url, tmp_path
):
    owner = logged_page(width=390)
    no_signals(owner)
    peer = owner.context.new_page()
    peer.set_default_timeout(4000)
    go(peer, fdg_url, "account", "账户设置")
    delayed = []

    def old(route):
        delayed.append((route, route.fetch()))
        peer.evaluate("document.documentElement.dataset.fdgSession = 'held'")

    peer.route("**/api/session", old, times=1)
    with peer.expect_request("**/api/session"):
        peer.evaluate("window.dispatchEvent(new Event('focus'))")
    expect(peer.locator("html")).to_have_attribute(
        "data-fdg-session", "held", timeout=4000
    )
    owner.get_by_label("切换租户").select_option("hl")
    desk(owner, "hl")
    assert owner.evaluate("window.blockedSignals") == 1
    assert len(delayed) == 1 and delayed[0][1].json()["user"]["tenant"] == "jc"
    peer.evaluate("window.dispatchEvent(new Event('focus'))")
    desk(peer, "hl")
    delayed[0][0].fulfill(response=delayed[0][1])
    desk(peer, "hl")
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    capture(
        peer, "late", 390, {"initial": "jc", "active": "hl", "events": events(tmp_path)}
    )
