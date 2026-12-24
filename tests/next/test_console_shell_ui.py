"""Exercise responsive navigation and role-scoped page search."""

from playwright.sync_api import expect


def test_compact_sidebar_keeps_route_and_accessible_links(logged_page, fdg_url):
    page = logged_page(width=1440)
    sidebar = page.locator("#sidebar")
    nav = sidebar.get_by_role("navigation", name="主导航")
    current = nav.locator('a[aria-current="page"]')
    expect(page).to_have_url(fdg_url + "/#dashboard")
    expect(current).to_have_accessible_name("FDE 大盘")
    full_width = sidebar.evaluate("el => getComputedStyle(el).width")

    page.get_by_role("button", name="收起侧栏", exact=True).click()
    expect(sidebar).not_to_have_css("width", full_width)
    expect(page).to_have_url(fdg_url + "/#dashboard")
    expect(current).to_have_accessible_name("FDE 大盘")
    nav.get_by_role("link", name="流程指引", exact=True).click()
    expect(page).to_have_url(fdg_url + "/#guide")
    expect(page.get_by_role("heading", name="流程指引", exact=True)).to_be_visible()
    expect(current).to_have_accessible_name("流程指引")

    page.get_by_role("button", name="展开侧栏", exact=True).click()
    expect(sidebar).to_have_css("width", full_width)
    expect(current).to_have_text("流程指引")
    expect(page).to_have_url(fdg_url + "/#guide")


