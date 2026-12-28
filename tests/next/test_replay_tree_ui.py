"""Compare pinned multi-turn evidence and branch from an unpublished candidate."""

import json
import re

from playwright.sync_api import expect

from tests.next.test_voice_calls_ui import button, fits_screen
from tests.next.test_voice_replay_ui import open_tasks, run_task


def optimize_state(page):
    """Describe the page when 一键再优化 stops being a single unambiguous button.

    The button has exactly one render path (ReplayTree's OptimizeAction, drawn
    once for the focused task), so two matches mean two panels are mounted at
    once. Which two -- a second app root, a stale tree, or a second side panel
    -- is only visible from the DOM, never from the locator error.
    """
    return page.evaluate(
        """() => {
          const named = [...document.querySelectorAll('button')]
            .filter((b) => (b.textContent || '').trim() === '一键再优化')
          const describe = (b) => {
            const chain = []
            for (let n = b; n && chain.length < 12; n = n.parentElement) {
              const cls = (n.className || '').toString().trim().split(/\\s+/).filter(Boolean).join('.')
              chain.push(n.tagName.toLowerCase() + (cls ? '.' + cls : ''))
            }
            const box = b.getBoundingClientRect()
            return {
              chain: chain.join(' < '),
              visible: b.offsetParent !== null,
              rect: [Math.round(box.x), Math.round(box.y), Math.round(box.width), Math.round(box.height)],
              disabled: b.disabled,
            }
          }
          return {
            url: location.href,
            body_children: [...document.body.children].map((n) => n.tagName.toLowerCase() + (n.id ? '#' + n.id : '')),
            mains: document.querySelectorAll('main').length,
            diagrams: document.querySelectorAll('[aria-label="评测与优化分支"]').length,
            pressed: [...document.querySelectorAll('button[aria-pressed]')].map((b) => b.textContent.trim() + '=' + b.getAttribute('aria-pressed')),
            buttons: named.map(describe),
          }
        }"""
    )


def add_optimize_diagnostics(error, page, action):
    # A closed page or a navigation can also make page.evaluate fail.
    try:
        detail = json.dumps(optimize_state(page), ensure_ascii=False)
    except Exception as diagnostic:
        detail = f"无法读取页面状态（{type(diagnostic).__name__}）"
    error.add_note(f"一键再优化 {action}失败：{detail}")


def click_optimize(page):
    try:
        button(page, "一键再优化").click()
    except Exception as error:
        add_optimize_diagnostics(error, page, "点击")
        raise


def expect_optimize_enabled(page):
    try:
        expect(button(page, "一键再优化")).to_be_enabled(timeout=30000)
    except Exception as error:
        add_optimize_diagnostics(error, page, "状态断言")
        raise


def open_tree(page, fdg_url, *, candidate=False):
    open_tasks(page, fdg_url, label=candidate)
    button(page, "新建回放任务").click()
    if candidate:
        page.get_by_label("比较候选规则", exact=True).check()
        # Swap the two matching rules for the labeled DEMO-06, causing one
        # measurable regression while preserving all active production rules.
        button(page, "上移候选 6").click()
    run_task(page, "分支对照回放")
    task = page.url.rsplit("/", 1)[1]
    page.locator(f'a[href$="/tree/{task}"]').click()
    expect(button(page, "多轮对比")).to_be_visible()
    return task


