"""Check the offline handbook, including keyboard navigation and reduced motion."""

import json
import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

GUIDE = Path("artifacts/open-source/FDG-Guide.html").resolve().as_uri()


def check_delivery(page):
    spec = json.loads(Path("examples/delivery.json").read_text(encoding="utf-8"))[
        "definition"
    ]
    baseline = next(t for t in spec["tasks"] if t["id"] == "T3")
    plan, modules = [
        json.loads(src)
        for src in page.locator("article code.language-json").all_text_contents()
    ]
    assert plan == dict(
        format="fdg.delivery/v1",
        definition={
            key: spec[key]
            for key in ("project", "start", "end", "north_star", "guards")
        },
    )
    assert modules == baseline["modules"]
    trial = page.locator("#trial")
    next_step = trial.locator("[data-next]")
    result = trial.locator(".checks")
    inputs = trial.locator("input")
    expect(result).to_contain_text("83.33%")
    expect(next_step).to_be_disabled()
    expect(result.locator('[data-state="unknown"]')).to_have_count(1)
    inputs.first.fill("0")
    expect(next_step).to_be_disabled()
    expect(result.locator('[data-state="invalid"]')).to_have_count(2)
    trial.locator("[data-reset]").click()
    for i, count in enumerate(["1000000", "899999", "800000", "1000000"]):
        inputs.nth(i).fill(count)
    expect(result).to_contain_text("89.9999% < 90%")
    expect(next_step).to_be_disabled()
    trial.locator('[data-scenario="1"]').click()
    expect(result).to_contain_text("81.82%")
    expect(result).to_contain_text("8.33%")
    expect(result.locator('[data-state="fail"]')).to_have_count(1)
    expect(next_step).to_be_disabled()
    trial.locator('[data-scenario="2"]').click()
    expect(result).to_contain_text("91.67%")
    expect(result.locator('[data-state="pass"]')).to_have_count(2)
    inputs.nth(2).fill("8")
    expect(next_step).to_be_disabled()
    inputs.nth(2).fill("9")
    next_step.click()
    inputs.nth(3).fill("11")
    expect(next_step).to_be_disabled()
    expect(trial.locator("[data-count]")).to_contain_text("4 / 5")
    inputs.nth(3).fill("12")
    inputs.nth(4).fill("1")
    expect(next_step).to_be_disabled()
    inputs.nth(4).fill("0")
    for weight, submitted in [(60, 5), (100, 5), (25, 2)]:
        next_step.click()
        expect(trial.locator("[data-weight]")).to_contain_text(f"{weight}%")
        expect(trial.locator("[data-count]")).to_contain_text(f"{submitted} / 5")
    expect(next_step).to_be_disabled()
    expect(inputs.first).to_be_disabled()
    trial.locator("[data-reset]").click()
    expect(inputs.first).to_be_enabled()
    expect(inputs.first).to_have_value("12")
    expect(trial.locator("[data-weight]")).to_contain_text("60%")
    assert trial.evaluate("el => el.scrollWidth <= el.clientWidth + 1")
    for name in ("delivery.json", "outcomes.json"):
        with page.expect_download() as download:
            page.locator(f'article a[download="{name}"]').first.click()
        assert json.loads(
            download.value.path().read_text(encoding="utf-8")
        ) == json.loads((Path("examples") / name).read_text(encoding="utf-8"))


