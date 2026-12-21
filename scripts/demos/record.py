"""Record the README from isolated browser tests. No network service or account required."""

import base64
import os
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
    with page.expect_response("**/plans/save") as saved:
        film.tap(page.locator('[data-opt="save"]'))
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
