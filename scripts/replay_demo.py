"""Build and verify a fresh, local-only voice sandbox walkthrough."""

import argparse
import json
import os
import shlex
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def check(valid, message):
    if not valid:
        raise RuntimeError(message)


def walkthrough(directory):
    from fdg.main import create_app

    with TestClient(create_app(directory / "fdg.sqlite3")) as client:

        def get(url):
            return client.get(url).raise_for_status().json()

        def post(url, **data):
            return client.post(url, json=data).raise_for_status().json()

        def wait(url, condition):
            until = time.monotonic() + 45
            while time.monotonic() < until:
                item = get(url)
                task = item.get("task", {})
                if task.get("status") == "failed":
                    raise RuntimeError(task["error"])
                if condition(item):
                    return item
                time.sleep(0.15)
            raise RuntimeError(
                "本机任务未在规定时间内结束，请核对沙盒支持和后台执行器。"
            )

        accounts = (directory / "initial-accounts.txt").read_text().splitlines()
        password = next(
            line.split("\t")[-1] for line in accounts if line.startswith("fde\t")
        )
        session = post("/api/login", username="fde", password=password, tenant="jc")
        client.headers.update({"X-Tenant": "jc", "X-CSRF-Token": session["csrf"]})
        try:
            projects = "/api/voice/projects"
            service = post(projects + "/demo")["project_id"]
            qa = post(projects + "/demo/qa")["project_id"]
            base = projects + "/" + service + "/contracts/1"
            tasks = base + "/replays"
            quality = projects + "/" + qa + "/contracts/1/replays"
            check(
                all(c["mode"] == "preview" for c in get(tasks)["channels"]),
                "演示只允许本机预览。",
            )
            metrics = tasks + "/metrics"
            post(
                metrics,
                channel_id=":workbench",
                metric="response_ms",
                op="gt",
                threshold=1500,
            )
            post(
                metrics,
                channel_id=":workbench",
                metric="autonomous_rate",
                op="lt",
                threshold=80,
            )
            sample = next(
                c["id"]
                for c in get(base + "/calls")["items"]
                if c["external_id"] == "DEMO-06"
            )
            labels = "/api/voice/calls/" + sample + "/labels"
            source = get(labels)
            check(source["revision"] == 0, "该演练需要全新样本。")
            parts = source["segments"]
            parts[0]["intent"] = "进度查询"
            post(
                labels,
                previous=0,
                operation="demo-label-01",
                segments=parts,
                tags=["模拟复核"],
                note="合成样本演练。已报修，来电询问工单进度。",
            )
            event = wait(
                metrics,
                lambda v: v["recent"] and v["recent"][0]["status"] == "recorded",
            )["recent"][0]
            check(
                event["metric"] == "response_ms" and event["value"] == 2400,
                "单通指标与预期不符。",
            )
            audit = post(
                quality,
                operation="demo-qa-01",
                name="智能质检 · 多轮响应与意图回归",
                checks=["timing", "intent"],
                auto_optimize=True,
                min_labeled=4,
                channels=["preview-email", "preview-feishu"],
            )
            rules = get(base + "/intents")["rules"]
            order = list(rules)
            order[4], order[5] = order[5], order[4]
            parent = post(
                tasks,
                name="智能客服 · 报修与进度查询的规则对照",
                operation="demo-order-01",
                checks=["intent"],
                candidate=order,
                min_labeled=3,
            )
            parent_path = tasks + "/" + parent["id"]
            first = wait(parent_path, lambda d: d["task"]["status"] == "completed")[
                "task"
            ]
            check(first["summary"]["regressed"] == 1, "父候选未复现退化。")
            child = post(parent_path + "/optimize", operation="demo-branch-01")
            child_path = tasks + "/" + child["id"]
            last = wait(child_path, lambda d: d["task"]["status"] == "completed")[
                "task"
            ]
            check(
                last["summary"]["fixed"] == 1
                and last["summary"]["regressed"] == 0
                and last["verdict"] == "unknown",
                "修复或证据门槛与预期不符。",
            )
            check(
                get(child_path + "/tree")["changes"][0]["effect"] == "fixed",
                "缺少变异证据。",
            )
            check(get(base + "/intents")["rules"] == rules, "生效规则发生变化。")
            qa_view = wait(
                quality + "/" + audit["id"],
                lambda d: (
                    len(d["deliveries"]) == 2
                    and all(r["status"] == "preview" for r in d["deliveries"])
                ),
            )
            report = qa_view["task"]["summary"]
            check(
                (
                    report["calls"],
                    report["turns"],
                    report["risk_calls"],
                    report["known"],
                    report["correct"],
                )
                == (8, 9, 5, 4, 4),
                "质检结果与预期不符。",
            )
            return dict(
                annotation=f"#voice/{service}/1/annotate/{sample}",
                evaluation=f"#voice/{qa}/1/replay/{audit['id']}",
                comparison=f"#voice/{qa}/1/tree/{audit['id']}",
                optimization=f"#voice/{service}/1/tree/{child['id']}",
                reports=[job["report"] for job in [qa_view["task"], first, last]],
                local_events=1,
                preview_deliveries=2,
            )
        finally:
            post("/api/logout")


def main():
    args = argparse.ArgumentParser(
        description="在全新隔离目录生成标注订阅、质检和优化分支演练。默认验证后清理。"
    )
    args.add_argument(
        "--workspace", type=Path, help="保留演示的新目录。已存在时拒绝写入。"
    )
    options = args.parse_args()
    os.umask(0o077)
    for name in ("FDG_REPLAY_CHANNELS_FILE", "FDG_REPLAY_WEBHOOK_HOSTS"):
        os.environ.pop(name, None)
    with TemporaryDirectory(prefix="fdg-replay-example-") as scratch:
        target = (
            Path(scratch) if options.workspace is None else options.workspace.absolute()
        )
        if options.workspace is not None:
            try:
                target.mkdir(mode=0o700, parents=True, exist_ok=False)
            except FileExistsError:
                args.error("演示目录已存在，请指定新目录。未修改原目录。")
        os.environ["FDG_DATA_DIR"] = str(target)
        result = walkthrough(target)
        for report in result["reports"]:
            print(report, "\n")
        print("已验证 1 条站内事件与 2 条通知预览。未外发，未发布规则。")
        if options.workspace:
            (target / "walkthrough.json").write_text(
                json.dumps(result, ensure_ascii=False, indent=2) + "\n"
            )
            print(
                "启动命令  FDG_DATA_DIR="
                + shlex.quote(str(target))
                + ' FDG_PORT=8417 FDG_REPLAY_CHANNELS_FILE="" make start'
            )
            print("演示入口见", target / "walkthrough.json")
        else:
            print("临时演示目录将在退出时清理。")


if __name__ == "__main__":
    main()
