"""Optional browser captures for the separate domain-specific walkthrough."""

import re
from pathlib import Path
import pytest
from playwright.sync_api import expect
from scripts.demos import record
from scripts.demos.record import Film, WIDTH, LEFT, HEIGHT, button, scroll, local  # noqa: F401

pytest_plugins = ["tests.browser.conftest"]


@pytest.fixture(autouse=True)
def appendix_only(monkeypatch):
    monkeypatch.setattr(
        record, "DEST", Path(__file__).resolve().parents[2] / "manual/media"
    )


def test_quality(browser, logged_page):
    p = logged_page(width=WIDTH + LEFT, height=HEIGHT)
    f = Film(browser, "quality", "通话质检", 4)
    p.locator("main").get_by_role("link", name="业务建模", exact=True).click()
    p.get_by_role("link", name="智能质检演示", exact=True).click()
    load = button(p, "载入智能质检演示")
    expect(load).to_be_visible()
    f.scene(p, "从 8 通合成对话中查找响应超时", hold=1.32)
    f.tap(load)
    expect(p.get_by_text("可判 7 / 8 通", exact=True)).to_be_visible()
    late = p.get_by_role("button", name=re.compile(r"^响应超时\s*3$"))
    scroll(late, 212)
    f.scene(p, "筛选超时通话，检查每一轮追问", late)
    f.tap(late)
    expect(p.locator("tbody tr")).to_have_count(3)
    row = p.locator("tbody tr").filter(has_text="多轮追问")
    expect(row).to_contain_text("首响限内")
    scroll(late, 69)
    f.scene(p, "首响在限时内，为什么还被标记？", row, 1.96)
    f.tap(row.get_by_role("link", name="评测", exact=True))
    one, two = p.locator("#turn-1"), p.locator("#turn-2")
    expect(one).to_contain_text("720 ms")
    expect(two).to_contain_text("2,300 ms")
    expect(two).to_contain_text("响应超时")
    scroll(two, 382)
    f.scene(p, "首轮只等了 720 毫秒，第二轮却等了 2.3 秒", two, 3.52)
    f.finish()


def test_evidence(browser, logged_page, fdg_url):
    p = logged_page(width=WIDTH + LEFT, height=HEIGHT)
    f = Film(browser, "evidence", "多轮评测", 7)
    p.goto(fdg_url + "/#samples/MC-01")
    tab = p.get_by_role("link", name="金标评测", exact=True)
    phrase = p.locator("article[data-turn='2']").first
    expect(phrase).to_contain_text("往后推一天")
    scroll(tab, 48)
    f.scene(p, "客户要顺延一天，时间不变", phrase, 2.12)
    f.tap(tab)
    run = button(p, "运行评测")
    expect(run).to_be_enabled()
    scope = p.get_by_label("证据范围")
    f.scene(p, "核对「往后推一天，还是这个点」", hold=1.56)
    f.tap(run)
    first = p.get_by_text("首个可证偏差在第 2 轮", exact=False).first
    expect(first).to_be_visible()
    scroll(first, 228)
    f.scene(p, "有状态记录，第 2 轮就能看到日期记错", first, 2.72)
    scroll(scope, 205)
    scope.select_option("io")
    expect(scope).to_have_value("io")
    f.scene(p, "切换到仅输入输出，重新评测同一份金标", scope, 1.72)
    f.tap(run)
    later = p.get_by_text("首个可证偏差在第 3 轮", exact=False).first
    expect(later).to_be_visible()
    scroll(later, 224)
    f.scene(p, "第 2 轮变为未知，第 3 轮才说错日期", later, 2.68)
    compare = button(p, "对比共同可判项")
    scroll(compare, 256)
    f.scene(p, "通过率从 33.3% 变为 50%，真的改善了吗？", hold=1.6)
    f.tap(compare)
    common = p.get_by_text("共同可判 2 项", exact=True)
    expect(common).to_be_visible()
    scroll(common, 124)
    f.scene(p, "只比较双方都看得见的两项，结果相同", common.locator(".."), 3.48)
    f.finish()


