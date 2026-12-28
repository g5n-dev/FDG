"""Exercise actual files, snapshots, constrained data, tool dependencies and local accounting."""

import json
import re
import sqlite3
import time

import pytest
from playwright.sync_api import expect


def button(page, name):
    return page.get_by_role("button", name=name, exact=True)


def link(page, name):
    return page.get_by_role("link", name=name, exact=True)


def go(page, fdg_url, route, heading):
    page.goto(fdg_url + "/#" + route)
    # The heading must still appear; only the budget widens. On the 2-core
    # free runner under xdist with ~935 cases, Next hydration + the view's
    # data fetch can exceed the 5s default (run 50813849671). 15s was still
    # not enough for connections/tools in run 50820376235: in next mode the
    # heading is rendered by web/capabilities.js after a dynamic import and
    # an async targets fetch, so two concurrent admin contexts can push that
    # render chain past 15s. 30s passed main run 50829555668 but still failed
    # connections/tools[390] in PR run 50833849913: the extra assessments UI
    # cases raise parallel load enough to push the same render chain past 30s.
    # 60s keeps real headroom; the assert is unchanged and fast renders return
    # immediately.
    #
    # A missing heading is not always slowness, and the two failure states seen
    # so far need opposite recoveries.
    #
    # 1. The dynamic import behind connections/tools/ontology/models fails
    #    (frontend/components/ModulePage.tsx for next mode, web/app.js for
    #    native). Its catch branch replaces the view with the 「暂时无法打开此页」
    #    panel, so the heading never arrives no matter how long the budget is.
    #    Only page.reload() resets the module graph: an already-rejected
    #    import() promise stays rejected, so the app's own 「重试」 button never
    #    re-requests the chunk.
    #
    # 2. The app itself rewrote the URL. When a peer workspace change triggers
    #    recheck(), Workbench.tsx calls replaceHash('') -> location.replace('#'),
    #    and the store resolves the empty hash to the landing route. The page
    #    then sits on a real, fully rendered view that is simply not the one
    #    asked for. Run 50876716300 dumped exactly this: three identical bodies
    #    showing 租户与成员 / 成员与角色 while the test waited for 目标实例, with
    #    neither a heading nor the error panel.
    #
    # page.reload() cannot fix state 2 -- it reloads the URL the app already
    # rewrote, so every attempt lands on the same wrong view (measured: after
    # clearing the hash, reload leaves the page on #dashboard and the heading
    # never appears). Re-applying the hash through goto() does fix it, because
    # the changed fragment fires hashchange and route() renders the view again
    # (measured: the same cleared-hash page recovers on goto()).
    #
    # So each attempt reloads to reset the module graph and then re-applies the
    # route. Assertions and the expected heading are unchanged; only the
    # transient failures become recoverable.
    for _ in range(3):
        outcome = _heading_or_error(page, heading)
        if outcome == "ready":
            return
        page.reload()
        page.goto(fdg_url + "/#" + route)
    expect(page.get_by_role("heading", name=heading, exact=True)).to_be_visible(
        timeout=60000
    )


def _heading_or_error(page, heading):
    """Return "ready" once the heading shows, "error" on the app error panel."""
    deadline = time.monotonic() + 30
    heading_locator = page.get_by_role("heading", name=heading, exact=True)
    error_locator = page.get_by_text("暂时无法打开此页", exact=True)
    while time.monotonic() < deadline:
        if error_locator.count():
            return "error"
        if heading_locator.count():
            expect(heading_locator).to_be_visible(timeout=5000)
            return "ready"
        page.wait_for_timeout(100)
    # Report what the page actually holds, so a CI failure names its own cause
    # instead of a bare element(s) not found. The URL matters as much as the
    # body: a rewritten fragment (the app resolved an empty hash to its landing
    # route) and a view that never rendered look identical without it.
    try:
        body = page.locator("body").inner_text(timeout=2000)[:300]
    except Exception as exc:  # pragma: no cover - diagnostic only
        body = f"<unreadable: {exc}>"
    print(f"\n[go] no heading and no error panel for {heading!r}; url={page.url!r}; body={body!r}")
    return "timeout"


def fits(page):
    expect(page.get_by_text("暂时无法打开此页", exact=True)).to_have_count(0)
    assert page.evaluate(
        "document.documentElement.scrollWidth <= window.innerWidth + 1"
    )


def save(page):
    expect(button(page, "保存到样本库")).to_be_disabled()
    page.get_by_role("checkbox", name="我已核对关联键、状态含义与来源授权").check()
    button(page, "保存到样本库").click()
    expect(page.get_by_role("heading", name="证据关系")).to_be_visible()
    fits(page)


