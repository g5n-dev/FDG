"""Recheck 16 earlier and 10 new counterexamples on disposable FDG applications.

Exit 1 for reproduced counterexamples, 2 on an inconclusive run, 0 if no
counterexample fired. Absence of a counterexample is not acceptance.
"""

import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
OUT = ROOT / "artifacts" / "intent-depth"
SCRIPTS = {
    "recheck": "check_intent.py",
    "expert": "probe_expert_depth.py",
    "optimization": "probe_optimization_depth.py",
    "voice": "probe_voice_depth.py",
    "voice-ui": "probe_voice_ui_depth.py",
    "feishu": "probe_feishu_depth.py",
}


def collect(label):
    run = subprocess.run(
        [sys.executable, "-B", str(HERE / SCRIPTS[label])],
        cwd=ROOT,
        capture_output=True,
        text=True,
        env={
            k: v
            for k, v in os.environ.items()
            if not k.startswith(("FDG_", "PYTHONOPTIMIZE")) or k == "FDG_VERIFY_BUILD"
        },
        timeout=650 if label == "recheck" else 150,
    )
    if run.returncode != 0 and not (label == "recheck" and run.returncode == 1):
        raise RuntimeError(
            f"{label} 采集失败，退出码 {run.returncode}。请单独运行 {SCRIPTS[label]} 核对前置条件。"
        )
    return json.loads(run.stdout)


def classify(data):
    original, expert, optimization, voice = (
        data[key] for key in ("recheck", "expert", "optimization", "voice")
    )
    ui = data["voice-ui"]
    if set(original["reproduced"] + original["needs_positive_retest"]) != {
        f"A{i:02}" for i in range(1, 17)
    }:
        raise ValueError("原审计编号不完整")
    flags = {
        name: name in original["reproduced"]
        for name in sorted(original["reproduced"] + original["needs_positive_retest"])
    }
    for key in ("E01", "E02", "E03"):
        if not expert[key]["controls_valid"]:
            raise ValueError(f"{key} 的对照失效")
        flags[key] = expert[key]["reproduced"]
    for index, key in enumerate(
        ("roundtrip", "turn_anchor", "experimental_guardrails"), 1
    ):
        flags[f"O{index:02}"] = optimization[key]["reproduced"]
    for key in ("V01", "V02", "V03", "V04"):
        flags[key] = voice[key]["observed"]
    if flags["V03"] != ui["observed"]:
        raise ValueError("V03 的接口与界面信号不一致，请复核取样和构建版本")
    if not data["feishu"]["gold_to_policy"]["controls_valid"]:
        raise ValueError("改变金标的阳性对照失效")
    binding = data["feishu"]["gold_to_policy"]
    flags["A01"] = flags["A01"] or not binding["date_handoff_verified"]
    if not all(isinstance(x, bool) for x in flags.values()):
        raise ValueError("探针缺少明确观察结果")
    return {
        "status": "collected",
        "scope": "合成定向反例。复现数不表示产品失败率。未复现均需正向验收。",
        "reproduced": [k for k, v in flags.items() if v],
        "needs_positive_retest": [k for k, v in flags.items() if not v],
        "date_gold_changed_but_same_policy": binding["same_success_policy"],
        "date_handoff_verified": binding["date_handoff_verified"],
        "feishu": "mock_only",
        "real_messages": 0,
    }


def save(key, result):
    path = OUT / (key + ".json")
    temp = path.with_suffix(".tmp")
    temp.write_text(
        json.dumps(result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temp.replace(path)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    export = "out-verify" if os.getenv("FDG_VERIFY_BUILD") == "1" else "out"
    context = {
        "started_at": datetime.now(timezone.utc).isoformat(),
        "scripts": SCRIPTS,
        "frontend": export,
    }
    save("summary", {**context, "status": "collecting"})
    try:
        if not (ROOT / "frontend" / export / "index.html").exists():
            raise RuntimeError("缺少 Next.js 静态构建，请先按开发手册构建。")
        data = {label: collect(label) for label in SCRIPTS}
        report = classify(data)
        for key, value in data.items():
            save(key, value)
    except (
        RuntimeError,
        OSError,
        ValueError,
        KeyError,
        TypeError,
        subprocess.SubprocessError,
    ) as e:
        report = {"status": "inconclusive", "error": str(e)}
    save("summary", {**context, **report})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if report["status"] == "inconclusive":
        return 2
    return 1 if report["reproduced"] else 0


if __name__ == "__main__":
    sys.exit(main())
