"""Black-box smoke test of two real FDG processes on a disposable local workspace."""

from contextlib import contextmanager
import os
from pathlib import Path
import secrets
import signal
import socket
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

import httpx

ROOT = Path(__file__).resolve().parents[1]
OPT = "/api/optimization"


class Failed(Exception):
    """Only fixed, secret-free messages are suitable for console output."""


def check(condition, message):
    if not condition:
        raise Failed(message)


@contextmanager
def service(folder):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    base = f"http://127.0.0.1:{port}"
    env = {k: v for k, v in os.environ.items() if not k.startswith("FDG_")}
    env.update(
        FDG_DATA_DIR=str(folder),
        FDG_FRONTEND="native",
        FDG_PORT=str(port),
        PYTHONDONTWRITEBYTECODE="1",
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "fdg"],
        cwd=ROOT,
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        with httpx.Client(base_url=base, trust_env=False, timeout=2) as probe:
            until = time.monotonic() + 25
            while time.monotonic() < until:
                check(process.poll() is None, "FDG 启动失败或进程提前退出")
                try:
                    status = probe.get("/api/health")
                    if (
                        status.status_code == 200
                        and "optimization" in status.json()["modules"]
                    ):
                        break
                except httpx.TransportError:
                    pass
                time.sleep(0.1)
            else:
                raise Failed("等待 FDG 健康检查超时")
            check("/assets/app.js" in probe.get("/").text, "没有载入原生入口")
            check(process.poll() is None, "FDG 进程已退出")
        yield base
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
            raise Failed("FDG 无法按时退出，已强制清理进程") from None


def call(client, path, data=None, expected=200):
    response = client.get(path) if data is None else client.post(path, json=data)
    check(
        response.status_code == expected,
        f"{path} 预期 HTTP {expected}，收到 {response.status_code}",
    )
    if expected == 200:
        return response.json()


@contextmanager
def login(base, folder, account, tenant="jc"):
    path = folder / "initial-accounts.txt"
    check(
        path.is_file() and path.stat().st_mode & 0o077 == 0,
        "初始账号文件不存在或权限过宽",
    )
    passwords = [
        row[2]
        for line in path.read_text(encoding="utf-8").splitlines()
        if len(row := line.split("\t")) == 3 and row[0] == account
    ]
    check(len(passwords) == 1 and passwords[0], "缺少唯一的初始账号")
    with httpx.Client(
        base_url=base, trust_env=False, timeout=15, follow_redirects=False
    ) as client:
        session = call(
            client,
            "/api/login",
            {"username": account, "password": passwords.pop(), "tenant": tenant},
        )
        identity = session["user"]
        check(
            identity["role"] == account and identity["tenant"] == tenant,
            "身份或租户不符",
        )
        check(identity["mode"] == ("full" if tenant == "jc" else "io"), "接入模式不符")
        client.headers.update({"X-CSRF-Token": session["csrf"], "X-Tenant": tenant})
        yield client


def action(client, run, command, *, expected=200, **options):
    return call(
        client,
        OPT + "/" + run["id"] + "/" + command,
        {"version": run["version"], **options},
        expected,
    )