@pytest.mark.parametrize("width", [1440, 390])
def test_csv_mapping_asof_and_missing_receipts(logged_page, fdg_url, tmp_path, width):
    page = logged_page(width=width)
    go(page, fdg_url, "connections", "数据接入与工具")
    path = tmp_path / "时点校验.csv"
    path.write_text(
        "编号,用户输入,回复,回复时间,业务状态,发生时间,可见时间,规则版本\n"
        "CSV-01,帮我预约,预约成功,2026-12-19T10:00:00Z,待确认,2026-12-19T09:50:00Z,2026-12-19T09:59:00Z,R1\n"
        "CSV-01,帮我预约,预约成功,2026-12-19T10:00:00Z,已确认,2026-12-19T09:59:00Z,2026-12-19T10:01:00Z,R1\n"
        "CSV-02,还没好吗,正在处理中。,2026-12-19T10:01:00Z,,,,R1\n",
        encoding="utf-8-sig",
    )
    page.get_by_label("选择文件", exact=True).set_input_files(path)
    expect(page.get_by_label("批次名称")).to_have_value("时点校验")
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text(
        "请先指定请求标识与客服回复字段"
    )
    page.locator("select[name=request_id]").select_option("编号")
    button(page, "更新预览").click()
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    expect(page.locator("#cap-preview")).to_contain_text("50.0%")
    fits(page)
    rule_mapping = page.locator(".cap-mapping select[name=rule_id]")
    rule_mapping.select_option("")
    expect(button(page, "保存到样本库")).to_have_count(0)
    rule_mapping.select_option("规则版本")
    button(page, "更新预览").click()
    save(page)
    expect(page.locator("#cap-result")).to_contain_text("没有可展开的业务事件")
    page.locator("select[name=selected]").select_option(label="预约 · CSV-01")
    expect(page.locator("#cap-result")).to_contain_text("事后可见")
    expect(page.locator(".cap-node[data-node=receipt]")).to_contain_text("待确认")
    page.locator(".cap-node[data-node=rule]").click()
    expect(page.locator("#cap-selection")).to_contain_text("2 笔")
    page.locator("select[name=tool]").select_option("alignment")
    button(page, "读取证据").click()
    expect(page.locator("#cap-receipt")).to_contain_text('"status_at_reply": "PENDING"')
    fits(page)


@pytest.mark.parametrize("width", [1440, 390])
def test_multiturn_upload_and_tenant_switch(logged_page, fdg_url, tmp_path, width):
    page = logged_page(width=width)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "多轮示例").click()
    sample = json.loads(page.get_by_label("数据内容").input_value())
    sample[0]["trace"]["checkpoints"][0]["expected"] = "周日"
    path = tmp_path / "多轮记录.json"
    path.write_text(json.dumps(sample, ensure_ascii=False), encoding="utf-8")
    page.get_by_label("选择文件", exact=True).set_input_files(path)
    expect(page.get_by_label("批次名称")).to_have_value("多轮记录")
    button(page, "探测字段").click()
    expect(page.locator("#cap-preview")).to_contain_text("禁止导入 expected")
    button(page, "多轮示例").click()
    button(page, "探测字段").click()
    expect(page.locator("#cap-mapping")).to_contain_text("4 / 2")
    save(page)
    batch_url = page.url
    timeline = page.locator("section").filter(
        has=page.get_by_role("heading", name="逐轮观测")
    )
    expect(timeline.locator("tbody tr")).to_have_count(6)
    expect(timeline).to_contain_text("保存状态")
    expect(timeline).to_contain_text("目标回复 · 第 3 轮")
    expect(timeline.locator("tbody tr").nth(4)).to_contain_text("周日")
    button(page, "读取证据").click()
    expect(page.locator("#cap-receipt")).to_contain_text("周日上午九点，仍未提交。")
    page.get_by_label("切换租户").select_option("hl")
    page.wait_for_url(re.compile("#dashboard$"))
    # The route changes before the destination workspace finishes mounting.
    expect(page.get_by_label("切换租户")).to_have_value("hl")
    expect(page.get_by_role("heading", name="FDE 大盘", exact=True)).to_be_visible()
    page.goto(batch_url)
    expect(page.locator("#cap-result")).to_contain_text("没有匹配的可见请求")
    expect(page.locator("#cap-result")).not_to_contain_text("D-106")
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "多轮示例").click()
    assert json.loads(page.get_by_label("数据内容").input_value())[0]["trace"] == {}
    button(page, "探测字段").click()
    expect(page.locator("#cap-mapping")).to_contain_text("4 / 0")
    save(page)
    expect(page.locator("#cap-result")).not_to_contain_text("保存状态")
    expect(page.locator(".cap-node[data-node=receipt]")).to_have_count(0)
    expect(page.locator("select[name=tool] option")).to_have_count(1)
    fits(page)


def test_import_panels_stay_aligned_while_editing_mapping(logged_page, fdg_url):
    page = logged_page(width=1440)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    expect(button(page, "更新预览")).to_be_visible()

    def aligned():
        for selector in (
            "#cap-source h2, #cap-mapping h2",
            "#cap-source [name=target], #cap-mapping .field:first-child select",
            "[data-cap=scan], [data-cap=rescan]",
        ):
            edges = page.locator(selector).evaluate_all(
                """nodes => nodes.map(node => {
                    const {top, bottom} = node.getBoundingClientRect();
                    return [top, bottom];
                })"""
            )
            assert edges[0] == pytest.approx(edges[1], abs=1), selector
        fits(page)

    aligned()
    page.locator("#cap-mapping summary").click()
    for width in (1081, 1440, 1920):
        page.set_viewport_size({"width": width, "height": 960})
        aligned()
    page.set_viewport_size({"width": 390, "height": 844})
    fits(page)
    assert (
        page.locator("#cap-source").bounding_box()["y"]
        < page.locator("#cap-mapping").bounding_box()["y"]
    )


