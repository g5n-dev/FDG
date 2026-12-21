"""One browser profile shares its active workspace. No uncertain write may be replayed."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go

MODE = os.getenv("FDG_TEST_FRONTEND", "native")
OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"


def capture(page, step, width, report):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    base = OUT / f"round18-account-{MODE}-{step}-{width}"
    page.screenshot(path=base.with_suffix(".png"), animations="disabled")
    base.with_suffix(".json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2)
    )


def desk(page, tenant):
    expect(page.get_by_label("切换租户")).to_have_value(tenant, timeout=3000)
    expect(page.locator(".wb-top")).to_contain_text(
        "全轨迹接入" if tenant == "jc" else "仅输入输出"
    )
    expect(page.get_by_role("heading", name="FDE 大盘", exact=True)).to_be_visible()


def events(tmp_path):
    with connect(tmp_path / "browser.sqlite3") as db:
        return [
            list(row)
            for row in db.execute(
                "SELECT tenant,actor,action FROM events WHERE action IN "
                "('session.switch','session.password','session.logout') ORDER BY id"
            )
        ]


@pytest.mark.parametrize("width", [390, 1440])
def test_rotation_then_switch_and_logout_reconcile_both_tabs(
    logged_page, fdg_url, tmp_path, width
):
    owner = logged_page(width=width)
    peer = owner.context.new_page()
    peer.set_default_timeout(5000)
    peer.goto(fdg_url)
    desk(peer, "jc")
    go(owner, fdg_url, "account", "账户设置")
    owner.get_by_label("当前密码").fill("Fdg-test-2026!")
    owner.get_by_label("新密码").fill("Local-example-2027!")
    reads = []
    peer.on(
        "response",
        lambda r: reads.append(r.status) if r.url.endswith("/api/session") else None,
    )
    with owner.expect_response("**/api/password") as changed:
        button(owner, "保存密码").click()
    assert changed.value.ok
    assert events(tmp_path) == [["jc", "fde", "session.password"]]
    expect(owner.get_by_label("当前密码")).to_have_value("")
    desk(peer, "jc")
    with peer.expect_response("**/api/switch") as moved:
        peer.get_by_label("切换租户").select_option("hl")
    assert moved.value.status == 200
    assert reads and set(reads) == {200}
    desk(peer, "hl")
    desk(owner, "hl")
    assert owner.request.get(fdg_url + "/api/session").json()["user"]["tenant"] == "hl"
    expect(owner.get_by_label("当前密码")).to_have_count(0)
    peer.reload()
    desk(peer, "hl")
    expected = [["jc", "fde", "session.password"], ["hl", "fde", "session.switch"]]
    assert events(tmp_path) == expected
    capture(
        owner,
        "rotated",
        width,
        {"peer_reads": reads, "events": expected, "active": "hl", "tabs": 2},
    )
    go(peer, fdg_url, "account", "账户设置")
    peer.locator("#out").click()
    expect(peer.get_by_label("账号", exact=True)).to_be_visible()
    expect(owner.get_by_label("账号", exact=True)).to_be_visible(timeout=3000)
    assert events(tmp_path) == expected + [["hl", "fde", "session.logout"]]
    owner.reload()
    expect(owner.get_by_label("账号", exact=True)).to_be_visible()


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("committed", [True, False])
def test_uncertain_switch_recovers_current_workspace_without_repeating_write(
    logged_page, fdg_url, tmp_path, width, committed
):
    page = logged_page(width=width)
    desk(page, "jc")
    go(page, fdg_url, "account", "账户设置")
    requests = []
    statuses = []

    def interrupted(route):
        requests.append(route.request.post_data_json["tenant"])
        if committed:
            result = route.fetch()
            assert result.ok and result.json()["user"]["tenant"] == "hl"
        route.fulfill(status=503, json={"detail": "模拟响应中断"})

    def delayed_read(route):
        statuses.append(503)
        route.fulfill(status=503, json={"detail": "模拟读取中断"})

    page.route("**/api/switch", interrupted)
    page.route("**/api/session", delayed_read, times=1)
    page.get_by_label("切换租户").select_option("hl")
    retry = button(page, "重新核对登录状态")
    expect(retry).to_be_visible(timeout=3000)
    assert requests == ["hl"] and statuses == [503]
    expect(page.locator(".wb-view")).to_have_count(0)
    expect(page.get_by_label("切换租户")).to_have_count(0)
    with page.expect_response("**/api/session") as checked:
        retry.click()
    actual = "hl" if committed else "jc"
    assert checked.value.ok and checked.value.json()["user"]["tenant"] == actual
    desk(page, actual)
    expected = [["hl", "fde", "session.switch"]] if committed else []
    assert requests == ["hl"] and events(tmp_path) == expected
    capture(
        page,
        "applied" if committed else "unwritten",
        width,
        {
            "target": "hl",
            "active": actual,
            "attempts": requests,
            "reads": [503, 200],
            "events": expected,
        },
    )
    page.reload()
    desk(page, actual)
    assert requests == ["hl"] and events(tmp_path) == expected


@pytest.mark.parametrize("width", [390, 1440])
def test_peer_switch_during_case_read_failure_can_resume_only_in_current_workspace(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_issue_optimization import new_issue

    edit = logged_page(width=width)
    peer = edit.context.new_page()
    peer.goto(fdg_url)
    desk(peer, "jc")
    title = "切换中保留的日期纠错单"
    case = new_issue(edit, fdg_url, title)
    edit.route(
        "**/api/session",
        lambda r: r.fulfill(status=503, json={"detail": "模拟会话读取中断"}),
        times=1,
    )
    with edit.expect_response("**/api/session") as stopped:
        peer.get_by_label("切换租户").select_option("hl")
    assert stopped.value.status == 503
    desk(peer, "hl")
    retry = button(edit, "重新核对登录状态")
    expect(retry).to_be_visible()
    expect(edit.locator("body")).not_to_contain_text(title)
    expect(edit.locator(".wb-view")).to_have_count(0)
    assert case not in edit.url
    with edit.expect_response("**/api/dashboard") as restored:
        retry.click()
    assert restored.value.ok and restored.value.request.headers["x-tenant"] == "hl"
    assert not restored.value.json()["cases"]
    desk(edit, "hl")
    expect(edit.locator("body")).not_to_contain_text(title)
    with edit.expect_response("**/api/dashboard") as original:
        edit.get_by_label("切换租户").select_option("jc")
    assert original.value.ok and original.value.request.headers["x-tenant"] == "jc"
    summary = original.value.json()
    assert [item["id"] for item in summary["cases"]] == [case]
    counts = {row["id"]: row["open"] for row in summary["portfolio"]}
    assert counts["jc"] == 1 and counts["hl"] == 0
    desk(edit, "jc")
    desk(peer, "jc")
    edit.goto(fdg_url + "/#cases/" + case)
    expect(edit.get_by_role("heading", name=title, exact=True)).to_be_visible()
    edit.reload()
    expect(edit.get_by_role("heading", name=title, exact=True)).to_be_visible()
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = [
            list(row)
            for row in db.execute(
                "SELECT tenant,id,sample_id,state,version FROM cases WHERE id=?",
                (case,),
            )
        ]
        history = [
            list(row)
            for row in db.execute(
                "SELECT tenant,version,actor FROM case_updates WHERE case_id=?", (case,)
            )
        ]
    assert rows == [["jc", case, "MC-01", "new", 1]]
    assert history == [["jc", 1, "fde"]]
    assert events(tmp_path) == [
        ["hl", "fde", "session.switch"],
        ["jc", "fde", "session.switch"],
    ]
    capture(
        edit,
        "case",
        width,
        {
            "rows": rows,
            "history": history,
            "counts": counts,
            "session_failure": 503,
            "events": events(tmp_path),
        },
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_uncertain_password_result_only_rechecks_session(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "account", "账户设置")
    page.get_by_label("当前密码").fill("Fdg-test-2026!")
    page.get_by_label("新密码").fill("Local-recovery-2027!")
    writes = []

    def lost(route):
        original = route.fetch()
        assert original.ok
        writes.append(original.status)
        route.fulfill(status=503, json={"detail": "模拟改密回执中断"})

    page.route("**/api/password", lost)
    page.route(
        "**/api/session",
        lambda r: r.fulfill(status=503, json={"detail": "模拟无法核对登录状态"}),
        times=1,
    )
    button(page, "保存密码").click()
    retry = button(page, "重新核对登录状态")
    expect(retry).to_be_visible()
    expect(page.get_by_label("当前密码")).to_have_count(0)
    expect(page.locator("body")).not_to_contain_text("密码已更新")
    with page.expect_response("**/api/session") as checked:
        retry.click()
    assert checked.value.ok
    desk(page, "jc")
    expect(page.locator("body")).to_contain_text("密码操作的结果尚未确认")
    assert events(tmp_path) == [["jc", "fde", "session.password"]] and writes == [200]
    with page.expect_response("**/api/switch") as switched:
        page.get_by_label("切换租户").select_option("hl")
    assert switched.value.ok
    desk(page, "hl")
    assert events(tmp_path) == [
        ["jc", "fde", "session.password"],
        ["hl", "fde", "session.switch"],
    ]
    assert writes == [200]


@pytest.mark.parametrize("width", [390, 1440])
def test_failed_initial_session_read_does_not_prompt_a_second_login(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    go(page, fdg_url, "account", "账户设置")
    responses = []
    page.on(
        "response",
        lambda r: (
            responses.append(r.status) if r.url.endswith("/api/session") else None
        ),
    )
    page.route(
        "**/api/session",
        lambda r: r.fulfill(status=503, json={"detail": "模拟登录状态读取失败"}),
        times=1,
    )
    page.reload()
    expect(button(page, "重新连接")).to_be_visible(timeout=2500)
    expect(page.get_by_label("账号", exact=True)).to_have_count(0)
    assert responses == [503]
    button(page, "重新连接").click()
    expect(page.get_by_role("heading", name="账户设置", exact=True)).to_be_visible()
    assert responses == [503, 200]
    assert events(tmp_path) == []
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE actor='fde' AND action='session.login'"
            ).fetchone()[0]
            == 1
        )
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_customer_draft_survives_peer_switch_and_return_reads_current_workspace(
    logged_page, fdg_url, tmp_path, width
):
    from tests.browser.test_service_handoff import open_form, operator_link

    owner = logged_page(width=width)
    url = operator_link(owner, fdg_url)
    visitor = owner.context.new_page()
    visitor.set_default_timeout(5000)
    draft = "只在当前本地页面保留的合成反馈"
    open_form(visitor, url, draft)
    owner.goto(fdg_url + "/#dashboard")
    desk(owner, "jc")
    owner.get_by_label("切换租户").select_option("hl")
    desk(owner, "hl")
    expect(visitor.get_by_role("textbox")).to_have_value(draft)
    visitor.goto(fdg_url + "/#dashboard")
    desk(visitor, "hl")
    visitor.reload()
    desk(visitor, "hl")
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 0
    fits(visitor)


def test_workspace_storage_fallback_rechecks_both_tabs(logged_page, fdg_url, tmp_path):
    owner = logged_page(width=390)
    context = owner.context
    external = []

    def local_only(route):
        if route.request.url.startswith(fdg_url + "/"):
            route.continue_()
        else:
            external.append(route.request.url)
            route.abort()

    context.route("**/*", local_only)
    context.add_init_script("""
        delete window.BroadcastChannel;
        window.sessionSignals = 0;
        addEventListener("storage", (e) => {
          if (e.key === "fdg:session-change") window.sessionSignals++;
        });
    """)
    owner.reload()
    desk(owner, "jc")
    peer = context.new_page()
    peer.goto(fdg_url)
    desk(peer, "jc")
    assert all(
        page.evaluate("typeof BroadcastChannel === 'undefined'")
        for page in (owner, peer)
    )
    reads = []
    peer.on(
        "response",
        lambda r: reads.append(r.status) if r.url.endswith("/api/session") else None,
    )
    with peer.expect_response("**/api/session") as current:
        owner.get_by_label("切换租户").select_option("hl")
    assert current.value.json()["user"]["tenant"] == "hl"
    for page in (owner, peer):
        desk(page, "hl")
        fits(page)
    signals = peer.evaluate("window.sessionSignals")
    assert signals == 1 and reads == [200] and not external
    assert events(tmp_path) == [["hl", "fde", "session.switch"]]
    active = [p.get_by_label("切换租户").input_value() for p in (owner, peer)]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / f"round18-account-{MODE}-fallback.json").write_text(
        json.dumps(
            {
                "frontend": MODE,
                "broadcast_channel": owner.evaluate(
                    "typeof BroadcastChannel !== 'undefined'"
                ),
                "signals": signals,
                "reads": reads,
                "events": events(tmp_path),
                "active": active,
                "external": len(external),
            },
            indent=2,
        )
    )
