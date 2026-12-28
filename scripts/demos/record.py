"""Record the README from isolated browser tests. No network service or account required."""

import base64
import os
import re
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import pytest
from playwright.sync_api import expect

from scripts.demos.governance import _workspace, test_budget, test_delegation  # noqa: F401

pytest_plugins = ["tests.browser.conftest"]

HERE = Path(__file__).resolve().parent
DEST = HERE.parents[1] / "docs/media"
WIDTH, HEIGHT, LEFT = 1040, 688, 224


@pytest.fixture(autouse=True)
def local(monkeypatch):
    monkeypatch.setenv("FDG_TEST_FRONTEND", "next")
    if os.environ.get("FDG_FRONTEND") not in (None, "next"):
        pytest.fail("需要使用 Next.js 构建。")


def button(p, text):
    return p.get_by_role("button", name=text, exact=True)


def scroll(loc, y=200):
    loc.evaluate(
        "(el,y)=>window.scrollBy({top:el.getBoundingClientRect().top-y,behavior:'instant'})",
        y,
    )


class Film:
    def __init__(self, browser, path, label, steps):
        self.name, self.label, self.steps = path, label, steps
        self.screen = browser.new_page(viewport={"width": WIDTH, "height": HEIGHT + 66})
        self.screen.goto((HERE / "stage.html").as_uri())
        self.files = TemporaryDirectory()
        self.dest = Path(self.files.name)
        self.frames = []
        self.n = 0

    def frame(self, seconds, pos=None):
        self.screen.evaluate("pos=>move(pos)", pos)
        name = f"f{len(self.frames):03}.png"
        self.screen.screenshot(path=self.dest / name)
        self.frames.append((name, seconds))

    def scene(self, page, caption, focus=None, hold=1.65, dialog=False):
        self.n += 1
        # Wait for an existing toast to leave, so it never covers the evidence.
        page.locator(".toast").first.wait_for(state="hidden", timeout=6500)
        page.evaluate("() => document.fonts.ready")
        assert page.locator("input[type=password]:visible").count() == 0
        w = page.viewport_size["width"]
        self.left = (w - WIDTH) // 2 if dialog else w - WIDTH
        box = self.rectangle(focus) if focus is not None else None
        data = page.screenshot(
            clip={"x": self.left, "y": 0, "width": WIDTH, "height": HEIGHT},
            animations="disabled",
            caret="hide",
        )
        self.screen.evaluate(
            "args=>show(args)",
            [
                "data:image/png;base64," + base64.b64encode(data).decode(),
                self.label,
                caption,
                self.n,
                self.steps,
                box,
            ],
        )
        self.frame(hold)
        if "FDG_DEMO_PROOFS" in os.environ:
            proof = Path(os.environ["FDG_DEMO_PROOFS"])
            proof.mkdir(parents=True, exist_ok=True)
            self.screen.screenshot(path=proof / f"{self.name}-{self.n}.png")

    def rectangle(self, loc):
        loc.wait_for()
        b = loc.bounding_box()
        x, y, w, h = b["x"] - self.left, b["y"], b["width"], b["height"]
        assert min(x, y) >= 0 and x + w <= WIDTH + 1 and y + h <= HEIGHT + 1, (
            self.name,
            self.n,
            x,
            y,
            w,
            h,
        )
        return [x, y, w, h]

    def tap(self, loc, action=None):
        x, y, w, h = self.rectangle(loc)
        x, y = x + w * 0.58, y + h * 0.51
        dx = 112 if x > WIDTH / 2 else -112
        dy = 74 if y > HEIGHT / 2 else -74
        for i in range(7):
            t = (1 - i / 6) ** 2
            self.frame(0.08, [x - dx * t, y - dy * t, 0])
        for d in (18, 32, 46):
            self.frame(0.08, [x, y, d])
        self.frame(0.12, [x, y, 0])
        if action is None:
            loc.click()
        else:
            action()

    def finish(self):
        assert self.n == self.steps
        entries = "".join(
            f"file {name}\nduration {delay}\n" for name, delay in self.frames
        )
        (self.dest / "frames.txt").write_text(entries)
        output = self.dest / (self.name + ".gif")
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-f",
                "concat",
                "-i",
                "frames.txt",
                "-vf",
                "split[a][b];[a]palettegen=stats_mode=full[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                "-fps_mode",
                "vfr",
                "-loop",
                "0",
                "-final_delay",
                str(round(self.frames[-1][1] * 100)),
                str(output),
            ],
            cwd=self.dest,
            check=True,
            timeout=90,
        )
        DEST.mkdir(exist_ok=True, parents=True)
        (DEST / output.name).write_bytes(output.read_bytes())
        print(self.name, len(self.frames), output.stat().st_size)
        self.screen.close()
        self.files.cleanup()