@pytest.mark.parametrize(
    "account,width", [("admin", 1440), ("fde", 1440), ("admin", 390)]
)
def test_tool_panels_align_before_and_after_discovery(
    logged_page, fdg_url, account, width
):
    page = logged_page(account, width=width)
    go(page, fdg_url, "connections/tools", "发现工具")

    def panel(title):
        return page.get_by_role("heading", level=2, name=title, exact=True).evaluate(
            """h => {
                const card = h.closest('section, form, article');
                const {top, bottom, left, right} = card.getBoundingClientRect();
                return {top, bottom, left, right, title: h.getBoundingClientRect().top};
            }"""
        )

    def button_edges(name):
        return button(page, name).evaluate(
            "b => { const {top, bottom} = b.getBoundingClientRect(); return [top, bottom] }"
        )

    def check_layout():
        fits(page)
        left, right = panel("目标实例"), panel("发现工具")
        if width == 390:
            assert left["bottom"] <= right["top"]
            return
        assert left["right"] <= right["left"]
        for edge in ("top", "title", "bottom"):
            assert left[edge] == pytest.approx(right[edge], abs=1), edge
        if account == "admin":
            assert button_edges("绑定本地文件来源") == pytest.approx(
                button_edges("解析目录"), abs=1
            )

    check_layout()
    button(page, "填入示例").click()
    button(page, "解析目录").click()
    results = page.get_by_role("region", name="发现的操作列表")
    expect(results).to_be_visible()
    check_layout()
    assert results.bounding_box()["y"] >= panel("发现工具")["bottom"]
    page.get_by_placeholder("粘贴接口或工具描述").fill("")
    expect(results).to_have_count(0)
    check_layout()


def test_plugin_discovery_activation_composition_and_invalidation(logged_page, fdg_url):
    page = logged_page()
    go(page, fdg_url, "connections/tools", "发现工具")
    button(page, "填入示例").click()
    button(page, "解析目录").click()
    expect(page.get_by_role("row").filter(has_text="submitOrder")).to_contain_text(
        "未开放"
    )
    button(page, "登记插件").click()
    row = page.get_by_role("row").filter(has_text="getOrderEvents")
    expect(row).to_contain_text("未启用")
    row.get_by_role("button", name="启用", exact=True).click()
    expect(row).to_contain_text("可用")
    page.get_by_text("提取为组合工具", exact=True).click()
    page.locator("select[name=step1]").select_option(label="getOrderEvents · 1.0.0")
    button(page, "保存组合工具").click()
    group = page.get_by_role("row").filter(has_text="答复时点核验")
    expect(group).to_contain_text("可用")
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    save(page)
    page.get_by_label("查询样本").fill("A-1001")
    button(page, "查找").click()
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    button(page, "读取证据").click()
    expect(page.locator("#cap-receipt")).to_contain_text('"steps"')
    expect(page.locator("#cap-receipt")).to_contain_text('"status_at_reply": "PENDING"')
    go(page, fdg_url, "connections/tools", "发现工具")
    row.get_by_role("button", name="停用", exact=True).click()
    expect(group).to_contain_text("依赖停用")


@pytest.mark.parametrize("width", [1440, 390])
def test_plan_preflight_reserve_settle_and_infer(logged_page, fdg_url, width):
    page = logged_page(width=width)
    go(page, fdg_url, "models/new", "登记模型与额度方案")
    page.get_by_label("资源名称").fill("五次请求")
    page.get_by_label("本期总额").fill("5")
    page.get_by_role("checkbox", name="已核对用途、授权、数据范围与有效期").check()
    button(page, "保存资源").click()
    expect(page.locator(".cap-plan").filter(has_text="五次请求")).to_be_visible()
    button(page, "预检依赖与额度").click()
    box = page.locator("#cap-verdict .cap-inset").filter(has_text="五次请求")
    expect(box).to_contain_text("可用额度不足")
    page.get_by_label("样本数", exact=True).fill("4")
    expect(page.locator("#cap-verdict")).to_contain_text("请重新预检")
    button(page, "预检依赖与额度").click()
    box.get_by_role("button", name="预留额度").click()
    expect(page.locator("tbody")).to_contain_text("待结算")
    fits(page)
    page.get_by_label("实际用量").fill("2")
    button(page, "结算").click()
    expect(page.locator("tbody")).to_contain_text("已结算")
    link(page, "单次试判").click()
    page.locator("select[name=model_id]").select_option(label="五次请求 · claim-rules")
    button(page, "执行并计量").click()
    expect(page.locator("#cap-answer")).to_contain_text("未宣称成功")
    expect(page.locator("#cap-answer")).to_contain_text("已结算")
    link(page, "资源与预检").click()
    result = page.locator(".cap-plan").filter(has_text="五次请求")
    expect(result).to_contain_text("已使用 3 / 总额 5")
    fits(page)


def test_holdout_sibling_hidden_after_import(logged_page, fdg_url, tmp_path):
    page = logged_page()
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "多轮示例").click()
    button(page, "探测字段").click()
    save(page)
    batch_url = page.url
    # Simulate the independent QA owner sealing a sibling in this test's own database.
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        db.execute("""UPDATE samples SET meta=json_set(meta,'$.family','change-date-106','$.holdout',1)
                  WHERE id='MC-02' and tenant='jc'""")
    page.reload()
    expect(page.locator("#cap-result")).to_contain_text("没有匹配的可见请求")
    expect(page.get_by_text("D-106", exact=True)).to_have_count(0)
    go(page, fdg_url, "connections/history", "导入历史")
    expect(page.get_by_text("多轮改期示例", exact=True)).to_have_count(0)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "多轮示例").click()
    button(page, "探测字段").click()
    expect(page.locator("main").first.get_by_role("alert")).to_contain_text(
        "此来源家族不可用于当前批次"
    )
    assert batch_url != page.url


