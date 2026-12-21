"""Profile authenticated replay reads and real single-use sandbox batches on a disposable DB."""

import argparse
import asyncio
import json
import math
import os
import platform
import sqlite3
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg import replay_engine
from fdg.core import ROOT
from fdg.main import create_app
from fdg.voice_calls import ingest
from fdg.voice_labels import Edit, save_labels
from scripts.benchmark import client_for, percentile


def checked(response):
    response.raise_for_status()
    return response.json()


def seed(app, user, pid, calls):
    """Replicate the six built-in service scenarios without duplicating audio."""
    with app.state.connect(write=True) as db:
        templates = db.execute(
            """SELECT id,title,started_at,duration_ms,segments,resolved,transferred,receipt
            FROM voice_calls WHERE project_id=? ORDER BY external_id""",
            (pid,),
        ).fetchall()
        if len(templates) != 6:
            raise RuntimeError("智能客服演示样本数量变化")
        for i in range(6, calls):
            row = dict(templates[i % 6])
            row.pop("id")
            row.update(
                project_id=pid,
                contract_version=1,
                external_id=f"BENCH-{i:06}",
                segments=json.loads(row["segments"]),
            )
            for key in ("resolved", "transferred"):
                if row[key] is not None:
                    row[key] = bool(row[key])
            ingest(db, user, row)
        # One known example makes the small history jobs real and lets the
        # candidate swap produce a measurable regression on the full cohort.
        parts = [dict(p, turn=1) for p in json.loads(templates[-1]["segments"])]
        parts[0]["intent"] = "进度查询"
        save_labels(
            templates[-1]["id"],
            Edit(previous=0, operation="bench-label-01", segments=parts),
            u=user,
            db=db,
        )


def stats(values):
    return {
        "median_ms": round(statistics.median(values), 2),
        "p95_ms": round(percentile(values, 95), 2),
        "max_ms": round(max(values), 2),
    }


async def profile(client, base, suffix, expected, count, parallel):
    async def read():
        start = perf_counter()
        response = await client.get(base + suffix)
        latency = (perf_counter() - start) * 1000
        data = checked(response)
        actual = len(data["tasks"]) if "tasks" in data else data["total"]
        if actual != expected or (
            "selected" in data
            and (len(data["selected"]) != 3 or not data["changed_total"])
        ):
            raise RuntimeError(f"回放数据校验失败 {suffix}")
        return latency, len(response.content)

    await asyncio.gather(*(read() for _ in range(parallel)))
    jobs = iter(range(count))

    async def worker():
        return [await read() for _ in jobs]

    start = perf_counter()
    results = await asyncio.gather(*(worker() for _ in range(parallel)))
    elapsed = perf_counter() - start
    rows = [row for group in results for row in group]
    if len(rows) != count:
        raise RuntimeError("未完整计时")
    return {
        **stats([row[0] for row in rows]),
        "rps": round(count / elapsed, 2),
        "bytes": rows[0][1],
        "validated_responses": count,
        "expected_total": expected,
    }