def test_tenant(browser, logged_page, fdg_url):
    admin = logged_page("admin", width=WIDTH + LEFT, height=HEIGHT)
    film = Film(browser, "tenant", "租户与系统", 4)
    name = "研发中心 · 智能体平台"
    target = "推理网关 · 验证环境"
    admin.locator("#newWorkspace").click()
    admin.get_by_label("租户名称").fill(name)
    admin.locator('select[name="industry"]').select_option("通用")
    admin.get_by_label("接入范围").select_option("full")
    create = button(admin, "创建并进入")
    film.scene(admin, "为项目选择租户模板和接入范围", create, 2.2, dialog=True)
    film.tap(create)
    expect(admin.locator(".page-head")).to_contain_text(name)
    add = admin.locator("#newTarget")
    film.scene(admin, "进入独立工作区，核对已有系统", add, 2.1)
    film.tap(add)
    admin.get_by_label("系统名称").fill(target)
    admin.get_by_label("系统类型").select_option("business")
    confirm = button(admin, "确认绑定")
    film.scene(admin, "为同一租户绑定另一个目标实例", confirm, 2.2, dialog=True)
    film.tap(confirm)
    row = admin.get_by_role("row").filter(has_text=target)
    expect(row).to_be_visible()
    expect(row.locator("code")).not_to_have_text("")
    film.scene(admin, "核对系统标识与范围，数据来源仍需另行验证", row, 3.3)
    film.finish()
    admin.get_by_label("切换租户").select_option("hl")
    expect(admin.locator(".wb-top")).to_contain_text("仅输入输出")
    expect(admin.locator(".wb-view")).not_to_contain_text(target)


def test_tools(browser, logged_page, fdg_url):
    page = _workspace(logged_page, fdg_url, WIDTH + LEFT, HEIGHT)
    film = Film(browser, "tools", "工具与依赖", 4)
    page.goto(fdg_url + "/#connections/tools")
    extract = page.get_by_text("提取为组合工具", exact=True)
    portion = page.locator(".cap-library")
    scroll(portion, 40)
    film.scene(page, "从当前租户可用的能力中选择依赖", extract, 2.1)
    film.tap(extract)
    name = "运行证据核对"
    page.get_by_label("工具名称").fill(name)
    save = button(page, "保存组合工具")
    scroll(save, 603)
    film.scene(page, "固定三项依赖，保存为组合工具", save, 2.4)
    film.tap(save)
    row = page.get_by_role("row").filter(has_text=name)
    expect(row).to_contain_text("可用")
    disable = page.locator('[data-id="alignment"]').filter(visible=True).first
    expect(disable).to_have_text("停用")
    scroll(portion, 55)
    film.scene(page, "组合工具已可用，停用其中一项依赖", disable, 2.2)
    film.tap(disable)
    expect(row).to_contain_text("依赖停用")
    scroll(portion, 55)
    film.scene(page, "依赖失效后，组合工具也停止提供能力", row, 3.2)
    film.finish()


def test_workflow(browser, logged_page, fdg_url):
    page = _workspace(logged_page, fdg_url, WIDTH + LEFT, HEIGHT)
    film = Film(browser, "workflow", "调优编排", 5)
    page.goto(fdg_url + "/#optimization/flows")
    page.locator("[data-flow-name]").fill("智能体评测 · 覆盖率检查")
    picker = page.locator("[data-add]")
    picker.select_option("evidence.coverage@1")
    insert = page.locator('[data-opt="add"]')
    scroll(insert, 585)
    film.scene(page, "为调优流程加入证据覆盖率检查", insert, 1.94)
    film.tap(insert)
    threshold = page.locator(".opt-config input[data-param]")
    scroll(threshold, 268)
    film.scene(page, "检查输入、输出与缺证时的停止条件", threshold, 2.3)
    film.tap(threshold, lambda: threshold.fill("90"))
    expect(threshold).to_have_value("90")
    scroll(threshold, 408)
    film.scene(page, "设置最低覆盖率 90%，不足时暂停搜索", threshold, 2.4)
    page.evaluate("window.scrollTo({top:0,behavior:'instant'})")
    validate = page.locator('[data-opt="validate"]')
    film.tap(validate)
    message = page.locator("[data-message]")
    expect(message).to_contain_text("校验通过")
    film.scene(page, "校验节点类型和先后顺序", message, 1.86)
    # Render the pointer frames before starting the HTTP response clock.
    save = page.locator('[data-opt="save"]')
    film.tap(save, lambda: None)
    with page.expect_response("**/plans/save") as saved:
        save.click()
    assert saved.value.ok
    flow = saved.value.json()
    assert flow["revision"] == 1
    assert any(
        n["use"] == "evidence.coverage@1" and 90 in n["params"].values()
        for n in flow["nodes"]
    )
    expect(message).to_contain_text("已保存 v1")
    film.scene(page, "保存版本与摘要，供后续运行核对", message, 3.3)
    film.finish()