def experiment(base, folder, payload):
    with login(base, folder, "fde") as fde, login(base, folder, "approver") as approver:
        first = call(fde, OPT + "/automated-runs", payload)
        path = OPT + "/" + first["id"]
        check(
            (first.get("automation") or {}).get("status") == "queued",
            "后台迭代未入队，请核对计划目标和交接状态",
        )
        check(first["environment"] == "local-isolated", "不允许操作其他目标")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            run = call(fde, path)
            if run["automation"]["status"] not in ("queued", "running"):
                break
            time.sleep(0.15)
        else:
            raise Failed("自动迭代未按时结束")
        check(
            run["state"] == "approval" and run["automation"]["status"] == "completed",
            "未停在独立审批",
        )
        events = [
            item["action"] for item in run["history"] if item["actor"] == "system"
        ]
        check(
            events.count("auto_step") == 2 and events.count("auto_gate") == 1,
            "后台搜索或验收次数不符",
        )
        check(run["gate"]["passed"] and run["gate"]["total"] == 200, "独立验收未通过")
        check(run["winner"]["allow"] == ["CONFIRMED"], "优胜规则错误")
        check(
            not run["target"]["owner_run"] and run["target"]["pct"] == 0,
            "审批前已占用目标",
        )
        action(fde, run, "approve", expected=403)
        action(fde, run, "stage", expected=409)
        review = call(approver, path)
        check(
            "snapshot" not in review and review["plan_digest"] == run["plan_digest"],
            "审批范围异常",
        )
        approved = action(approver, review, "approve", note="已核实本地隔离计划")
        check(
            approved["approved_by"] != approved["created_by"], "审批与发起身份没有分离"
        )
        action(approver, approved, "stage", expected=403)
        print("通过　两轮自动搜索、一次独立验收、审批前拦截与独立审批")
        staged = action(fde, approved, "stage")
        check(
            staged["state"] == "staged" and staged["target"]["pct"] == 0,
            "暂存阶段不应分流",
        )
        active = action(fde, staged, "verify")
        target = active["target"]
        check(
            active["state"] == "running"
            and target["pct"] == payload["plan"]["pct"]
            and target["candidate_digest"] == run["winner"]["digest"],
            "实际分流版本或比例不符",
        )
        observed = action(fde, active, "feed", count=2000)
        stats = observed["metrics"]
        check(
            sum(group["total"] for group in stats.values()) == 2000,
            "隔离请求统计不完整",
        )
        check(
            stats["treatment"]["false_claims"] == 0
            and stats["control"]["false_claims"] > 0,
            "对照组和候选组结果不符",
        )
        rows = call(fde, path + "/observations?arm=treatment")["items"]
        check(
            rows
            and all(row["policy_digest"] == target["candidate_digest"] for row in rows),
            "观测未命中审批版本",
        )
        restored = action(fde, observed, "stop", note="本地演练结束，恢复基线")
        receipt, target = restored["restore"], restored["target"]
        check(
            restored["state"] == "restored"
            and restored["outcome"] == "interrupted"
            and not restored.get("proposal")
            and receipt["verified"]
            and target["pct"] == 0
            and not target["owner_run"]
            and not target["candidate_digest"]
            and receipt["digest"]
            == target["baseline_digest"]
            == first["baseline_digest"]
            and receipt["operation_id"] == staged["stage"]["operation_id"],
            "恢复回执或基线摘要未核实",
        )
        action(fde, active, "feed", expected=409, count=1)
        print("通过　零流量暂存、核验放量、2,000 条隔离请求、人工止流和恢复核实")
        return restored


def after_restart(base, folder, payload, restored):
    path = OPT + "/" + restored["id"]
    with login(base, folder, "fde") as fde:
        saved = call(fde, path)
        fields = (
            "id",
            "version",
            "state",
            "plan_digest",
            "approval",
            "automation",
            "metrics",
            "history",
            "restore",
            "target",
        )
        check(
            all(saved[k] == restored[k] for k in fields),
            "重启后审批、版本、观测或恢复记录发生变化",
        )
        repeated = call(fde, OPT + "/automated-runs", payload)
        check(
            repeated["id"] == saved["id"] and repeated["version"] == saved["version"],
            "重试创建了新任务",
        )
        check(
            call(fde, OPT)["summary"] == {"runs": 1, "active": 0, "waiting": 0},
            "重启后存在重复或活跃任务",
        )
        print("通过　新进程重新登录、历史与回执持久化、同操作号重试无重复任务")
    with login(base, folder, "fde", "hl") as limited:
        call(limited, path, expected=404)
        action(limited, restored, "stage", expected=404)
        call(limited, OPT + "/automated-runs", payload, expected=403)
        handoff = call(limited, OPT, {})
        check(
            handoff["state"] == "handoff"
            and handoff["evidence_requests"]
            and not any(s["status"] for s in handoff["snapshot"]),
            "仅输入输出租户未按缺证交接",
        )
        action(limited, handoff, "automate", expected=403)
        action(limited, handoff, "stage", expected=409)
        scoped = call(limited, OPT)
        check(
            scoped["summary"] == {"runs": 1, "active": 0, "waiting": 0}
            and scoped["target"]["pct"] == 0
            and not scoped["target"]["owner_run"],
            "受限租户发生越权分流",
        )
        print("通过　跨租户访问被拒绝，只读租户可交接缺证，无法启动迭代或暂存")


def main():
    payload = {
        "operation": secrets.token_hex(16),
        "plan": {
            "name": "本地生命周期验收",
            "objective": "reply.success.condition",
            "pct": 10,
        },
        "auto_gate": True,
    }
    with TemporaryDirectory(prefix="fdg-smoke-") as temp:
        folder = Path(temp)
        with service(folder) as base:
            restored = experiment(base, folder, payload)
        with service(folder) as base:
            after_restart(base, folder, payload, restored)
    check(not folder.exists(), "未完成临时目录清理")
    print("通过　两个服务进程均已退出，临时账号和数据库已删除")


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, signal.default_int_handler)
    try:
        main()
    except Failed as exc:
        sys.exit(f"失败　{exc}")
    except KeyboardInterrupt:
        sys.exit("验收已中断")
    except Exception as exc:
        sys.exit(f"失败　{type(exc).__name__}，未输出会话或凭据内容")