def test_tree_round_alignment_and_missing_turns(logged_page, fdg_url):
    page = logged_page(width=390, height=844)
    open_tree(page, fdg_url)
    button(page, "选择通话").click()
    picker = page.get_by_role("dialog", name="选择对比通话")
    button(picker, "清空选择").click()
    picker.get_by_label("搜索通话").fill("DEMO-02")
    button(picker, "搜索").click()
    picker.get_by_role("checkbox", name=re.compile("DEMO-02")).check()
    expect(button(picker, "对比所选通话")).to_be_disabled()
    picker.get_by_label("搜索通话").fill("进度")
    button(picker, "搜索").click()
    picker.get_by_role("checkbox", name=re.compile("DEMO-01")).check()
    button(picker, "对比所选通话").click()
    page.get_by_label("分支维度").select_option("timing")
    expect(page.get_by_text("首个分歧 · 第 2 轮", exact=True)).to_be_visible()
    expect(page.get_by_text("1 通缺失轮次", exact=True)).to_be_visible()
    expect(page.get_by_text("已为您改到周日下午。", exact=True)).to_be_visible()
    expect(page.get_by_role("link", name="定位标注", exact=True)).to_have_attribute(
        "href", re.compile(r"^#voice/.+/annotate/[^/]+/2$")
    )
    tree = page.get_by_role("list", name="对话分支")
    expect(tree.get_by_role("listitem")).to_have_count(3)
    button(page, "收起分支").click()
    expect(tree.get_by_role("listitem")).to_have_count(1)
    button(page, "全部展开").click()
    tree.locator("button[aria-current]").first.click()
    expect(page.get_by_text("预约的回访想改期。", exact=True)).to_be_visible()
    expect(page.get_by_text("帮我查一下服务申请的进度。", exact=True)).to_be_visible()
    button(page, "定位首个分歧").click()
    expect(page.get_by_role("heading", name="第 2 轮对照")).to_be_visible()
    page.get_by_label("分支维度").select_option("reply")
    expect(page.get_by_text("首个分歧 · 第 1 轮", exact=True)).to_be_visible()
    expect(page.get_by_text("坐席回复不同", exact=True)).to_be_visible()
    fits_screen(page)


def test_tree_candidate_regression_and_child_optimization(logged_page, fdg_url):
    page = logged_page()
    original = open_tree(page, fdg_url, candidate=True)
    button(page, "优化分支").click()
    page.get_by_label("筛选变异轮次", exact=True).select_option("regressed")
    expect(
        page.locator("span.badge").filter(has_text=re.compile("^退化$")).first
    ).to_be_visible()
    expect(page.get_by_text("候选 · 故障报修", exact=True)).to_be_visible()
    expect(page.get_by_text("原预测 · 进度查询", exact=True)).to_be_visible()
    with page.expect_response(re.compile(r"/replays/[^/]+/optimize$")) as response:
        click_optimize(page)
    task = response.value.json()
    assert task["id"] != original and task["parent_id"] == original
    assert task["baseline_source"] == "parent_candidate"
    assert task["plan"]["auto_optimize"] and not task["plan"]["channels"]
    expect(page).to_have_url(re.compile("/tree/" + re.escape(task["id"]) + "$"))
    expect(page.get_by_text("父任务候选", exact=True)).to_be_visible()
    expect_optimize_enabled(page)
    graph = page.get_by_role("list", name="评测与优化分支")
    expect(graph.get_by_role("listitem")).to_have_count(2)
    expect(graph.locator("button[aria-current=true]")).to_contain_text("已完成")
    expect(page.get_by_text("1 修复 · 0 退化", exact=True)).to_be_visible()
    expect(page.get_by_text("候选 · 进度查询", exact=True)).to_be_visible()
    graph.locator("button[aria-current]").first.click()
    expect(page.get_by_role("link", name="任务详情", exact=True)).to_have_attribute(
        "href", re.compile("/replay/" + re.escape(original) + "$")
    )
    expect_optimize_enabled(page)
    fits_screen(page)
    page.set_viewport_size({"width": 390, "height": 844})
    fits_screen(page)
    # Switching back must discard the child's action, including its task ID.
    expect(button(page, "一键再优化")).to_have_count(1)
    with page.expect_response(re.compile(r"/replays/[^/]+/optimize$")) as second:
        click_optimize(page)
    assert second.value.ok
    assert second.value.json()["parent_id"] == original
