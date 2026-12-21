"""V03 的 Next.js 浏览器复核。使用当前本地构建、临时应用和合成数据。"""

import json
import re
import sys
from urllib.parse import quote

sys.dont_write_bytecode = True

from probe_experience import isolated, loopback, sync_playwright, expect  # noqa: E402
from probe_voice_depth import (  # noqa: E402
    ROOT,
    call,
    client_for,
    confirm,
    groups,
    node,
    ok,
    one_step,
    path,
    project,
    publish_rule,
    speech,
)

OUT = ROOT / "artifacts" / "intent-depth"
NAME = "预约改期"


def capture(page, stage):
    button = page.get_by_role("button", name="查看意图 " + NAME, exact=True)
    expect(button).to_be_visible()
    page.get_by_label("搜索意图").fill(NAME)
    expect(page.get_by_role("button", name="查看意图 ")).to_have_count(1)
    summary = page.get_by_text(re.compile(r"^\d+ 个意图待处理$")).inner_text()
    label = button.inner_text().splitlines()
    retest = page.get_by_role("heading", name="新增通话复测").count()
    page.evaluate("document.fonts.ready")
    page.screenshot(path=OUT / f"voice-ui-{stage}-all.png", full_page=True)
    pending = page.get_by_role("button", name="待处理", exact=True)
    pending.click()
    expect(pending).to_have_attribute("aria-pressed", "true")
    no_match = page.get_by_text("没有匹配的意图", exact=True)
    expect(button.or_(no_match)).to_be_visible()
    page.mouse.move(20, 10)
    page.screenshot(
        path=OUT / f"voice-ui-{stage}-pending.png",
        full_page=True,
        animations="disabled",
    )
    return {
        "summary": summary,
        "active_filter": page.get_by_role("group", name="筛选意图进度")
        .locator('[aria-pressed="true"]')
        .get_attribute("aria-label"),
        "all_row": label,
        "retest_panels": retest,
        "in_pending": button.is_visible(),
        "empty_filter": no_match.is_visible(),
    }


def run():
    OUT.mkdir(exist_ok=True, parents=True)
    with (
        isolated() as app,
        loopback(app) as origin,
        client_for(app) as c,
        sync_playwright() as pw,
    ):
        doc = project(c, name="预约改期复测 · 合成样本")
        one_step(c, doc, NAME, node("transfer", "handoff"), trigger="confirmed")
        rules = ok(c.get(path(doc) + "/intents"))["rules"]
        for i in (1, 2):
            row = call(
                c,
                doc,
                f"move-{i}",
                i == 1,
                title="预约时间调整",
                started_at=f"2026-05-{10 + i}T08:00:00+08:00",
                receipt=f"MOVE-{i}",
                segments=[
                    speech(0, 1700, f"原预约能调整到周{'四' if i == 1 else '五'}吗？"),
                    speech(
                        1800, 4500, "已办理。" if i == 1 else "当前无法办理。", "agent"
                    ),
                ],
            )
            confirm(c, row, NAME)
            if i == 1:
                next(r for r in rules if r["intent"] == NAME)["keywords"].append(
                    "调整到"
                )
                publish_rule(c, doc, rules)
        browser = pw.chromium.launch(headless=True)
        try:
            page = browser.new_page(
                locale="zh-CN", viewport={"width": 1512, "height": 1000}
            )
            page.set_default_timeout(12000)
            page.goto(origin)
            page.get_by_label("账号", exact=True).fill("fde")
            page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
            page.get_by_role("button", name="登录").click()
            page.locator(".wb-view").wait_for()
            page.goto(origin + f"/#voice/{doc['project_id']}/1/progress/" + quote(NAME))
            expect(page.get_by_text("规则 v1 · 2 通", exact=False)).to_be_visible()
            before = capture(page, "before")
            before["api_status"] = groups(c, doc)[NAME]["status"]
            next(r for r in rules if r["intent"] == "保修咨询")["keywords"].append(
                "保固期限"
            )
            trial = publish_rule(c, doc, rules, previous=1)
            page.reload()
            expect(page.get_by_text("规则 v2 · 2 通", exact=False)).to_be_visible()
            after = capture(page, "after")
            after["api_status"] = groups(c, doc)[NAME]["status"]
            return {
                "scope": "V03 · Chromium + Next.js · 江城合成样本，临时库回环地址，真实浏览器点击待处理筛选。",
                "observed": before["in_pending"]
                and after["empty_filter"]
                and not after["in_pending"]
                and trial["changed"] == 0,
                "search": NAME,
                "before": before,
                "only_change": "保修咨询新增关键词「保固期限」",
                "trial": trial,
                "after": after,
                "contract_verdict_after": ok(c.get(path(doc)))["report"]["verdict"],
            }
        finally:
            browser.close()


if __name__ == "__main__":
    print(json.dumps(run(), ensure_ascii=False, indent=2))
