"""Compare the original three reads and one scoped delivery snapshot over HTTP."""

import argparse
import asyncio
import json
import os
import platform
import sqlite3
import statistics
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg import delivery, workbench
from fdg.core import uid
from fdg.delivery_store import person
from fdg.main import create_app
from scripts.benchmark import client_for, logins, percentile

API = "/api/delivery"
URL = API + "/contracts"
SAMPLE = "/api/samples/MC-01/evaluate"
JUDGE = dict(sample_revision=1, gold_version=1, mode="full")


def seed(app, stage, start, stop):
    """Run the business handlers for every edition, outside the timed HTTP reads."""
    with app.state.connect(write=True) as db:
        fde = person(db, "jc", "fde", "fde")
        reviewer = person(db, "jc", "approver", "approver")
        template = delivery.example(fde)["definition"]
        blocks = template["tasks"][2]["modules"]
        checks = next(b["items"] for b in blocks if b["type"] == "checklist")
        target = None

        def act(c, user, action, **fields):
            body = delivery.Action(
                operation=uid(), revision=c["revision"], action=action, **fields
            )
            return delivery.act(c["id"], c["version"], body, user, db)

        for n in range(start, stop):
            definition = dict(template, number=f"PERF-{n:05}")
            body = delivery.Save(operation=uid(), definition=definition)
            c = act(delivery.save(body, fde, db), fde, "activate")
            for i in range(1, stage + 1):
                task = f"T{i}"
                if i == 3:
                    run = workbench.run_eval(
                        "MC-01", workbench.EvaluationRequest(**JUDGE), fde, db
                    )
                    proof = dict(kind="evaluation", reference=run["id"], checks=checks)
                else:
                    proof = dict(kind="document", reference=f"REF-{n}-{task}")
                c = act(
                    c,
                    fde,
                    "submit",
                    task=task,
                    evidence=dict(proof, note="已核对交付凭据"),
                )
                c = act(c, reviewer, "accept", task=task, note="已独立复核")
            if c["progress"]["accepted"] != stage:
                raise RuntimeError("压测契约未通过预期任务")
            if target is None:
                target = f"{URL}/{c['id']}/{c['version']}"
        return target


def stats(times):
    return dict(
        p50_ms=round(statistics.median(times), 3),
        p95_ms=round(percentile(times, 95), 3),
        samples=len(times),
        observations_ms=[round(t, 6) for t in times],
    )


async def compare(client, url, count, runs, view):
    async def directory():
        started = perf_counter()
        index, queue = await asyncio.gather(client.get(API), client.get(API + "/work"))
        if turn:
            times["all_contracts"].append(1000 * (perf_counter() - started))
        sizes["all_contracts"] = len(index.content) + len(queue.content)
        return index, queue, await client.get(url)

    async def workspace():
        return (await client.get(url + "/workspace"),)

    async def first_page():
        return await asyncio.gather(
            client.get(URL), client.get(API + "/work?summary=true")
        )

    times = {"directory": [], "workspace": [], "all_contracts": [], "first_page": []}
    sizes = {}
    methods = [directory, workspace, first_page]
    for turn in range(runs + 1):
        results = {}
        for method in methods:
            start = perf_counter()
            responses = await method()
            elapsed = 1000 * (perf_counter() - start)
            for response in responses:
                response.raise_for_status()
                if response.headers.get("X-FDG-View") != view:
                    raise RuntimeError("契约读取未绑定当前登录会话")
            name = method.__name__
            results[name] = [r.json() for r in responses]
            sizes[name] = sum(len(r.content) for r in responses)
            if turn:
                times[name].append(elapsed)
        methods.reverse()
        index, queue, contract = results["directory"]
        versions = [
            {k: row[k] for k in ("id", "version", "state")}
            for row in index["contracts"]
            if row["id"] == contract["id"]
        ]
        expected = dict(
            contract=contract,
            versions=versions,
            today=index["today"],
            members=index["members"],
            open=queue["open"],
        )
        if len(index["contracts"]) != count or results["workspace"] != [expected]:
            raise RuntimeError("两种路径的契约、版本、成员或待办统计不一致")
        page, summary = results["first_page"]
        if (
            page["contracts"] != index["contracts"][:24]
            or bool(page["next"]) != (count > 24)
            or page["members"] != index["members"]
            or page["today"] != index["today"]
            or summary["open"] != queue["open"]
        ):
            raise RuntimeError("分页读取与完整目录不一致")
    return dict(
        contracts=count,
        **{k: dict(**stats(v), bytes=sizes[k]) for k, v in times.items()},
        p50_speedup=round(
            statistics.median(times["directory"])
            / statistics.median(times["workspace"]),
            2,
        ),
    )


async def preview(client, sessions, runs):
    async def worker(headers):
        times = []
        for _ in range(runs):
            start = perf_counter()
            response = await client.post(
                SAMPLE + "/preview", headers=headers, json=JUDGE
            )
            times.append(1000 * (perf_counter() - start))
            response.raise_for_status()
            body = response.json()
            report = body["report"]
            if not body["draft"] or [
                report[k] for k in ("passed", "known", "total")
            ] != [1, 3, 3]:
                raise RuntimeError("预览结果与冻结基线不符")
        return times

    start = perf_counter()
    batches = await asyncio.gather(*(worker(headers) for headers, _ in sessions))
    seconds = perf_counter() - start
    times = [t for batch in batches for t in batch]
    return dict(**stats(times), users=len(sessions), rps=round(len(times) / seconds, 2))