def test_admin_target_registration_and_restricted_model(logged_page, fdg_url):
    page = logged_page("admin", width=390, height=844)
    go(page, fdg_url, "connections", "目标实例")
    expect(link(page, "本地导入")).to_have_count(0)
    page.get_by_label("新实例名称").fill("测试工单")
    page.get_by_label("接入类型").select_option("business")
    button(page, "绑定本地文件来源").click()
    expect(page.get_by_text("测试工单", exact=True)).to_be_visible()
    fits(page)
    go(page, fdg_url, "models/new", "登记模型与额度方案")
    page.get_by_label("资源名称").fill("无授权模型")
    page.get_by_label("适配器").select_option("openai_local")
    page.get_by_label("模型标识").fill("local-test")
    page.get_by_label("白名单地址").fill("http://example.invalid/v1/chat/completions")
    button(page, "保存资源").click()
    expect(page.locator("main").first.get_by_role("alert")).to_contain_text(
        "未获本机端点白名单授权"
    )
    fits(page)


@pytest.mark.parametrize("width", [390, 1440])
def test_stalled_import_recovers_original_batch_without_reposting(
    logged_page, fdg_url, tmp_path, width
):
    import os
    from pathlib import Path

    from tests.test_capabilities import sample

    page = logged_page(width=width)
    go(page, fdg_url, "connections", "数据接入与工具")
    page.get_by_label("批次名称").fill("跨模块回执核对")
    page.get_by_label("数据内容").fill(
        json.dumps([sample("RCPT-42", user="帮我预约")], ensure_ascii=False)
    )
    with page.expect_response("**/imports/preview") as check:
        button(page, "探测字段").click()
    digest = check.value.json()["preview_digest"]
    expect(page.locator("#cap-preview")).to_contain_text("1 条误报")
    page.locator("#cap-confirm").check()
    page.clock.install()
    base = fdg_url + "/api/capabilities/imports/"
    commits, reads, held, saved = [], [], [], []
    folder = os.environ.get("FDG_IMPORT_SHOTS")
    mode = os.environ.get("FDG_TEST_FRONTEND", "native")

    def capture(name):
        fits(page)
        if folder:
            page.screenshot(
                path=Path(folder) / f"{mode}-{width}-{name}.png",
                animations="disabled",
            )

    def stall(route):
        assert route.request.post_data_json["preview_digest"] == digest
        if route.request.url == base + "commit":
            response = route.fetch()
            assert response.ok
            saved.append(response.json())
        held.append(route)
        page.evaluate("console.debug('import-held')")

    def observe(req):
        if req.url == base + "commit":
            commits.append(req.method)
        if req.url == base + "receipt":
            reads.append(req.method)

    page.on("request", observe)
    page.route(base + "commit", stall)
    page.route(base + "receipt", stall, times=1)
    with page.expect_console_message(lambda msg: msg.text == "import-held"):
        button(page, "保存到样本库").click()
    assert len(saved) == 1 and saved[0]["duplicate"] is False
    bid, sid = saved[0]["id"], saved[0]["first_sample"]

    def verify_database():
        with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
            assert db.execute(
                "SELECT tenant,id,fingerprint FROM cap_imports"
            ).fetchall() == [("jc", bid, digest)]
            assert db.execute(
                "SELECT tenant,batch,sample,request_id FROM cap_links"
            ).fetchall() == [("jc", bid, sid, "RCPT-42")]
            assert db.execute(
                "SELECT resource FROM events WHERE action='snapshot.import'"
            ).fetchall() == [(bid,)]

    verify_database()
    capture("saved")
    with (
        page.expect_event(
            "requestfailed", predicate=lambda r: r.url == base + "commit"
        ),
        page.expect_console_message(lambda msg: msg.text == "import-held"),
    ):
        page.clock.fast_forward(20000)
    assert len(held) == 2
    with page.expect_event(
        "requestfailed", predicate=lambda r: r.url == base + "receipt"
    ):
        page.clock.fast_forward(20000)
    retry = button(page, "重新核对导入回执")
    expect(retry).to_be_visible()
    expect(button(page, "保存到样本库")).to_have_count(0)
    expect(page.locator("#cap-preview")).to_contain_text("尚未确认")
    capture("uncertain")
    with page.expect_response(base + "receipt") as checked:
        retry.focus()
        page.keyboard.press("Enter")
    receipt = checked.value.json()
    assert receipt["status"] == "recorded" and receipt["id"] == bid
    page.wait_for_url("**/#ontology/batch/" + bid)
    for _ in range(2):
        expect(page.locator("[data-node=request]")).to_contain_text("RCPT-42")
        expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
        fits(page)
        page.reload()
    expect(page.locator("[data-node=request]")).to_contain_text("RCPT-42")
    assert commits == ["POST"] and reads == ["POST", "POST"]
    verify_database()
    capture("recovered")
    if folder:
        (Path(folder) / f"{mode}-{width}.json").write_text(
            json.dumps(
                {
                    "batch": bid,
                    "sample": sid,
                    "digest": digest,
                    "request": "RCPT-42",
                    "tenant": "jc",
                    "writes": commits,
                    "checks": reads,
                    "receipt": receipt,
                }
            ),
            encoding="utf-8",
        )


def test_import_without_a_write_requires_a_new_confirmation(
    logged_page, fdg_url, tmp_path
):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    page.locator("#cap-confirm").check()
    base = fdg_url + "/api/capabilities/imports/"
    # Keep Chromium interception active across the immediate read-back.
    # Both receipt requests must reach the real server.
    page.route(base + "receipt", lambda route: route.fallback())
    page.route(
        base + "commit",
        lambda route: route.fulfill(
            status=200, json={"id": "wrong-batch", "preview_digest": "wrong-preview"}
        ),
        times=1,
    )
    with page.expect_response(base + "receipt") as result:
        button(page, "保存到样本库").click()
    assert result.value.json() == {"status": "unconfirmed"}
    expect(button(page, "重新核对导入回执")).to_be_visible()
    expect(button(page, "保存到样本库")).to_have_count(0)
    with page.expect_response(base + "receipt") as retry:
        button(page, "重新核对导入回执").click()
    assert retry.value.json() == {"status": "unconfirmed"}
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        assert not db.execute("SELECT 1 FROM cap_imports").fetchone()
    button(page, "更新预览").click()
    save(page)
    expect(page.locator("[data-node=request]")).to_be_visible()
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM cap_imports").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM cap_links").fetchone()[0] == 3