def check_reader(browser, width):
    page = browser.new_page(
        viewport={"width": width, "height": 975},
        reduced_motion="reduce" if width == 390 else "no-preference",
        offline=True,
    )
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(5000)
    page.goto(GUIDE, timeout=30000)
    expect(page.locator("article figure")).to_have_count(6)
    page.evaluate("async () => Promise.all([...document.images].map(i => i.decode()))")
    for figure in page.locator("figure").all():
        # The README keeps secondary recordings behind an accessible disclosure.
        group = figure.locator("xpath=ancestor::details[1]")
        if group.count() and not group.evaluate("node => node.open"):
            group.locator("summary").click()
        expect(figure).to_be_visible()
        if width == 1440:
            figure.get_by_role("button", name="分步查看").click()
        expect(figure.locator("b")).to_contain_text("步骤 1")
        figure.locator("button.next").click()
        expect(figure.locator("b")).to_contain_text("步骤 2")
        figure.locator("button.prev").click()
        expect(figure.locator("b")).to_contain_text("步骤 1")
        if figure.get_attribute("data-kind") == "delivery":
            for step in range(2, 15):
                figure.locator("button.next").click()
                expect(figure.locator("b")).to_contain_text(f"步骤 {step} / 14")
                figure.locator("img").evaluate("image => image.decode()")
            expect(figure.locator("button.next")).to_be_disabled()
        figure.get_by_role("button", name="播放 GIF").click()
        expect(figure.locator("img")).to_have_attribute(
            "src", re.compile(r"^data:image/gif;")
        )
    page.locator('article a[href="#docs/principles::scope"]').click()
    scope = page.locator("#scope")
    expect(scope).to_be_in_viewport()
    # Check all four project profiles and all combinations of the three grants.
    checked = scope.evaluate("""panel => {
      const views = new Set()
      const [trace,result,replay] = panel.querySelectorAll("input")
      for(const choice of panel.querySelectorAll("button")){
        choice.click()
        for(let mask=0;mask<8;mask++){
          ;[trace,result,replay].forEach((option,i)=>{
            if(option.checked !== Boolean(mask & (1<<i))) option.click()
          })
          const [goal,diagnosis,receipt,next]=[...panel.querySelectorAll('dd')].map(node=>node.textContent)
          if(diagnosis.includes('内部步骤不可见')===trace.checked
             ||receipt.includes('缺少外部证据')===result.checked
             ||next.includes('在沙盒中')!==replay.checked
             ||panel.scrollWidth>panel.clientWidth+1) throw Error(choice.textContent+' / '+mask)
          views.add([goal,diagnosis,receipt,next].join('|'))
        }
      }
      return views.size
    }""")
    assert checked == 32
    page.get_by_role("searchbox").fill("A2UI")
    page.get_by_role("searchbox").press("Enter")
    expect(page.locator("h1")).to_contain_text("A2UI")
    page.locator('nav a[href="#docs/project-intro"]').click()
    page.locator('a[href="#docs/demos::demo-workflow"]').click()
    expect(page.locator("#demo-workflow")).to_be_in_viewport()
    pages = page.evaluate("Object.keys(pages)")
    assert {
        "home",
        "README.en",
        "docs/delivery-dsl",
        "docs/voice-agent-assessments",
        "manual/site-scan",
        "manual/open-debug",
    } <= set(pages)
    for name in pages:
        page.evaluate('(name)=>{history.replaceState(null,"","#"+name);change()}', name)
        if name in ("home", "README.en"):
            check_delivery(page)
            mobile = page.locator("article picture img").evaluate_all("""async images => {
              await Promise.all(images.map(image => image.decode()))
              return images.map(i => i.currentSrc.startsWith("data:image/svg+xml;base64,")
                && i.naturalWidth === (matchMedia("(max-width: 640px)").matches ? 640 : 1280))
            }""")
            assert mobile == [True] * 4, f"{name} 应按窗口宽度选择四张内嵌图表"
            page.locator("article details").evaluate_all(
                "items => items.forEach(d => d.open = true)"
            )
            images = page.locator("article img")
            embedded, count, distinct, diagrams = (
                images.evaluate_all("""async images => {
              await Promise.all(images.map(image => image.decode()))
              const screenshots = images.filter(image => !image.closest('figure')
                && image.src.startsWith('data:image/png;base64,'))
              const diagrams = images.filter(image => image.src.startsWith('data:image/svg+xml;base64,'))
              const fits = images.every(image => image.src.startsWith("data:image/")
                && image.naturalWidth > 0 && image.width > 0 && image.width <= image.closest("article").clientWidth + 1)
              return [fits, screenshots.length, new Set(screenshots.map(image => image.src)).size,
                new Set(diagrams.map(image => image.src)).size]
            }""")
            )
            assert count == distinct == 7, f"{name} 应有 7 张不同的工作台截图"
            assert diagrams == 5, f"{name} 应有封面、三张交付图和一张性能图"
            assert embedded, f"{name} 的图片未内嵌或超宽"
        if not page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"):
            errors.append(f"页面超宽 {name}")
        if name in ("docs/architecture", "docs/runtime"):
            expect(page.locator(".chart svg")).to_have_count(2)
    assert not errors, errors
    print(
        f"离线验证通过 · {width}px · {len(pages)} 篇 · 中英文各 1 张封面、4 张图表和 7 张截图 · 6 组演示 · 指标定义与回执下载、护栏与验收试算 · 32 种项目与权限组合 · 搜索与文内跳转"
    )
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (1440, 390):
            check_reader(browser, width)
        browser.close()
