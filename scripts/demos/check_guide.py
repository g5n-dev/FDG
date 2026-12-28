"""Check the offline handbook, including keyboard navigation and reduced motion."""

import re
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

GUIDE = Path("artifacts/open-source/FDG-Guide.html").resolve().as_uri()


def check_reader(browser, width):
    page = browser.new_page(
        viewport={"width": width, "height": 975},
        reduced_motion="reduce" if width == 390 else "no-preference",
        offline=True,
    )
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.set_default_timeout(5000)
    page.goto(GUIDE)
    expect(page.locator("article figure")).to_have_count(5)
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
        "docs/voice-agent-assessments",
        "manual/site-scan",
        "manual/open-debug",
    } <= set(pages)
    for name in pages:
        page.evaluate('(name)=>{history.replaceState(null,"","#"+name);change()}', name)
        if name in ("home", "README.en"):
            images = page.locator("article img")
            embedded, count, distinct = images.evaluate_all("""async images => {
              await Promise.all(images.map(image => image.decode()))
              const screenshots = images.filter(image => !image.closest('figure')
                && image.src.startsWith('data:image/png;base64,'))
              const fits = images.every(image => image.src.startsWith("data:image/")
                && image.width > 0 && image.width <= image.closest("article").clientWidth + 1)
              return [fits, screenshots.length, new Set(screenshots.map(image => image.src)).size]
            }""")
            assert count == distinct == 4, f"{name} 应有 4 张不同的工作台截图"
            assert embedded, f"{name} 的图片未内嵌或超宽"
        if not page.evaluate("document.documentElement.scrollWidth <= innerWidth + 1"):
            errors.append(f"页面超宽 {name}")
        if name in ("docs/architecture", "docs/runtime"):
            expect(page.locator(".chart svg")).to_have_count(2)
    assert not errors, errors
    print(
        f"离线验证通过 · {width}px · {len(pages)} 篇 · 中英文各 4 张截图 · 5 组演示 · 32 种项目与权限组合 · 搜索与文内跳转"
    )
    page.close()


if __name__ == "__main__":
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        for width in (1440, 390):
            check_reader(browser, width)
        browser.close()