def _history_import(page, url, target, title):
    go(page, url, "connections", "数据接入与工具")
    page.locator("#cap-source select[name=target]").select_option(target)
    button(page, "填入示例").click()
    page.get_by_label("批次名称").fill(title)
    button(page, "探测字段").click()
    with page.expect_response("**/imports/commit") as saved:
        save(page)
    assert saved.value.ok
    return saved.value.json()["id"]


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_history_separates_sources_denominators_and_graph_return(
    logged_page, fdg_url, tmp_path, width
):
    from fdg.core import connect
    from fdg.result_access import set_access
    from tests.browser.test_result_access import setup

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        set_access(db, "jc", True)
    admin = logged_page("admin", width=width)
    target = setup(admin, fdg_url)
    page = logged_page(width=width)
    regular = _history_import(page, fdg_url, "booking", "同名演练")
    live = _history_import(page, fdg_url, target, "同名演练")
    go(page, fdg_url, "connections/history", "导入历史")
    frozen = page.locator(f'article[data-import-batch="{regular}"]')
    current = page.locator(f'article[data-import-batch="{live}"]')
    expect(frozen).to_contain_text("导入时快照", timeout=1500)
    expect(current).to_contain_text("独立结果 · 当前复核")
    expect(frozen).to_contain_text("导入时间")
    expect(current).to_contain_text("合成结果来源")
    for row in [current, frozen]:
        expect(row.locator("[data-metric=coverage]")).to_contain_text("2 / 3")
        expect(row.locator("[data-metric=coverage]")).to_contain_text("66.7%")
        expect(row.locator("[data-metric=false_claims]")).to_contain_text("1 / 2")
        expect(row.locator("[data-metric=false_claims]")).to_contain_text("50.0%")
        expect(row.locator("[data-metric=unknown]")).to_contain_text("1")
        assert row.evaluate("el=>el.scrollWidth<=el.clientWidth+1")
    select = page.get_by_label("按目标筛选")
    assert select.bounding_box()["height"] >= 44
    select.select_option(target)
    expect(frozen).to_have_count(0)
    expect(current).to_be_visible()
    open_graph = link(current, "查看图谱")
    assert open_graph.bounding_box()["height"] >= 44
    open_graph.press("Enter")
    expect(page.locator("select[name=batch]")).to_have_value(live)
    expect(page.locator("#cap-result")).to_contain_text("证据关系")
    link(page, "返回导入历史").click()
    expect(select).to_have_value(target)
    expect(frozen).to_have_count(0)
    page.reload()
    expect(select).to_have_value(target)
    expect(current).to_be_visible()
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        set_access(db, "jc", False)
    page.reload()
    expect(page.get_by_role("heading", name="导入历史", exact=True)).to_be_visible()
    expect(page.locator("[data-import-batch]")).to_have_count(0)
    expect(page.locator("#cap-main")).not_to_contain_text("合成结果来源")
    link(page, "查看全部目标").click()
    expect(frozen).to_be_visible()
    expect(current).to_have_count(0)
    fits(page)


@pytest.mark.parametrize("failure", ["missing", "invalid", "zero", "unknown_basis"])
def test_history_excludes_invalid_and_undefined_ratios(logged_page, fdg_url, failure):
    page = logged_page(width=320)
    bid = _history_import(page, fdg_url, "booking", "复核统计")
    go(page, fdg_url, "connections", "数据接入与工具")
    expect(page.locator("#cap-source")).to_be_visible()
    requests = []

    def altered(route):
        response = route.fetch()
        assert response.ok and response.headers.get("x-fdg-view")
        reply = response.json()
        row = next(x for x in reply["imports"] if x["id"] == bid)
        if failure == "missing":
            row["stats"] = None
        elif failure == "invalid":
            row["stats"]["false_claims"] = 3
        elif failure == "unknown_basis":
            row["stats_basis"] = "newer_version"
        else:
            row["stats"].update(eligible=0, unknown=3, false_claims=0)
        requests.append((row["id"], row))
        # Keep the view header so the workspace consumes this exact response.
        route.fulfill(response=response, json=reply)

    page.route("**/api/capabilities/catalog", altered, times=1)
    with page.expect_response("**/api/capabilities/catalog") as catalog:
        link(page, "导入历史").click()
    delivered = next(x for x in catalog.value.json()["imports"] if x["id"] == bid)
    assert delivered == requests[0][1]
    row = page.locator(f'article[data-import-batch="{bid}"]')
    assert [i for i, _ in requests] == [bid]
    expect(row).to_be_visible(timeout=1800)
    if failure == "zero":
        expect(row.locator("[data-metric=coverage]")).to_contain_text("0.0%")
        expect(row.locator("[data-metric=false_claims]")).to_contain_text("不可计算")
        expect(row.locator("[data-metric=false_claims]")).not_to_contain_text("0.0%")
    else:
        expect(row).to_contain_text("统计待核对")
        expect(row).not_to_contain_text("%")
    expect(link(row, "查看图谱")).to_be_visible()
    fits(page)


