"""Record governance actions in a disposable, industry-neutral workspace."""

from playwright.sync_api import expect


def _workspace(logged_page, fdg_url, width, height):
    """Use normal admin actions to create a blank tenant before recording."""
    admin = logged_page("admin")
    api = admin.context.request

    def post(path, **body):
        session = api.get(fdg_url + "/api/session").json()
        response = api.post(
            fdg_url + "/api/" + path,
            headers={
                "X-Tenant": session["user"]["tenant"],
                "X-CSRF-Token": session["csrf"],
            },
            data=body,
        )
        assert response.ok, (path, response.status)
        return response.json()

    tenant = post("tenants", name="企业交付中心", industry="通用", mode="full")["id"]
    post("switch", tenant=tenant)
    post("members", username="fde", role="fde", existing=True)
    admin.close()

    page = logged_page(width=width, height=height)
    page.get_by_label("切换租户").select_option(tenant)
    expect(page.locator("#tenant")).to_have_value(tenant)
    expect(page.get_by_role("heading", name="FDE 大盘", exact=True)).to_be_visible()
    return page


def test_budget(browser, logged_page, fdg_url):
    from scripts.demos.record import Film, WIDTH, LEFT, HEIGHT, button, scroll

    page = _workspace(logged_page, fdg_url, WIDTH + LEFT, HEIGHT)
    film = Film(browser, "budget", "额度治理", 6)
    name = "交付评测专用额度"
    page.goto(fdg_url + "/#models/new")
    page.get_by_label("资源名称").fill(name)
    page.get_by_label("本期总额").fill("5")
    page.get_by_role("checkbox", name="已核对用途、授权、数据范围与有效期").check()
    button(page, "保存资源").click()
    plan = page.locator(".cap-plan").filter(has_text=name)
    expect(plan).to_contain_text("已使用 0 / 总额 5")
    samples = page.get_by_label("样本数", exact=True)
    samples.fill("8")
    check = button(page, "预检依赖与额度")
    scroll(check, 634)
    film.scene(page, "先预检 8 条样本，核对任务所需额度", samples)
    film.tap(check)

    verdict = page.locator("#cap-verdict .cap-inset").filter(has_text=name)
    expect(verdict).to_contain_text("可用额度不足")
    expect(verdict).to_contain_text("需 8 次请求")
    expect(verdict).to_contain_text("可用 5 次请求")
    expect(button(verdict, "预留额度")).to_have_count(0)
    scroll(check, 634)
    film.scene(page, "专用额度只有 5 次，当前方案不可用", verdict, 2.32)
    film.tap(samples, lambda: samples.fill("4"))
    expect(page.locator("#cap-verdict")).to_contain_text("请重新预检")
    film.scene(page, "将本批缩减到 4 条，重新预检", samples)
    film.tap(check)

    expect(verdict).to_contain_text("通过预检")
    expect(verdict).to_contain_text("需 4 次请求")
    reserve = button(verdict, "预留额度")
    scroll(check, 634)
    film.scene(page, "选定本批方案，锁定 4 次请求额度", verdict, 2.04)
    film.tap(reserve)

    row = page.locator("tbody tr").filter(has_text=name)
    expect(row).to_contain_text("待结算")
    expect(row.locator("td").nth(3)).to_have_text("4")
    page.get_by_label("实际用量").fill("2")
    film.scene(page, "按本机台账登记实际用量 2 次", row, 1.92)
    film.tap(button(row, "结算"))
    expect(row).to_contain_text("已结算")
    expect(row.locator("td").nth(4)).to_have_text("2")
    page.get_by_role("link", name="资源与预检", exact=True).click()
    expect(plan).to_contain_text("已使用 2 / 总额 5")
    expect(plan).to_contain_text("已预留 0")
    expect(plan).to_contain_text("可用 3 次请求")
    film.scene(page, "结算后释放未用额度，剩余 3 次可用", plan, 3.08)
    film.finish()


def test_delegation(browser, logged_page, fdg_url):
    from scripts.demos.record import Film, WIDTH, LEFT, HEIGHT, button, scroll

    page = _workspace(logged_page, fdg_url, WIDTH + LEFT, HEIGHT)
    film = Film(browser, "delegation", "AI 委托", 5)
    page.goto(fdg_url + "/#ai")
    page.locator("#grant").click()
    page.get_by_label("用途").fill("项目周报 · 只读汇总")
    page.get_by_label("有效小时数").fill("2")
    scopes = page.locator('input[name="scope"]:checked')
    expect(scopes).to_have_count(1)
    expect(scopes).to_have_value("summary.read")
    film.scene(page, "仅授权读取汇总指标，有效期 2 小时", hold=2.2, dialog=True)

    # Never send a screenshot to the recorder while the one-time key is shown.
    film.tap(button(page, "签发限时密钥"))
    secret = page.locator("#promptBox pre")
    expect(secret).to_be_visible()
    token = secret.inner_text()
    button(page, "关闭").click()
    expect(secret).to_have_count(0)
    assert token and token not in page.content()
    headers = {"Authorization": "Bearer " + token}
    endpoint = fdg_url + "/api/agent/tools"
    tools = page.context.request.get(endpoint, headers=headers)
    assert tools.status == 200
    assert [item["id"] for item in tools.json()["tools"]] == ["summary.read"]

    row = page.locator("#ai-delegates tbody tr")
    expect(row).to_contain_text("项目周报 · 只读汇总")
    expect(row.locator("td").nth(1)).to_have_text("汇总指标")
    scroll(row, 220)
    film.scene(page, "核对授权范围，任务结束后撤销", row, 2.04)
    film.tap(button(row, "撤销授权"))
    confirm = button(page, "确认撤销")
    expect(confirm).to_be_visible()
    film.scene(page, "撤销立即生效，既有审计记录保留", hold=1.84, dialog=True)
    film.tap(confirm)
    expect(row).to_contain_text("已撤销")
    assert page.context.request.get(endpoint, headers=headers).status == 401
    scroll(row, 220)
    film.scene(page, "再次查询工具目录，原委托已失效", row, 2.08)

    page.goto(fdg_url + "/#audit")
    query = page.get_by_label("检索审计记录")
    query.fill("delegate.")
    button(page, "搜索").click()
    rows = page.locator("#auditRows tbody tr")
    expect(rows).to_have_count(2)
    expect(rows.first).to_contain_text("撤回委托")
    expect(rows.last).to_contain_text("签发委托")
    resources = rows.locator("code").all_text_contents()
    assert len(resources) == 2 and resources[0] == resources[1]
    assert token not in page.content()
    film.scene(
        page, "按同一对象核对签发与撤回记录", page.locator("#auditRows table"), 3.1
    )
    film.finish()