def test_delivery(browser, logged_page, fdg_url):
    """Capture an end-to-end metric contract in two independently authenticated contexts."""
    from tests.browser.test_delivery import command, confirm, view

    film = Film(browser, "delivery", "指标契约", 14)
    page = logged_page("fde", width=WIDTH + LEFT, height=HEIGHT)
    reviewer = logged_page("approver", width=WIDTH + LEFT, height=HEIGHT)
    view(page, fdg_url, "/new")
    command(page, "编辑 DSL")
    command(page, "填入示例")
    expect(page.locator("#dl-source")).to_have_value(re.compile("DEMO-042"))
    command(page, "校验并预览")
    picker = page.locator("[name=previewTask]")
    picker.select_option("T3")
    expect(page.locator("[data-confirm]")).to_have_count(2)
    scroll(page.locator("[data-dsl]"), 72)
    film.scene(page, "校验指标 DSL，预览 T3 的评测表单", picker, 3.2)
    command(page, "应用到表单")
    command(page, "保存草稿")
    command(page, "启用本版")
    confirm(page, "确认启用")
    expect(page.locator(".dl-stats")).to_contain_text("0 / 5")
    url = page.url
    box = page.get_by_role("dialog")

    def approve(number, review):
        row = "[data-task-row=T" + str(number) + "]"
        expect(page.locator(row)).to_contain_text("待验收")
        if reviewer.url == url:
            reviewer.reload()
        else:
            reviewer.goto(url)
        task = reviewer.locator(row)
        expect(task).to_contain_text("待验收")
        accept = button(task, "验收通过")
        if number == 3:
            expect(task).to_contain_text("系统复核 · 检查点通过 1/3")
            scroll(task, 14)
            film.scene(reviewer, "独立验收人核实基线报告，保留失败项", accept, 3.2)
            film.tap(accept)
        elif number == 5:
            expect(reviewer.locator(".dl-stats")).to_contain_text("60%")
            expect(reviewer.locator(".dl-stats")).to_contain_text("5 / 5")
            scroll(task, 25)
            film.scene(reviewer, "5 项都已提交，复测待验收，进度仍是 60%", accept, 3.5)
            film.tap(accept)
        else:
            accept.click()
        reviewer.get_by_role("dialog").locator("[name=note]").fill(review)
        confirm(reviewer, "验收通过")
        expect(task).to_contain_text("已验收")
        page.reload()
        expect(page.locator(row)).to_contain_text("已验收")

    for i, note in enumerate(("已确认统计口径", "已核对业务回执映射"), 1):
        button(page.locator(f"[data-task-row=T{i}]"), "提交凭据").click()
        box.locator("[name=reference]").fill(f"DEMO-042-T{i}")
        box.locator("[name=note]").fill(note)
        confirm(page, "提交独立验收")
        approve(i, note)

    start = page.get_by_role("link", name="开始评测")
    scroll(page.locator("[data-task-row=T3]"), 14)
    film.scene(page, "前两项已验收，按冻结的版本开始评测", start, 2.5)
    film.tap(start)
    command(page, "预览判定")
    panel = page.get_by_role("region", name="评测结果")
    expect(panel).to_contain_text("第 4 轮恢复")
    scroll(panel, 14)
    failed = button(panel, "失败 2")
    film.scene(page, "第 4 轮已纠正，第 2、3 轮仍判失败", failed, 3.3)
    film.tap(failed)
    expect(panel.locator("li:visible")).to_have_count(2)
    save = button(panel, "保存评测报告")
    panel.locator("[data-audit] summary").click()
    panel.get_by_role("combobox", name="跟踪字段").select_option(label="日期")
    expect(panel.locator(".dl-trail b")).to_have_text(["周六", "周六", "周日"])
    scroll(save, HEIGHT - 95)
    film.scene(page, "跟踪日期变化，保存全部检查点", save, 3.3)
    film.tap(save)
    command(page, "用此报告提交")
    expect(box.get_by_role("checkbox")).to_have_count(2)
    for check in box.get_by_role("checkbox").all():
        check.check()
    confirm(page, "提交独立验收")
    approve(3, "已核对基线偏差，提交整改")

    page.get_by_role("link", name="版本对照", exact=True).click()
    command(page, "运行示例对照")
    expect(panel).to_contain_text("共同可判 3 / 4")
    expect(panel).to_contain_text("修复 1 笔 · 退化 1 笔")
    scroll(panel, 14)
    regression = button(panel, "退化 1")
    film.scene(page, "两版都对了 2 / 3，筛出退化的请求", regression, 3.2)
    film.tap(regression)
    expect(panel.locator("li:visible")).to_contain_text("R-03")
    rerun = button(panel, "用补证样例复跑 v3")
    scroll(panel, 74)
    film.scene(page, "R-03 旧版正确、新版错误，用补证样例复跑", rerun, 3.2)
    film.tap(rerun)
    expect(panel).to_contain_text("4 / 4")
    command(page, "与上轮 v2 比")
    expect(panel).to_contain_text("共同可判 3 / 4")
    command(page, "新增可比 1")
    change = panel.locator("[data-verdict=gained]")
    expect(change).to_contain_text("R-04")
    expect(panel.locator("li:visible")).to_have_count(1)
    scroll(panel, 14)
    film.scene(page, "R-04 补回回执，单列为新增可比", change, 3.3)
    command(page, "用此报告提交")
    confirm(page, "提交独立验收")
    approve(4, "合成样例已补证并完成复跑")
    page.get_by_role("link", name="按回执评测").click()
    output = page.locator("[data-output]")
    ref = page.locator("[name=reference]")
    receipts = page.locator("[data-receipts]")

    def scenario(label, note):
        command(page, label)
        expect(ref).to_have_value("DEMO-042-" + note)
        command(page, "预览判定")

    scenario("覆盖不足", "缺证")
    expect(output).to_contain_text("83.33%")
    expect(output).to_contain_text("还需 1 笔可判")
    command(page, "缺证 2")
    expect(receipts.locator("tbody tr")).to_have_count(2)
    scroll(receipts, 5)
    film.scene(
        page,
        "8 / 10 达到目标值，覆盖只有 10 / 12，暂不能判通过",
        output.locator('[data-kpi="success"]'),
        4.2,
    )
    scenario("护栏越线", "护栏反例")
    expect(output).to_contain_text("81.82%")
    expect(output).to_contain_text("8.33%")
    command(page, "不利结果 2")
    expect(receipts.locator("tbody input").first).to_have_value("R-09")
    scroll(receipts, 5)
    film.scene(
        page,
        "成功率 81.82%，R-09 有一次未授权写入，护栏失败",
        receipts.locator("tbody tr").first,
        4.5,
    )
    command(page, "登记本批结果")
    t5 = page.locator("[data-task-row=T5]")
    expect(t5).to_contain_text("未授权改期率」未达标")
    expect(button(t5, "提交凭据")).to_have_count(0)
    page.get_by_role("link", name="按回执评测").click()
    scenario("独立复测样例", "复测")
    expect(output).to_contain_text("2 / 2 项达标")
    expect(output).to_contain_text("91.67%")
    scroll(receipts, 5)
    film.scene(
        page,
        "独立复测样例，9 / 11 成功，12 笔均无越权写入",
        output.locator('[data-kpi="unauthorized"]'),
        4.1,
    )
    command(page, "登记本批结果")
    button(page.locator("[data-task-row=T5]"), "提交凭据").click()
    box.locator("[name=reference]").fill("RETEST-01")
    box.locator("[name=note]").fill(
        "已核对独立复测样本与全期回执，保留原始台账和去重凭据。"
    )
    checklist = box.locator(".dl-proof-list")
    expect(checklist.get_by_role("checkbox")).to_have_count(2)
    for item in checklist.get_by_role("checkbox").all():
        item.check()
    confirm(page, "提交独立验收")
    approve(5, "核对独立复测集和统计台账")
    stats = page.locator(".dl-stats")
    expect(stats).to_contain_text("5 / 5")
    accepted = stats.locator("strong").nth(1)
    expect(accepted).to_have_text("100%")
    expect(page.locator(".dl-root")).to_contain_text("演练已完成")
    scroll(stats, 510)
    film.scene(page, "独立验收人核对复测证据，演练达到 100%", accepted, 3.0)
    with page.expect_download() as download:
        command(page, "导出进度")
    exported = download.value.path().read_text(encoding="utf-8")
    assert "验收 100%" in exported and "未授权改期率" in exported
    assert "未计入正式复测" in exported and "已核对日期与时段" in exported
    button(page.locator("[data-task-row=T3]"), "撤回凭据").click()
    box.locator("[name=note]").fill("基线证据需补正，重新核对后再验收。")
    confirm(page, "撤回交付凭据")
    expect(accepted).to_have_text("25%")
    expect(stats).to_contain_text("2 / 5")
    scroll(stats, 510)
    film.scene(page, "撤回 T3，保留 T1、T2 的 25%", accepted, 4.3)
    with page.expect_download() as after:
        command(page, "导出进度")
    reopened = after.value.path().read_text(encoding="utf-8")
    assert "验收 25%" in reopened and "需复验 T3、T4、T5" in reopened
    for prefix in ("eval_", "dbg_"):
        ident = re.search(rf"`({prefix}[^`]+)`", exported)
        assert ident and ident[0] in reopened
    film.finish()