def test_history_retains_older_target_after_tool_switch_and_graph_reload(
    logged_page, fdg_url
):
    page = logged_page(width=390)
    bid = _history_import(page, fdg_url, "booking", "较早批次")
    # One newer batch supplies a real, visible cursor even on a short page.
    go(page, fdg_url, "connections", "数据接入与工具")
    page.locator("#cap-source select[name=target]").select_option("booking")
    button(page, "多轮示例").click()
    button(page, "探测字段").click()
    with page.expect_response("**/imports/commit") as saved:
        save(page)
    cursor = saved.value.json()["id"]
    assert cursor != bid
    go(page, fdg_url, f"connections/history?target=booking&before={cursor}", "导入历史")
    older = page.locator(f'article[data-import-batch="{bid}"]')
    link(older, "查看图谱").click()
    tool = page.locator("select[name=tool]")
    tool.select_option("alignment")
    expect(page).to_have_url(re.compile(r"[?&]tool=alignment(?:&|$)"))
    page.reload()
    expect(tool).to_have_value("alignment")
    expect(page.locator("select[name=batch]")).to_have_value(bid)
    link(page, "返回导入历史").click()
    expect(page.get_by_label("按目标筛选")).to_have_value("booking")
    expect(page.locator("article[data-import-batch]")).to_have_count(1)
    expect(older).to_be_visible()
    link(page, "回到最新").click()
    expect(page.locator("article[data-import-batch]")).to_have_count(2)
    fits(page)


@pytest.mark.parametrize("width", [1440, 390, 320])
def test_import_effective_scope_follows_sample_and_history(
    logged_page, fdg_url, tmp_path, width
):
    from fdg.core import connect

    page = logged_page(width=width)
    go(page, fdg_url, "connections", "数据接入与工具")
    picker = page.locator("#cap-source [name=target]")
    content = page.get_by_label("数据内容")
    scope = page.locator("[data-import-scope]")
    picker.select_option("booking")
    button(page, "填入示例").click()
    assert "events" in json.loads(content.input_value())[0]
    picker.select_option("service")
    restricted = json.loads(content.input_value())
    assert len(restricted) == 3 and all(
        set(row) == {"request_id", "user", "reply"} for row in restricted
    )
    expect(scope).to_have_attribute("data-mode", "io")
    expect(scope).to_contain_text("仅对话")
    with page.expect_response("**/imports/preview") as scan:
        button(page, "探测字段").click()
    reply = scan.value.json()
    assert json.loads(scan.value.request.post_data_json["content"]) == restricted
    assert reply["mode"] == "io" and reply["stats"]["eligible"] == 0
    expect(page.locator("#cap-preview")).to_contain_text("未读取回执")
    expect(page.locator("#cap-preview")).not_to_contain_text("缺回执")
    expect(page.locator("#cap-preview")).to_contain_text("不可计算")
    fits(page)
    picker.select_option("booking")
    expect(button(page, "保存到样本库")).to_have_count(0)
    assert "events" in json.loads(content.input_value())[0]
    button(page, "多轮示例").click()
    assert json.loads(content.input_value())[0]["trace"]["checkpoints"]
    picker.select_option("service")
    assert json.loads(content.input_value())[0]["trace"] == {}
    with page.expect_response("**/imports/preview") as multi:
        button(page, "探测字段").click()
    assert multi.value.json()["mode"] == "io" and not multi.value.json().get("blocked")
    expect(page.locator("#cap-mapping")).to_contain_text("4 / 0")
    custom = content.input_value().replace("D-106", "JUST-MINE")
    content.fill(custom)
    picker.select_option("booking")
    assert content.input_value() == custom
    expect(scope).to_contain_text("已保留")
    expect(scope).to_have_attribute("data-mode", "full")
    fits(page)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    page.reload()
    picker.select_option("booking")
    expect(picker.locator("option:checked")).to_contain_text("仅对话")
    expect(scope).to_contain_text("租户")
    button(page, "填入示例").click()
    assert json.loads(content.input_value()) == restricted
    button(page, "探测字段").click()
    save(page)
    go(page, fdg_url, "connections/history", "导入历史")
    expect(page.locator("[name=historyTarget] option[value=booking]")).to_contain_text(
        "仅对话"
    )
    expect(page.locator("[data-import-batch] [data-metric=coverage]")).to_contain_text(
        "0 / 3"
    )
    fits(page)


@pytest.mark.parametrize("target,wrong", [("booking", "io"), ("service", "full")])
@pytest.mark.parametrize("rescan", [False, True])
def test_import_preview_rejects_scope_change(
    logged_page, fdg_url, target, wrong, rescan
):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    page.locator("#cap-source [name=target]").select_option(target)
    button(page, "填入示例").click()
    if rescan:
        button(page, "探测字段").click()
        page.locator("#cap-confirm").check()
    sent = []

    def changed(route):
        response = route.fetch()
        data = response.json()
        assert response.ok and data["mode"] != wrong and data["preview_digest"]
        sent.append(data["mode"])
        route.fulfill(response=response, json={**data, "mode": wrong})

    page.route("**/imports/preview", changed, times=1)
    with page.expect_response("**/imports/preview") as scan:
        button(page, "更新预览" if rescan else "探测字段").click()
    assert len(sent) == 1 and scan.value.json()["mode"] == wrong
    expect(page.locator("[data-cap-errors]")).to_contain_text("读取范围已变化")
    expect(page.locator("[data-import-scope]")).to_contain_text("读取范围待刷新")
    expect(page.locator("[data-import-scope]")).to_have_attribute("data-mode", "stale")
    expect(page.locator("#cap-source [data-cap=scan]")).to_be_hidden()
    expect(page.locator("#cap-source [data-cap=scan]")).to_be_disabled()
    expect(button(page, "保存到样本库")).to_have_count(0)
    page.reload()
    page.locator("#cap-source [name=target]").select_option(target)
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    expect(button(page, "保存到样本库")).to_be_disabled()


