"""From the Next.js export to a persisted queue, including lost-response recovery."""

import os
from pathlib import Path
import re

import pytest
from playwright.sync_api import expect


def capture(page, view, width):
    # Only the synthetic workspace is captured, after login and outside credential dialogs.
    if folder := os.environ.get("FDG_TEST_SCREENSHOTS"):
        page.screenshot(
            path=Path(folder) / f"{view}-{width}.png",
            full_page=True,
            animations="disabled",
        )


def run_button(page):
    return page.get_by_role("button", name="冻结样本并启动迭代")


def request(page, path):
    session = page.request.get(path.split("/api/")[0] + "/api/session").json()
    result = page.request.get(path, headers={"X-Tenant": session["user"]["tenant"]})
    assert result.ok, result.text()
    return result.json()


@pytest.mark.parametrize("width", [390, 1440])
def test_dashboard_to_background_approval_after_browser_closes(
    logged_page, fdg_url, width
):
    page = logged_page(width=width)
    main = page.locator(".wb-view")
    expect(main.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    expect(main.get_by_text("75%", exact=True)).to_be_visible()
    capture(page, "dashboard", width)
    main.get_by_label("仅看 80 分及以上").check()
    expect(main.get_by_text("客服追问 · 改期时变更门店")).to_have_count(0)
    main.get_by_role("link", name="自动迭代", exact=True).click()
    expect(page.get_by_label("达标后自动提交一次独立验收")).to_be_checked()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    capture(page, "setup", width)
    with page.expect_response("**/api/optimization/automated-runs") as response:
        run_button(page).click()
    ident = response.value.json()["id"]
    page.close()
    resumed = logged_page(width=width)
    resumed.goto(f"{fdg_url}/#automation/{ident}")
    expect(resumed.get_by_text("待审批", exact=True)).to_be_visible(timeout=12000)
    expect(resumed.get_by_text("2 → 0", exact=True)).to_be_visible()
    expect(resumed.get_by_text("9 / 2000", exact=True)).to_be_visible()
    expect(resumed.get_by_text("0 / 80", exact=True)).to_be_visible()
    expect(resumed.get_by_text("120 / 120", exact=True)).to_be_visible()
    assert resumed.evaluate("document.documentElement.scrollWidth <= innerWidth")
    capture(resumed, "result", width)
    result = request(resumed, fdg_url + "/api/optimization/" + ident)
    assert result["state"] == "approval" and result["target"]["pct"] == 0
    assert "approval" not in result and not result["target"]["owner_run"]
    resumed.get_by_role("link", name="查看审批与实验").click()
    expect(resumed.get_by_text("等待另一名业务审批人", exact=False)).to_be_visible()
    expect(resumed.locator("[data-opt=approve]")).to_have_count(0)
    approver = logged_page("approver")
    approver.goto(f"{fdg_url}/#experiments/{ident}")
    expect(approver.locator("[data-opt=approve]")).to_be_visible()
    expect(approver.locator('[href="#automation"]')).to_have_count(0)


def test_lost_creation_receipt_and_explicit_gate(logged_page, fdg_url):
    page = logged_page()
    url = fdg_url + "/#automation"
    page.goto(url)
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    operations = []

    def drop_first_response(route):
        operations.append(route.request.post_data_json["operation"])
        if len(operations) == 1:
            assert route.fetch().ok
            route.abort()
        else:
            route.continue_()

    page.route("**/api/optimization/automated-runs", drop_first_response)
    with page.expect_response("**/automated-runs/receipt/*") as recovered:
        run_button(page).click()
    page.wait_for_url(re.compile("#automation/opt_"))
    expect(page.get_by_role("status")).to_have_text("待独立验收")
    assert operations == [recovered.value.json()["operation"]]
    assert recovered.value.request.method == "GET"
    assert page.url.endswith("/" + recovered.value.json()["run_id"])
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 1
    page.get_by_role("button", name="提交一次独立验收").click()
    expect(page.get_by_role("status")).to_have_text("待审批")
    page.get_by_role("button", name="停止任务").click()
    page.get_by_role("button", name="确认停止").click()
    expect(page.get_by_role("status")).to_have_text("已停止")
    page.reload()
    expect(page.get_by_role("status")).to_have_text("已停止")


CREATE = "**/api/optimization/automated-runs"
RECEIPT = CREATE + "/receipt/*"


@pytest.mark.parametrize("width", [390, 1440])
def test_creation_recovers_after_lost_reply_and_reload(logged_page, fdg_url, width):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    page.get_by_label("任务名称", exact=True).fill("合成任务不写入浏览器")
    created = []
    writes = []
    page.on(
        "request",
        lambda r: writes.append(r) if r.url.endswith("/automated-runs") else None,
    )

    def drop(route):
        reply = route.fetch()
        assert reply.ok
        created.append(reply.json()["id"])
        route.abort()

    page.route(CREATE, drop, times=1)
    page.route(RECEIPT, lambda r: r.abort(), times=1)
    run_button(page).click()
    retry = page.get_by_role("button", name="重新核对建单回执")
    expect(retry).to_be_visible()
    expect(run_button(page)).to_be_disabled()
    op = writes[0].post_data_json["operation"]
    storage = page.evaluate("JSON.stringify(localStorage)")
    assert op in storage and "合成任务不写入浏览器" not in storage
    assert "sample_ids" not in storage and "sample_bindings" not in storage
    with page.expect_response(RECEIPT) as recovered:
        page.reload()
    assert recovered.value.request.method == "GET"
    assert recovered.value.json()["operation"] == op
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    assert len(writes) == 1 and page.url.endswith("/" + created[0])
    assert op not in page.evaluate("JSON.stringify(localStorage)")
    tasks = request(page, fdg_url + "/api/optimization")["runs"]
    assert [(run["id"], run["used"]) for run in tasks] == [(created[0], 9)]
    page.goto(fdg_url + "/#automation")
    expect(run_button(page)).to_be_enabled()


@pytest.mark.parametrize("width,legacy", [(390, False), (1440, False), (1440, True)])
def test_creation_recovers_after_service_restart(
    logged_page, fdg_url, restart_fdg, width, legacy
):
    # The acceptance path names three environments: same page, reload, and a
    # service restart. The restart fixture keeps the port (browser storage is
    # origin-scoped) and the database, so the receipt lookup after the process
    # comes back must hand the original queue task over instead of re-posting.
    page = logged_page(width=width)
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    page.get_by_label("任务名称", exact=True).fill("重启服务找回原任务")
    created = []
    writes = []
    page.on(
        "request",
        lambda r: writes.append(r) if r.url.endswith("/automated-runs") else None,
    )

    def drop(route):
        reply = route.fetch()
        assert reply.ok
        created.append(reply.json()["id"])
        route.abort()

    page.route(CREATE, drop, times=1)
    page.route(RECEIPT, lambda r: r.abort(), times=1)
    run_button(page).click()
    expect(page.get_by_role("button", name="重新核对建单回执")).to_be_visible()
    expect(run_button(page)).to_be_disabled()
    op = writes[0].post_data_json["operation"]
    assert op in page.evaluate("JSON.stringify(localStorage)")

    if legacy:
        # Recreate the key written by the previous release before the restart.
        user = page.request.get(fdg_url + "/api/session").json()["user"]
        page.evaluate(
            """async ([tenant, id]) => {
                const prefix = 'fdg.automation.'
                const record = Object.keys(localStorage).find(k => k.startsWith(prefix))
                const bytes = new TextEncoder().encode(JSON.stringify([tenant, id]))
                const hash = await crypto.subtle.digest('SHA-256', bytes)
                const oldKey = prefix + Array.from(new Uint8Array(hash),
                    b => b.toString(16).padStart(2, '0')).join('')
                if (!record || record === oldKey) throw Error('missing endpoint-specific key')
                localStorage.setItem(oldKey, localStorage.getItem(record))
                localStorage.removeItem(record)
            }""",
            [user["tenant"], user["id"]],
        )
    restart_fdg()

    with page.expect_response(RECEIPT) as recovered:
        page.reload()
    assert recovered.value.request.method == "GET"
    assert recovered.value.json()["operation"] == op
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    assert len(writes) == 1 and page.url.endswith("/" + created[0])
    assert op not in page.evaluate("JSON.stringify(localStorage)")
    tasks = request(page, fdg_url + "/api/optimization")["runs"]
    assert [(run["id"], run["used"]) for run in tasks] == [(created[0], 9)]
    # One more reload after the queue answered must not create another run.
    page.reload()
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    assert len(writes) == 1
    page.goto(fdg_url + "/#automation")
    expect(run_button(page)).to_be_enabled()


def test_unwritten_creation_retry_requires_same_parameters(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    gate = page.get_by_label("达标后自动提交一次独立验收")
    gate.uncheck()
    writes = []

    def interrupt(route):
        writes.append(route.request.post_data_json)
        if len(writes) == 1:
            route.abort()
        else:
            route.continue_()

    page.route(CREATE, interrupt)
    run_button(page).click()
    expect(page.locator("main")).to_contain_text("未查到建单回执")
    page.reload()
    expect(page.locator("main")).to_contain_text("未查到建单回执")
    assert len(writes) == 1
    run_button(page).click()
    expect(page.locator("main")).to_contain_text("与原配置不一致")
    assert len(writes) == 1
    gate.uncheck()
    run_button(page).click()
    expect(page.get_by_role("status")).to_have_text("待独立验收", timeout=12000)
    assert len(writes) == 2 and writes[0] == writes[1]


def test_creation_abandon_requires_explicit_confirmation(logged_page, fdg_url):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    page.route(CREATE, lambda route: route.abort(), times=1)
    with page.expect_request(CREATE) as original:
        run_button(page).click()
    op = original.value.post_data_json["operation"]
    abandon = page.get_by_role("button", name="放弃本次重试")
    expect(abandon).to_be_visible()
    page.once("dialog", lambda dialog: dialog.dismiss())
    abandon.click()
    expect(abandon).to_be_visible()
    assert op in page.evaluate("JSON.stringify(localStorage)")
    page.once("dialog", lambda dialog: dialog.accept())
    abandon.click()
    expect(abandon).to_have_count(0)
    assert op not in page.evaluate("JSON.stringify(localStorage)")
    assert not request(page, fdg_url + "/api/optimization")["runs"]
    page.get_by_label("任务名称", exact=True).fill("另一个合成计划")
    with page.expect_response(CREATE) as created:
        run_button(page).click()
    assert created.value.ok and created.value.request.post_data_json["operation"] != op
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 1


def test_creation_in_another_tab_reconciles_before_new_work(logged_page, fdg_url):
    page = logged_page()
    other = page.context.new_page()
    url = fdg_url + "/#automation"
    for tab in (page, other):
        tab.goto(url)
        tab.get_by_label("达标后自动提交一次独立验收").uncheck()
        expect(run_button(tab)).to_be_enabled()
    writes = []
    page.context.on(
        "request",
        lambda r: (
            writes.append(r.post_data_json["operation"])
            if r.url.endswith("/automated-runs")
            else None
        ),
    )

    def lose_reply(route):
        assert route.fetch().ok
        route.abort()

    page.route(CREATE, lose_reply, times=1)
    page.route(RECEIPT, lambda r: r.abort(), times=1)
    run_button(page).click()
    retry = page.get_by_role("button", name="重新核对建单回执")
    expect(retry).to_be_visible()
    with other.expect_response(RECEIPT) as receipt:
        run_button(other).click()
    other.wait_for_url(re.compile("#automation/opt_"))
    assert writes == [receipt.value.json()["operation"]]
    retry.click()
    page.wait_for_url(other.url)
    assert len(writes) == 1

    # A new, explicit action with the same settings is a different intention.
    page.goto(url)
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    run_button(page).click()
    page.wait_for_url(re.compile("#automation/opt_"))
    assert len(set(writes)) == 2 and page.url != other.url
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 2


def test_creation_requires_a_durable_marker_before_post(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    expect(run_button(page)).to_be_enabled()
    writes = []
    page.on(
        "request",
        lambda r: writes.append(r) if r.url.endswith("/automated-runs") else None,
    )
    page.evaluate("""() => {
        const set = Storage.prototype.setItem
        Storage.prototype.setItem = function (key, value) {
            if (key.startsWith('fdg.automation.')) throw new DOMException('QuotaExceededError')
            set.call(this, key, value)
        }
    }""")
    run_button(page).click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text(
        "无法保存建单操作号"
    )
    assert not writes
    page.reload()
    run_button(page).click()
    page.wait_for_url(re.compile("#automation/opt_"))
    assert len(writes) == 1


def test_temporarily_unreadable_creation_does_not_lose_the_receipt(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    writes = []
    page.on(
        "request",
        lambda r: writes.append(r) if r.url.endswith("/automated-runs") else None,
    )
    page.route(CREATE, lambda route: route.abort(), times=1)
    run_button(page).click()
    expect(page.locator("main")).to_contain_text("未查到建单回执")
    operation = writes[0].post_data_json["operation"]
    page.add_init_script("""(() => {
        const get = Storage.prototype.getItem
        Storage.prototype.getItem = function(key) {
            if (key.startsWith('fdg.automation.')) throw new DOMException('SecurityError')
            return get.call(this, key)
        }
        window.restoreRead = () => { Storage.prototype.getItem = get }
    })()""")
    page.reload()
    expect(page.locator("main")).to_contain_text("无法读取本地建单记录")
    expect(run_button(page)).to_be_disabled()
    page.evaluate("window.restoreRead()")
    with page.expect_response(RECEIPT) as recovered:
        page.get_by_role("button", name="重新核对建单回执").click()
    assert recovered.value.json()["operation"] == operation
    assert len(writes) == 1


def test_corrupt_creation_record_is_discarded_instead_of_blocking(logged_page, fdg_url):
    # A record that no longer parses must not pin the entry in an unconfirmed
    # loop with no exit. It is removed once and the entry becomes usable.
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    # First persist a real record by losing its reply.
    page.route(CREATE, lambda route: route.abort(), times=1)
    run_button(page).click()
    expect(page.locator("main")).to_contain_text("未查到建单回执")
    expect(page.locator("main")).to_contain_text("重新核对建单回执")
    assert page.evaluate("""() => {
        const keys = Object.keys(localStorage).filter((k) => k.startsWith('fdg.automation.'))
        for (const key of keys) localStorage.setItem(key, '{broken')
        return keys.length
    }""") == 1
    page.reload()
    expect(run_button(page)).to_be_enabled()
    page.get_by_label("任务名称", exact=True).fill("损坏记录恢复测试")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    with page.expect_response(CREATE) as created:
        run_button(page).click()
    assert created.value.ok
    page.wait_for_url(re.compile("#automation/opt_"))
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 1


def test_creation_timeout_and_wrong_receipt_never_repost(logged_page, fdg_url):
    page = logged_page(width=390)
    page.goto(fdg_url + "/#automation")
    page.get_by_label("达标后自动提交一次独立验收").uncheck()
    page.clock.install()
    held = []
    posts = []
    page.on(
        "request",
        lambda r: posts.append(r) if r.url.endswith("/automated-runs") else None,
    )

    def stall(route):
        assert route.fetch().ok
        held.append(route)
        page.evaluate("n => document.documentElement.dataset.held = n", len(held))

    page.route(CREATE, stall, times=1)
    page.route(RECEIPT, stall, times=1)
    run_button(page).click()
    html = page.locator("html")
    expect(html).to_have_attribute("data-held", "1")
    page.clock.fast_forward(16000)
    expect(html).to_have_attribute("data-held", "2")
    page.clock.fast_forward(16000)
    retry = page.get_by_role("button", name="重新核对建单回执")
    expect(retry).to_be_visible()
    expect(page.locator("main")).to_contain_text("超时")
    expect(run_button(page)).to_be_disabled()

    def wrong_actor(route):
        reply = route.fetch()
        route.fulfill(response=reply, json=dict(reply.json(), actor="other"))

    page.route(RECEIPT, wrong_actor, times=1)
    retry.click()
    expect(page.locator("main")).to_contain_text("回执不匹配")
    expect(run_button(page)).to_be_disabled()
    retry.click()
    page.wait_for_url(re.compile("#automation/opt_"))
    assert len(posts) == 1
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 1


def test_budget_exhaustion_and_tenant_routing(logged_page, fdg_url):
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    page.get_by_text("搜索预算与通过条件").click()
    page.get_by_label("回放额度", exact=True).fill("1")
    run_button(page).click()
    expect(page.get_by_role("status")).to_have_text("待复核")
    expect(page.locator("main")).to_contain_text("剩余回放额度不足")
    expect(page.get_by_text("0 / 1", exact=True).first).to_be_visible()
    page.get_by_label("切换租户").select_option("hl")
    expect(page.locator("#tenant")).to_have_value("hl")
    expect(page.locator('a[href="#automation"]')).to_have_count(0)
    page.goto(fdg_url + "/#automation")
    expect(page.get_by_role("heading", name="FDE 大盘")).to_be_visible()
    expect(page.locator(".wb-view")).not_to_contain_text("回放额度")
    expect(page.get_by_role("link", name="生成补证清单")).to_be_visible()


def test_static_export_and_cache_boundaries(browser, fdg_url):
    with browser.new_context() as context:
        page = context.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        response = page.goto(fdg_url)
        expect(page.get_by_role("heading", name="登录 FDG")).to_be_visible()
        csp = (
            response.headers["content-security-policy"]
            .split("script-src")[1]
            .split(";")[0]
        )
        assert "'sha256-" in csp and "'unsafe-inline'" not in csp
        assert response.headers["cache-control"] == "no-store"
        script = page.locator('script[src^="/_next/static/"]').first.get_attribute(
            "src"
        )
        asset = context.request.get(fdg_url + script)
        assert asset.ok and "immutable" in asset.headers["cache-control"]
        assert (
            context.request.get(fdg_url + "/api/health").headers["cache-control"]
            == "no-store"
        )
        assert context.request.get(fdg_url + "/frontend/package.json").status == 404
        assert not errors


def test_temporarily_unavailable_run_status_recovers_without_resubmission(
    logged_page, fdg_url
):
    page = logged_page()
    page.goto(fdg_url + "/#automation")
    detail = re.compile(r"/api/optimization/opt_[^/]+$")
    creations = []

    def track(request):
        if request.url.endswith("/automated-runs") and request.method == "POST":
            creations.append(request.url)

    page.on("request", track)
    page.route(detail, lambda route: route.fulfill(status=503, json={}), times=1)
    run_button(page).click()
    expect(page.locator("main").get_by_role("alert")).to_contain_text("正在自动重连")
    expect(page.get_by_role("status")).to_have_text("待审批", timeout=12000)
    expect(page.locator("main").get_by_role("alert")).to_have_count(0)
    assert len(creations) == 1
    assert len(request(page, fdg_url + "/api/optimization")["runs"]) == 1