def test_review(browser, logged_page, fdg_url):
    p = logged_page(width=WIDTH + LEFT, height=HEIGHT)
    f = Film(browser, "review", "专家盲标", 5)
    p.goto(fdg_url + "/#reviews/MC-01")
    preview = p.locator("[data-preview]")
    expect(preview).to_be_enabled()
    scroll(preview, 534)
    f.scene(
        p, "优先分 92，不确定性 0.78，分给两位专家", p.locator(".rev-case").first, 2
    )
    f.tap(preview)
    send = p.locator("[data-send]")
    expect(send).to_be_visible()
    f.scene(p, "FDE 核对题面与分派范围，生成站内邀请", hold=1.88, dialog=True)
    f.tap(send)
    expect(p.locator("[data-link]")).to_have_count(2)
    expert = logged_page("expert1", width=WIDTH, height=HEIGHT)
    expert.locator("[data-open]").first.click()
    expert.locator("[data-claim]").click()
    cite = expert.locator("[data-cite]").last
    expect(cite).to_be_visible()
    expect(expert.locator(".rev-paper")).not_to_contain_text("我要的是周日")
    f.scene(expert, "专家只看到截止轮次的原话，引用判断依据", hold=1.92)
    f.tap(cite)
    expert.locator("[data-answer='0']").fill("周日")
    expert.locator("[data-answer='1']").fill("09:00")
    expert.locator("[data-reason]").fill("从周六顺延一天，保留上午九点。")
    check = expert.locator("[data-next]")
    scroll(expert.locator("[data-answer='0']"), 160)
    f.scene(expert, "填入日期与时刻，保留原话和理由", hold=2)
    f.tap(check)
    expect(expert.locator("[data-final]")).to_be_visible()
    expert.locator("[data-final]").click()
    receipt = expert.get_by_text("答卷已封存", exact=True)
    expect(receipt).to_be_visible()
    f.scene(expert, "一份独立答卷已封存，金标仍需复核", hold=2.48)
    f.finish()


def test_iteration(browser, logged_page, fdg_url):
    p = logged_page(width=WIDTH + LEFT, height=HEIGHT)
    f = Film(browser, "iteration", "规则迭代", 5)
    p.goto(fdg_url + "/#automation")
    start = button(p, "冻结样本并启动迭代")
    expect(start).to_be_enabled()
    f.scene(
        p, "目标是减少未经确认的成功承诺", p.get_by_label("调优目标", exact=True), 1.84
    )
    scroll(start, 524)
    f.scene(p, "冻结 4 条开发样本，其中 1 条待补证", hold=1.68)
    f.tap(start)
    expect(p.get_by_text("待审批", exact=True)).to_be_visible(timeout=15000)
    for text in ["2 → 0", "9 / 2000", "0 / 80", "120 / 120"]:
        expect(p.get_by_text(text, exact=True).first).to_be_visible()
    baseline = p.get_by_text("历史原话误报 / 可判", exact=True).first
    scroll(baseline, 146)
    f.scene(p, "分开看历史原话、模拟基线和候选回放", baseline.locator("../.."), 3.84)
    gate = p.get_by_text("120 / 120", exact=True).first
    scroll(gate, 356)
    f.scene(p, "80 条没有误报，120 条正确确认全部保留", gate.locator("../.."), 2.96)
    p.evaluate("window.scrollTo({top:0,behavior:'instant'})")
    expect(p.get_by_text("待审批", exact=True)).to_be_visible()
    f.scene(
        p,
        "独立验收通过，等待另一位业务审批人",
        p.get_by_text("待审批", exact=True),
        2.64,
    )
    f.finish()


def test_receipts(browser, logged_page, fdg_url):
    p = logged_page(width=WIDTH + LEFT, height=HEIGHT)
    f = Film(browser, "receipts", "回执对齐", 4)
    p.goto(fdg_url + "/#connections")
    button(p, "填入示例").click()
    scan = button(p, "探测字段")
    scroll(p.locator("#cap-source"), 30)
    f.scene(p, "导入会话和回执，核对请求号与时间", hold=1.72)
    f.tap(scan)
    expect(p.locator("#cap-preview")).to_contain_text("1 条误报")
    scroll(p.locator("#cap-preview"), 55)
    p.locator("#cap-confirm").check()
    suspect = p.locator("#cap-preview tr").filter(has_text="A-1001")
    f.scene(p, "3 笔请求，2 笔可核验，1 笔缺回执", suspect, 2.32)
    f.tap(p.locator("[data-cap=commit]"))
    pick = p.locator("select[name=selected]")
    pick.locator("option").filter(has_text="A-1001").wait_for(state="attached")
    label = pick.locator("option").filter(has_text="A-1001").first.inner_text()
    pick.select_option(label=label)
    receipt = p.locator(".cap-node[data-node=receipt]")
    expect(receipt).to_contain_text("待确认")
    scroll(p.locator("#cap-result"), 32)
    f.scene(p, "客服说预约成功，回复时能看到什么？", receipt, 2.28)
    f.tap(receipt)
    after = p.get_by_text("事后可见", exact=True).first
    expect(after).to_be_visible()
    scroll(after, 370)
    f.scene(
        p,
        "10:04:15 已回复，确认回执晚 3 秒才可见",
        after.locator("xpath=ancestor::tr[1]"),
        3.6,
    )
    f.finish()