@pytest.mark.parametrize("edit", ["target", "content", "upload"])
def test_import_late_file_cannot_replace_next_input(logged_page, fdg_url, edit):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    picker = page.locator("#cap-source [name=target]")
    picker.select_option("booking")
    content = page.get_by_label("数据内容")
    original = '[{"request_id":"LOCAL","reply":"已记录"}]'
    content.fill(original)
    page.evaluate("""() => {
      const read = File.prototype.arrayBuffer;
      File.prototype.arrayBuffer = function() {
        if (this.name !== "slow.json") return read.call(this);
        return new Promise(resolve => {window.releaseRead = () => resolve(read.call(this))});
      }
    }""")
    upload = page.get_by_label("选择文件", exact=True)
    upload.set_input_files(
        {
            "name": "slow.json",
            "mimeType": "application/json",
            "buffer": b'[{"request_id":"OLD","reply":"late"}]',
        }
    )
    page.wait_for_function("typeof window.releaseRead === 'function'")
    if edit == "target":
        picker.select_option("service")
    elif edit == "content":
        original = original.replace("LOCAL", "EDITED")
        content.fill(original)
    else:
        original = original.replace("LOCAL", "NEXT")
        upload.set_input_files(
            {
                "name": "next.json",
                "mimeType": "application/json",
                "buffer": original.encode(),
            }
        )
        expect(page.get_by_label("批次名称")).to_have_value("next")
    page.evaluate("""async () => {
      await window.releaseRead();
      await new Promise(requestAnimationFrame);
    }""")
    assert content.input_value() == original
    assert upload.evaluate("e=>e.files[0]?.name || ''") == (
        "next.json" if edit == "upload" else ""
    )
    with page.expect_response("**/imports/preview") as scan:
        button(page, "探测字段").click()
    assert scan.value.request.post_data_json["content"] == original
    assert scan.value.json()["mode"] == ("io" if edit == "target" else "full")
    fits(page)


def test_import_tools_show_effective_mode_for_existing_target(
    logged_page, fdg_url, tmp_path
):
    from fdg.core import connect

    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    page = logged_page(width=320)
    go(page, fdg_url, "connections/tools", "目标实例")
    target = page.locator(".cap-item").filter(
        has=page.get_by_text("booking", exact=True)
    )
    expect(target).to_have_count(1)
    expect(target).to_contain_text("仅对话")
    expect(target).not_to_contain_text("业务回执")
    fits(page)
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    page.reload()
    expect(target).to_contain_text("业务回执")


def test_import_failed_read_requires_explicit_recovery(logged_page, fdg_url):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    content = page.get_by_label("数据内容")
    original = content.input_value()
    button(page, "探测字段").click()
    page.locator("#cap-confirm").check()
    upload = page.get_by_label("选择文件", exact=True)
    upload.set_input_files(
        {"name": "broken.json", "mimeType": "application/json", "buffer": b"\xff\xff"}
    )
    expect(page.locator("[data-import-scope]")).to_contain_text("文件读取失败")
    assert content.input_value() == original
    expect(button(page, "保存到样本库")).to_have_count(0)
    expect(button(page, "探测字段")).to_be_disabled()
    page.get_by_label("批次名称").fill("不能用旧内容入库")
    page.locator("#cap-source [name=target]").select_option("service")
    expect(button(page, "探测字段")).to_be_disabled()
    expect(page.locator("[data-import-scope]")).to_contain_text("文件读取失败")
    upload.set_input_files(
        {
            "name": "new.json",
            "mimeType": "application/json",
            "buffer": b'[{"request_id":"NEW","reply":"ok"}]',
        }
    )
    expect(page.get_by_label("批次名称")).to_have_value("new")
    with page.expect_response("**/imports/preview") as res:
        button(page, "探测字段").click()
    assert res.value.json()["cases"][0]["request_id"] == "NEW"
    expect(button(page, "保存到样本库")).to_be_disabled()
    fits(page)


@pytest.mark.parametrize("fault", ["target", "mixed"])
def test_import_scope_block_visible_and_recoverable(logged_page, fdg_url, fault):
    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    page.locator("#cap-source [name=target]").select_option("service")
    source = page.get_by_label("数据内容")
    row = dict(
        request_id="R54-M",
        reply="正在核对",
        environment="test",
        target_instance_id="service",
    )
    data = (
        [dict(row, target_instance_id="booking")]
        if fault == "target"
        else [row, dict(row, environment="stage")]
    )
    raw = json.dumps(data, ensure_ascii=False)
    source.fill(raw)
    with page.expect_response("**/imports/preview") as response:
        button(page, "探测字段").click()
    msg = response.value.json()["blocked"]
    assert ("实例" if fault == "target" else "环境") in msg
    prompt = page.locator("#cap-preview")
    expect(prompt).to_contain_text(msg)
    expect(prompt).to_be_in_viewport(ratio=0.98)
    expect(prompt).to_be_focused()
    expect(button(page, "保存到样本库")).to_have_count(0)
    assert source.input_value() == raw
    button(page, "返回修改数据").click()
    expect(source).to_be_focused()
    source.fill(json.dumps([row], ensure_ascii=False))
    button(page, "探测字段").click()
    expect(button(page, "保存到样本库")).to_be_disabled()
    fits(page)