async def measure(app, args):
    target = seed(app, args.stage, 0, 1)
    async with client_for(app, "http") as client:
        sessions = await logins(app, client, args.concurrency)
        headers, view = sessions[0]
        client.headers.update({**headers, "X-Tenant": "jc"})
        rows = []
        previous = 1
        for count in args.contracts:
            if previous < count:
                seed(app, args.stage, previous, count)
            previous = count
            rows.append(await compare(client, target, count, args.runs, view))
        timings = await preview(client, sessions, args.runs)
        with app.state.connect() as db:
            total = db.execute(
                "SELECT count(*) FROM evaluations WHERE tenant='jc'"
            ).fetchone()[0]
            if total != (previous if args.stage == 3 else 0):
                raise RuntimeError("预览不应写入正式报告")
        return dict(
            driver="httpx-Uvicorn-loopback",
            python=platform.python_version(),
            sqlite=sqlite3.sqlite_version,
            accepted=args.stage,
            paired=rows,
            evaluation_preview=timings,
        )


# Time the interaction in one browser clock. Playwright assertion and driver
# round trips are outside the interval. The second frame is a paint proxy.
CLICK = """async action => {
    const detail = action === 'detail';
    const link = '[data-contracts] article a[href^="#delivery/contract/"]';
    const source = document.querySelector(detail ? link : 'a[href="#delivery/contracts"].btn');
    const ready = detail ? '[data-task-row="T5"]' : link;
    if (!source) throw Error('missing ' + action + ' control');
    return await new Promise((resolve, reject) => {
        let start;
        const timer = setTimeout(() => {
            observer.disconnect();
            reject(Error('timed out waiting for ' + action));
        }, 90000);
        const observer = new MutationObserver(() => {
            if (!document.querySelector(ready)) return;
            observer.disconnect();
            requestAnimationFrame(() => requestAnimationFrame(() => {
                const ms = performance.now() - start;
                clearTimeout(timer);
                const calls = performance.getEntriesByType('resource')
                    .filter(x => x.startTime >= start && x.name.includes('/api/delivery'));
                resolve({
                    ms: +ms.toFixed(2), requests: calls.length,
                    bytes: calls.reduce((total, x) => total + x.decodedBodySize, 0),
                    tasks: document.querySelectorAll('[data-task-row]').length,
                    rows: document.querySelectorAll('[data-contracts] article').length,
                    overflow: document.documentElement.scrollWidth > innerWidth
                });
            }));
        });
        requestAnimationFrame(() => {
            observer.observe(document.body, {childList: true, subtree: true});
            performance.clearResourceTimings();
            start = performance.now();
            source.click();
        });
    });
}"""


async def measure_browser(app, args):
    from playwright.async_api import async_playwright

    count = args.contracts[0]
    seed(app, args.stage, 0, count)
    async with client_for(app, "http") as client, async_playwright() as play:
        if (await client.get("/")).status_code != 200:
            raise RuntimeError("请先构建 Next.js 工作台。")
        browser = await play.chromium.launch()
        errors = []
        results = {}
        try:
            page = await browser.new_page(locale="zh-CN")
            page.on("pageerror", lambda error: errors.append(str(error)))
            url = str(client.base_url).rstrip("/")
            await page.goto(url)
            await page.get_by_label("账号", exact=True).fill("fde")
            await page.get_by_label("密码", exact=True).fill("Fdg-test-2026!")
            await page.get_by_role("button", name="登录").click()
            await page.locator(".wb-view").wait_for()
            await page.goto(url + "/#delivery/contracts")
            await page.locator("[data-contracts] article").first.wait_for()
            for width in (390, 1440):
                await page.set_viewport_size(dict(width=width, height=900))
                events: dict[str, list] = {"detail": [], "list": []}
                for turn in range(args.runs + 1):
                    for action in events:
                        row = await page.evaluate(CLICK, action)
                        if action == "detail":
                            text = await page.locator(".dl-root").inner_text()
                            valid = (
                                row["tasks"] == 5
                                and row["requests"] == 1
                                and f"PERF-{count - 1:05}" in text
                            )
                        else:
                            valid = (
                                row["rows"] == min(count, 24) and row["requests"] == 2
                            )
                        if not valid or row["overflow"] or errors:
                            raise RuntimeError(
                                f"页面复验失败 {width} {action} {row} {errors}"
                            )
                        if turn:
                            events[action].append(row)
                results[width] = {
                    action: dict(**stats([r["ms"] for r in rows]), rounds=rows)
                    for action, rows in events.items()
                }
        finally:
            await browser.close()
        return dict(
            driver="Playwright Chromium " + browser.version,
            contracts=count,
            accepted=args.stage,
            results=results,
        )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--contracts", type=int, nargs="+")
    parser.add_argument("--runs", type=int, default=20)
    parser.add_argument("--stage", type=int, choices=[2, 3], default=3)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--browser", action="store_true", help="用已编译的 Next.js 测量点击到绘制"
    )
    args = parser.parse_args()
    if args.contracts is None:
        args.contracts = [1000] if args.browser else [1, 100, 1000]
    if args.contracts != sorted(set(args.contracts)) or args.contracts[0] < 1:
        parser.error("契约数须为严格递增的正整数")
    if args.runs < 1 or not 1 <= args.concurrency <= 32:
        parser.error("轮次必须为正数，并发用户数应在 1 到 32 之间")
    if args.browser and len(args.contracts) != 1:
        parser.error("浏览器复测每次只指定一个契约规模")
    with TemporaryDirectory(prefix="fdg-delivery-") as tmp:
        if args.browser:
            os.environ["FDG_FRONTEND"] = "next"
        app = create_app(Path(tmp) / "bench.sqlite3", testing=True, workers=False)
        run = measure_browser if args.browser else measure
        print(json.dumps(asyncio.run(run(app, args)), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