async def run_job(app, client, base, serial, calls, size, candidate):
    plan = {
        "name": "合成智能客服回放",
        "operation": f"benchmark-{serial:04}",
        "batch_size": size,
        "checks": ["timing", "intent"] if candidate else ["intent"],
        "scope": "all" if candidate else "labeled",
        "candidate": candidate,
    }
    start = perf_counter()
    job = checked(await client.post(base, json=plan))
    freeze = (perf_counter() - start) * 1000
    selected = calls if candidate else 1
    batches = math.ceil(selected / size) * len(plan["checks"])
    start = perf_counter()
    timings = []
    # No ASGI lifespan or other workers. Drive the same production queue
    # without the idle loop's sleep, checking each completed stage.
    for _ in range(batches + 2):
        before = perf_counter()
        if not replay_engine.run_once(app.state.connect):
            break
        timings.append(1000 * (perf_counter() - before))
    elapsed = perf_counter() - start
    detail = checked(await client.get(base + "/" + job["id"] + "?limit=1"))
    task = detail["task"]
    if (
        task["status"] != "completed"
        or detail["total"] != selected
        or len(timings) != batches + 2
    ):
        raise RuntimeError(task["error"] or "沙盒未完成预期阶段")
    summary = task["summary"]
    if candidate and (summary["turns"] != calls * 7 // 6 or summary["regressed"] != 1):
        raise RuntimeError("多轮样本或候选评测结果不符")
    return job["id"], {
        "batch_size": size,
        "calls": selected,
        "turns": summary["turns"],
        "sandbox_batches": batches,
        "freeze_ms": round(freeze, 2),
        "processing_seconds": round(elapsed, 3),
        "calls_per_second": round(selected / elapsed, 2),
        "turns_per_second": round(summary["turns"] / elapsed, 2),
        "batch_including_db": stats(timings[:batches]),
        "score_report_ms": round(sum(timings[batches:]), 2),
    }


async def measure(app, args):
    async with client_for(app, "asgi") as client:
        login = checked(
            await client.post(
                "/api/login",
                json={"username": "fde", "tenant": "jc", "password": "Fdg-test-2026!"},
            )
        )
        client.headers.update({"X-Tenant": "jc", "X-CSRF-Token": login["csrf"]})
        pid = checked(await client.post("/api/voice/projects/demo", json={}))[
            "project_id"
        ]
        seed(app, login["user"], pid, args.calls)
        root = f"/api/voice/projects/{pid}/contracts/1"
        rules = checked(await client.get(root + "/intents"))["rules"]
        rules[4], rules[5] = rules[5], rules[4]
        base = root + "/replays"
        runs, reads = [], {}
        for n in range(1, args.jobs + 1):
            full = n in (1, args.jobs)
            ident, run = await run_job(
                app,
                client,
                base,
                n,
                args.calls,
                10 if n == 1 else 25,
                rules if full else None,
            )
            if not full:
                continue
            runs.append(run)
            print(
                f"已完成 {n} 个任务，整批回放 {run['calls_per_second']} 通/秒",
                flush=True,
            )
            reads[str(n)] = {}
            for name, suffix, total in [
                ("list", "?limit=15", n),
                ("lineage", "/tree", n),
                ("detail", f"/{ident}?limit=20", args.calls),
                ("conversation_tree", f"/{ident}/tree?limit=12", args.calls),
            ]:
                reads[str(n)][name] = await profile(
                    client, base, suffix, total, args.requests, args.concurrency
                )
        with app.state.connect() as db:
            pinned = db.execute("SELECT count(*) FROM replay_members").fetchone()[0]
            done = db.execute(
                "SELECT count(*) FROM replay_jobs WHERE status='completed'"
            ).fetchone()[0]
        if pinned != args.calls * args.jobs or done != args.jobs:
            raise RuntimeError("快照或任务总量不符")
    return {
        "utc": datetime.now(UTC).isoformat(),
        "platform": platform.platform(),
        "python": platform.python_version(),
        "sqlite": sqlite3.sqlite_version,
        "transport": "httpx.ASGITransport (authenticated, no network)",
        "driver": "replay_engine.run_once, single consumer, real OS sandbox, excludes scheduler sleep",
        "synthetic_calls": args.calls,
        "history_jobs": args.jobs,
        "pinned_members": pinned,
        "job_mix": "Two full timing+intent candidate evaluations, remaining jobs replay one labeled call each",
        "sandbox_batches_total": sum(x["sandbox_batches"] for x in runs)
        + args.jobs
        - 2,
        "concurrency": args.concurrency,
        "requests_per_endpoint": args.requests,
        "warmup": args.concurrency,
        "percentile": "nearest_rank",
        "runs": runs,
        "reads_by_completed_jobs": reads,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--calls", type=int, default=300)
    parser.add_argument("--jobs", type=int, default=20)
    parser.add_argument("--requests", type=int, default=20)
    parser.add_argument("--concurrency", type=int, default=4)
    parser.add_argument(
        "--out", type=Path, default=ROOT / "artifacts/replay/benchmark.json"
    )
    args = parser.parse_args()
    if (
        args.calls < 6
        or args.calls % 6
        or not 2 <= args.jobs <= 200
        or not 1 <= args.concurrency <= args.requests
    ):
        parser.error("通话数须为 6 的正整数倍，任务数限 2–200，并发数应为 1 至请求数")
    start = perf_counter()
    with TemporaryDirectory(prefix="fdg-replay-bench-") as temp:
        os.environ["FDG_DATA_DIR"] = temp
        os.environ.pop("FDG_REPLAY_CHANNELS_FILE", None)
        app = create_app(Path(temp) / "bench.sqlite3", testing=True)
        app.state.prepare()
        result = asyncio.run(measure(app, args))
    result["elapsed_seconds"] = round(perf_counter() - start, 2)
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(output, encoding="utf-8")
    print(output, end="")


if __name__ == "__main__":
    main()