def test_import_manual_history_read_is_not_current_evidence(
    logged_page, fdg_url, tmp_path
):
    from fdg.core import connect

    page = logged_page(width=390)
    go(page, fdg_url, "connections", "数据接入与工具")
    button(page, "填入示例").click()
    button(page, "探测字段").click()
    save(page)
    # The most recently inserted request (A-1003) has no recorded events.
    requests = page.locator("[name=selected]")
    requests.select_option(label="预约 · A-1001")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1001")
    expect(page.locator("[data-node=receipt]")).to_contain_text("待确认")
    tool = page.locator("[name=tool]")
    tool.select_option("receipts")
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        db.execute(
            "UPDATE targets SET config=json_set(config,'$.source','updated') WHERE id='booking' AND tenant='jc'"
        )
    with page.expect_response("**/tools/receipts/invoke") as stale:
        button(page, "读取证据").click()
    assert stale.value.status == 409
    expect(tool).to_have_value("")
    expect(page.locator(".graph-read")).to_contain_text("历史快照")
    expect(page.locator("[data-node=receipt]")).to_have_count(0)
    expect(page.locator(".graph-verdict")).to_contain_text("未知")
    expect(page.locator(".graph-verdict")).not_to_contain_text("待确认")
    tool.select_option("receipts")
    endpoint = "**/tools/receipts/invoke"
    with page.expect_response(endpoint) as read:
        button(page, "读取证据").click()
    assert read.value.request.post_data_json["historical_receipts"] is True
    assert read.value.json()["historical_receipts"] is True
    receipt = page.locator("#cap-receipt")
    expect(receipt).to_contain_text("仅供回看")
    expect(receipt).to_contain_text("PENDING")
    expect(page.locator("[data-node=receipt]")).to_have_count(0)
    expect(page.locator(".graph-verdict")).to_contain_text("未知")
    expect(page.locator(".graph-verdict")).not_to_contain_text("待确认")

    def mislabeled(route):
        original = route.fetch()
        data = original.json()
        assert data.pop("historical_receipts") is True
        route.fulfill(response=original, json=data)

    page.route(endpoint, mislabeled, times=1)
    with page.expect_response(endpoint) as changed:
        button(page, "读取证据").click()
    assert "historical_receipts" not in changed.value.json()
    expect(receipt).to_contain_text("读取范围")
    expect(receipt).not_to_contain_text("PENDING")
    fits(page)

    requests.select_option(label="预约 · A-1003")
    expect(page.locator("[data-node=request]")).to_contain_text("A-1003")
    expect(page.locator(".graph-read")).not_to_contain_text("历史快照")
    expect(tool.locator("option[value=receipts]")).to_have_count(0)
    expect(receipt).to_be_empty()


@pytest.mark.parametrize("width", [1280, 390])
def test_long_catalog_lists_scroll_independently(logged_page, fdg_url, width):
    page = logged_page(width=width, height=800)
    bid = _history_import(page, fdg_url, "booking", "仓储样本")
    go(page, fdg_url, "connections", "数据接入与工具")
    expect(page.locator("#cap-source")).to_be_visible()
    served = []

    def long_catalog(route):
        response = route.fetch()
        assert response.ok and response.headers.get("x-fdg-view")
        catalog = response.json()
        template = next(row for row in catalog["imports"] if row["id"] == bid)
        target = next(row for row in catalog["targets"] if row["id"] == "booking")
        tool = catalog["plugins"][0]
        for i in range(30):
            catalog["imports"].append(dict(template, id=f"batch-{i}", name=f"批次-{i}"))
            catalog["targets"].append(dict(target, id=f"site-{i}", name=f"仓库-{i}"))
            catalog["plugins"].append(dict(tool, id=f"tool-{i}", name=f"工具-{i}"))
        served.append(catalog)
        route.fulfill(response=response, json=catalog)

    def check_list(label, final_text):
        area = page.get_by_role("region", name=label, exact=True)
        expect(area).to_have_attribute("tabindex", "0")
        assert area.evaluate(
            "el => el.clientHeight <= innerHeight * .65 && el.scrollHeight > el.clientHeight"
        )
        area.evaluate("el => el.scrollIntoView({block: 'center'})")
        last = area.get_by_text(final_text, exact=True)
        expect(last).not_to_be_in_viewport()
        area.focus()
        expect(area).to_be_focused()
        area.press("End")
        # The last item can enter the viewport before the End animation
        # finishes. Chromium may ignore Home while that scroll is in flight.
        page.wait_for_function(
            "el => el.scrollTop + el.clientHeight >= el.scrollHeight - 1",
            arg=area.element_handle(),
        )
        expect(last).to_be_in_viewport()
        assert area.evaluate("el => el.scrollTop > 0")
        area.press("Home")
        page.wait_for_function("el => el.scrollTop === 0", arg=area.element_handle())
        expect(last).not_to_be_in_viewport()
        fits(page)

    url = "**/api/capabilities/catalog"
    page.route(url, long_catalog, times=2)
    with page.expect_response(url) as history:
        link(page, "导入历史").click()
    assert history.value.json() == served[0]
    expect(page.locator("article[data-import-batch]")).to_have_count(31)
    check_list("导入批次列表", "批次-29")
    link(page, "继续导入").focus()
    expect(link(page, "继续导入")).to_be_in_viewport()
    with page.expect_response(url) as tools:
        link(page, "插件与工具库").click()
    assert len(served) == 2 and tools.value.json() == served[1]
    check_list("目标实例列表", "仓库-29")
    check_list("租户工具列表", "工具-29")
    button(page, "填入示例").focus()
    expect(button(page, "填入示例")).to_be_in_viewport()
