"""Benchmark voice reports via an authenticated temporary loopback HTTP server."""

import argparse
import asyncio
import json
import sqlite3
import statistics
import sys
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fdg.main import create_app
from fdg.voice_calls import ingest
from fdg.voice_labels import Edit, save_labels
from scripts.benchmark import client_for, percentile

ROOT = Path(__file__).resolve().parents[1]
PROJECTS = "/api/voice/projects"
COHORT = 1000
CONCURRENCY = 4


def seed(app, user, project):
    """Fixed ten-call groups with independent receipts, transfer events and QA labels."""
    with app.state.connect(write=True) as db:
        for n in range(COHORT):
            kind = n % 10
            delay = 2000 if kind in (1, 2) else 500
            segments = [
                {
                    "speaker": "customer",
                    "start_ms": 0,
                    "end_ms": 1000,
                    "text": "查询配送进度",
                },
                {
                    "speaker": "agent",
                    "start_ms": 1000 + delay,
                    "end_ms": 4000,
                    "text": "正在核实配送状态。",
                },
            ]
            raw = ingest(
                db,
                user,
                {
                    "project_id": project,
                    "contract_version": 1,
                    "external_id": f"bench-{n:04}",
                    "title": "合成配送咨询",
                    "started_at": f"2026-06-01T09:{n // 60:02}:{n % 60:02}+08:00",
                    "duration_ms": 4000,
                    "segments": segments,
                    "resolved": None if kind == 0 else kind != 1,
                    "transferred": kind in (1, 2),
                    "receipt": f"synthetic-{n}" if kind else "",
                },
            )
            if n % 5 == 0:
                # Deliberately disagree with 20 of 200 machine predictions.
                annotated = [s | {"turn": 1} for s in segments]
                annotated[0]["intent"] = "其他咨询" if n % 50 == 0 else "进度查询"
                edit = Edit(
                    previous=0, operation=f"bench-label-{n}", segments=annotated
                )
                save_labels(raw["id"], edit, u=user, db=db)


def verify(suffix, data):
    if suffix == "/intents":
        score = data["score"]
        actual = {
            k: score[k] for k in ("total", "known", "detected", "correct", "accuracy")
        }
        expected = {
            "total": 1000,
            "known": 200,
            "detected": 200,
            "correct": 180,
            "accuracy": 90,
        }
    elif suffix == "/calls?scope=risk":
        page = data["items"]
        actual = {
            "total": data["total"],
            "page_size": len(page),
            "risk_rows": sum(
                row["risks"] > 0 and row["response_ms"] == 2000 for row in page
            ),
        }
        expected = {"total": 200, "page_size": 25, "risk_rows": 25}
    else:
        report = data["report"]
        metrics = {m["key"]: m for m in [report["north_star"], *report["guards"]]}
        actual = {
            "total": report["total"],
            "verdict": report["verdict"],
            "autonomous_known": metrics["autonomous_rate"]["known"],
            "autonomous_numerator": metrics["autonomous_rate"]["numerator"],
            "transfer_known": metrics["transfer_rate"]["known"],
            "transfer_numerator": metrics["transfer_rate"]["numerator"],
            "response_p95_ms": metrics["response_p95_ms"]["value"],
            "silence_p95_ms": metrics["silence_p95_ms"]["value"],
        }
        expected = {
            "total": 1000,
            "verdict": "fail",
            "autonomous_known": 900,
            "autonomous_numerator": 700,
            "transfer_known": 1000,
            "transfer_numerator": 200,
            "response_p95_ms": 2000,
            "silence_p95_ms": 2000,
        }
    if actual != expected:
        raise RuntimeError(f"报表与合成数据不符 {suffix} {actual} != {expected}")
    return actual


async def profile(client, base, suffix, requests):
    warm = await asyncio.gather(
        *(client.get(base + suffix) for _ in range(CONCURRENCY))
    )
    for response in warm:
        response.raise_for_status()
        checks = verify(suffix, response.json())
    timings = []
    validated = 0
    jobs = iter(range(requests))

    async def worker():
        nonlocal validated
        for _ in jobs:
            start = perf_counter()
            response = await client.get(base + suffix)
            timings.append(1000 * (perf_counter() - start))
            if response.status_code != 200:
                continue
            verify(suffix, response.json())
            validated += 1

    started = perf_counter()
    await asyncio.gather(*(worker() for _ in range(CONCURRENCY)))
    elapsed = perf_counter() - started
    if len(timings) != requests:
        raise RuntimeError("未完成全部请求")
    return {
        "endpoint": PROJECTS + "/{project_id}/contracts/1" + suffix,
        "checks": checks,
        "validated_responses": validated,
        "errors": len(timings) - validated,
        "rps": round(requests / elapsed, 2),
        "median_ms": round(statistics.median(timings), 2),
        "p95_ms": round(percentile(timings, 95), 2),
        "p99_ms": round(percentile(timings, 99), 2),
        "max_ms": round(max(timings), 2),
    }


async def benchmark(app, requests):
    async with client_for(app, "http") as client:
        login = await client.post(
            "/api/login",
            json={"username": "fde", "password": "Fdg-test-2026!", "tenant": "jc"},
        )
        login.raise_for_status()
        client.headers.update({"X-Tenant": "jc", "X-CSRF-Token": login.json()["csrf"]})
        contract = await client.post(
            PROJECTS,
            json={
                "name": "合成压测",
                "contract_no": "voice-bench",
                "operation": "voice-bench",
                "clause": "按可判通话核算自主解决率及服务质量护栏。",
                "start_date": "2026-01-01",
                "end_date": "2026-12-31",
                "north_star": {"key": "autonomous_rate", "threshold": 80},
                "guards": [
                    {"key": key, "threshold": threshold}
                    for key, threshold in (
                        ("transfer_rate", 20),
                        ("response_p95_ms", 1500),
                        ("silence_p95_ms", 3000),
                    )
                ],
                "min_calls": 30,
                "min_coverage": 80,
            },
        )
        contract.raise_for_status()
        pid = contract.json()["project_id"]
        await asyncio.to_thread(seed, app, login.json()["user"], pid)
        base = f"{PROJECTS}/{pid}/contracts/1"
        results = [
            await profile(client, base, suffix, requests)
            for suffix in ("", "/calls?scope=risk", "/intents")
        ]
    return {
        "utc": datetime.now(UTC).isoformat(),
        "driver": "httpx-Uvicorn-loopback",
        "sqlite": sqlite3.sqlite_version,
        "synthetic_calls": COHORT,
        "turns_per_call": 1,
        "concurrency": CONCURRENCY,
        "warmup_per_endpoint": CONCURRENCY,
        "requests_per_endpoint": requests,
        "percentile": "nearest_rank",
        "results": results,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--requests", type=int, default=60, help="每个接口的计时请求数")
    parser.add_argument(
        "--out", type=Path, default=ROOT / "artifacts/voice/benchmark.json"
    )
    args = parser.parse_args()
    if args.requests < CONCURRENCY:
        parser.error("每个接口的请求数不能少于并发数")
    with TemporaryDirectory(prefix="fdg-voice-bench-") as td:
        result = asyncio.run(
            benchmark(
                create_app(Path(td) / "synthetic.sqlite3", testing=True), args.requests
            )
        )
    output = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    args.out.parent.mkdir(exist_ok=True, parents=True)
    args.out.write_text(output, encoding="utf-8")
    print(output, end="")
    if any(row["errors"] for row in result["results"]):
        raise SystemExit(1)


if __name__ == "__main__":
    main()
