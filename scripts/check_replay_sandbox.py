"""Assert the host can create an isolated replay environment before any suite runs.

The verification contract treats every passed run as evidence for the replay
and voice suites too. Their worker installs an OS policy before reading input
(sandbox_init on macOS, seccomp on Linux). Inside another sandbox the nested
policy installation is refused, and any untouched replay case then fails with
the real-task wording, which costs a full-suite rerun to attribute.

This probe runs through the production call path (`fdg.replay_sandbox.trial_batch`)
with one minimal legal batch, so a green verdict means the worker really
started, installed its policy and returned a well-formed index. The verdict is
written to `--out` (or stdout) and the exit code follows the verdict, making
the step a single-point, early gate of `make verify`.
"""

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fdg.replay_sandbox import SandboxError, trial_batch  # noqa: E402

# Empty intent labels keep the index legible; only delivery slideware is excluded.
PROBE_RULES = [
    {"intent": "改期", "keywords": ["改期"]},
    {"intent": "投诉", "keywords": ["投诉"]},
]
PROBE_CALL = {
    "id": "replay-sandbox-probe",
    "duration_ms": 1000,
    "segments": [
        {"speaker": "agent", "start_ms": 0, "end_ms": 200, "text": "您好，请问需要什么帮助？"},
        {"speaker": "customer", "start_ms": 500, "end_ms": 900, "text": "我想改期，换个时间再来。"},
    ],
}

UNAVAILABLE_HINT = (
    "当前环境无法建立受限回放进程（宿主沙箱内不允许再安装 seatbelt/seccomp，"
    "或用例未经本子进程而失败）。请在本机裸终端运行 make verify 完成完整验收；"
    "宿主受限环境中 replay 与语音回放类用例的通过结论无效。"
)


def probe_replay():
    """Return (available: bool, detail: dict). Never raise to the caller."""
    try:
        result = trial_batch(PROBE_RULES, [PROBE_CALL])
    except SandboxError as error:
        available = str(error) != "本机无法建立受限回放环境，任务已停止。"
        return available, {
            "available": available,
            "failure": str(error),
            "hint": "" if available else UNAVAILABLE_HINT,
        }
    except Exception as error:
        return False, {
            "available": False,
            "failure": f"{type(error).__name__}: {error}",
            "hint": UNAVAILABLE_HINT,
        }
    index = result[0]
    ok = (
        index["id"] == PROBE_CALL["id"]
        and index["turns"]
        and len(index["turns"]) == len(index["predictions"])
    )
    if not ok:
        return False, {
            "available": False,
            "failure": "回放索引内容不符合探测预期",
            "hint": UNAVAILABLE_HINT,
        }
    return True, {"available": True, "failure": "", "hint": ""}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Write the verdict as JSON here.")
    args = parser.parse_args()
    available, detail = probe_replay()
    payload = json.dumps(detail, ensure_ascii=False, indent=2)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(payload + "\n", encoding="utf8")
    else:
        print(payload)
    print(detail["failure"] or ("受限回放环境可用" if available else "受限回放环境不可用"))
    return 0 if available else 1


if __name__ == "__main__":
    sys.exit(main())