def test_mobile_drawer_isolates_focus_and_closes_on_navigation(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    menu = page.get_by_role("button", name="菜单", exact=True)
    nav = page.get_by_role("navigation", name="主导航")
    # Keep a DOM locator so the background link can be probed even when inert.
    link = page.locator('main a[href="#modeling"]')
    expect(link).to_be_visible()
    menu.click()
    expect(nav).to_be_visible()
    link.focus()
    expect(page.locator("#sidebar :focus")).to_have_count(1)

    page.keyboard.press("Escape")
    expect(nav).to_be_hidden()
    expect(menu).to_be_focused()
    expect(menu).to_have_attribute("aria-expanded", "false")
    link.focus()
    expect(link).to_be_focused()

    menu.click()
    nav.get_by_role("link", name="流程指引", exact=True).click()
    expect(nav).to_be_hidden()
    expect(menu).to_have_attribute("aria-expanded", "false")
    expect(page).to_have_url(fdg_url + "/#guide")
    expect(page.get_by_role("heading", name="流程指引", exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_page_finder_only_lists_authorized_pages_and_restores_focus(
    logged_page, fdg_url
):
    page = logged_page("admin", width=390, height=844)
    trigger = page.get_by_role("button", name="查找页面", exact=True)
    finder = page.get_by_role("dialog", name="查找页面")
    query = finder.get_by_role("searchbox", name="页面或分组名称")
    links = finder.get_by_role("link")

    trigger.click()
    expect(query).to_be_focused()
    expect(finder.locator('[aria-current="page"]')).to_have_attribute(
        "href", "#workspace"
    )
    assert links.evaluate_all("links => links.map(link => link.hash)") == [
        "#workspace",
        "#connections",
        "#models",
        "#audit",
    ]
    query.fill("自动迭代")
    expect(links).to_have_count(0)
    expect(finder.get_by_role("status")).to_contain_text("没有匹配的页面")
    query.press("Escape")
    expect(finder).to_be_hidden()
    expect(trigger).to_be_focused()
    expect(page).to_have_url(fdg_url + "/#workspace")

    trigger.click()
    expect(query).to_have_value("")
    query.fill("审计")
    expect(links).to_have_attribute("href", "#audit")
    query.press("Enter")
    expect(finder).to_be_hidden()
    expect(page).to_have_url(fdg_url + "/#audit")


def test_page_finder_keyboard_respects_composition_and_editors(logged_page, fdg_url):
    page = logged_page(width=1440)
    nav = page.get_by_role("navigation", name="主导航")
    home = nav.get_by_role("link", name="FDE 大盘", exact=True)
    finder = page.get_by_role("dialog", name="查找页面")
    home.focus()
    home.dispatch_event("keydown", {"key": "k", "ctrlKey": True, "isComposing": True})
    expect(finder).to_be_hidden()
    expect(home).to_be_focused()

    home.press("Control+k")
    query = finder.get_by_role("searchbox", name="页面或分组名称")
    expect(query).to_be_focused()
    query.fill("质量治理")
    expect(finder.get_by_role("link")).to_have_count(5)
    query.dispatch_event("keydown", {"key": "Enter", "isComposing": True})
    expect(query).to_be_focused()
    expect(page).to_have_url(fdg_url + "/#dashboard")
    query.press("ArrowDown")
    expect(finder.locator('a[href="#samples"]')).to_be_focused()
    page.keyboard.press("Enter")
    expect(finder).to_be_hidden()
    expect(page).to_have_url(fdg_url + "/#samples")

    editor = page.get_by_label("检索样本")
    editor.fill("预约改期")
    editor.press("Control+k")
    expect(finder).to_be_hidden()
    expect(editor).to_be_focused()
    expect(editor).to_have_value("预约改期")


def test_mobile_drawer_reveals_current_page_and_unlocks_on_resize(logged_page, fdg_url):
    page = logged_page(width=320, height=620)
    page.goto(fdg_url + "/#audit")
    expect(page.get_by_role("heading", name="操作审计")).to_be_visible()
    page.get_by_role("button", name="菜单", exact=True).click()
    link = page.locator('#sidebar [aria-current="page"]')
    expect(link).to_have_accessible_name("操作审计")
    expect(link).to_be_in_viewport(ratio=1)

    page.set_viewport_size({"width": 1366, "height": 768})
    expect(page.locator(".wb-content")).not_to_have_attribute("inert", "")
    page.get_by_role("button", name="查找页面").click()
    expect(page.get_by_role("searchbox", name="页面或分组名称")).to_be_focused()
    page.keyboard.press("Escape")
    expect(page).to_have_url(fdg_url + "/#audit")


def test_button_motion_respects_reduced_motion_and_fixed_hit_area(logged_page):
    page = logged_page(width=1440)
    page.emulate_media(reduced_motion="no-preference")
    refresh = page.get_by_role("button", name="刷新页面", exact=True)
    icon = refresh.locator("svg")
    bounds = refresh.bounding_box()
    refresh.hover()
    expect(icon).not_to_have_css("transform", "none")
    assert refresh.bounding_box() == bounds
    page.emulate_media(reduced_motion="reduce")
    expect(icon).to_have_css("transform", "none")
    assert refresh.bounding_box() == bounds

    # Pressing a primary action still gives a static inset cue in reduced motion.
    action = page.locator("main .page-head .primary").first
    action.hover()
    target = action.bounding_box()
    page.mouse.down()
    try:
        assert action.evaluate("el => getComputedStyle(el).boxShadow.includes('inset')")
        assert action.bounding_box() == target
    finally:
        page.mouse.move(2, 2)
        page.mouse.up()


def test_native_menu_keyboard_long_names_and_high_contrast(logged_page):
    page = logged_page(width=320, height=844)
    scope = page.get_by_role("combobox", name="分析范围")
    expect(scope).to_have_value("all")
    # A long business label must not move nearby controls or clip a menu edge.
    height = scope.bounding_box()["height"]
    scope.evaluate(
        """el => { el.options[0].textContent = '运营区域' + 'very_long_key_'.repeat(8) }"""
    )
    assert scope.bounding_box()["height"] == height
    if scope.evaluate("el => getComputedStyle(el).appearance === 'base-select'"):
        scope.click()
        for option in scope.locator("option").all():
            bounds = option.bounding_box()
            assert bounds and 0 <= bounds["x"] <= 320 - bounds["width"]
        page.keyboard.press("Escape")
        expect(scope).to_be_focused()
        expect(scope).to_have_value("all")
        scope.click()
        page.keyboard.press("ArrowDown")
        page.keyboard.press("Enter")
        expect(scope).to_have_value("current")
    page.emulate_media(forced_colors="active", reduced_motion="reduce")
    expect(scope).not_to_have_css("appearance", "base-select")
    scope.select_option("all")
    expect(scope).to_have_value("all")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_connector_search_uses_the_current_roles_navigation(logged_page, fdg_url):
    page = logged_page("admin")
    page.get_by_role("button", name="查找页面", exact=True).click()
    finder = page.get_by_role("dialog", name="查找页面")
    search = finder.get_by_role("searchbox")
    for term in ("MCP", "OpenAPI", "连接器"):
        search.fill(term)
        expect(finder.get_by_role("link")).to_have_attribute(
            "href", "#connections/connectors"
        )
    search.press("Enter")
    expect(page).to_have_url(fdg_url + "/#connections/connectors")
    expect(page.get_by_role("heading", name="已登记连接器")).to_be_visible()

    auditor = logged_page("auditor")
    auditor.get_by_role("button", name="查找页面", exact=True).click()
    finder = auditor.get_by_role("dialog", name="查找页面")
    finder.get_by_role("searchbox").fill("MCP")
    expect(finder.get_by_role("link")).to_have_count(0)
    expect(finder.get_by_role("status")).to_contain_text("没有匹配的页面")


def test_account_actions_align_on_desktop_and_stack_on_mobile(logged_page):
    page = logged_page(width=1440)
    page.get_by_role("link", name="账户设置", exact=True).click()
    main = page.get_by_role("main")
    save = main.get_by_role("button", name="保存密码", exact=True)
    logout = main.get_by_role("button", name="退出登录", exact=True)
    expect(save).to_be_visible()
    expect(logout).to_be_visible()
    left, right = save.bounding_box(), logout.bounding_box()
    assert left["x"] + left["width"] <= right["x"]
    assert abs(left["y"] - right["y"]) <= 1
    assert abs(left["height"] - right["height"]) <= 1

    page.set_viewport_size({"width": 390, "height": 844})
    top, bottom = save.bounding_box(), logout.bounding_box()
    assert top["y"] + top["height"] <= bottom["y"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
