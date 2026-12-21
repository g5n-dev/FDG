"""Two contributors running checks in one checkout must not share test data or receipts."""

import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time

from scripts import verify


def test_verify_steps_start_with_independent_disposable_data(tmp_path, monkeypatch):
    monkeypatch.setattr(verify, "ROOT", tmp_path)
    monkeypatch.setattr(verify, "OUT", tmp_path / "reports")
    parent = tmp_path / "caller"
    monkeypatch.setenv("FDG_DATA_DIR", str(parent))
    script = """
from pathlib import Path
import os,sys
p = Path(os.environ['FDG_DATA_DIR'])
p.mkdir(parents=True, exist_ok=True)
assert p.is_absolute()
print(p, flush=True)
if (p/'leftover').exists():
    sys.exit(79)
(p/'leftover').write_text('synthetic')
sys.exit(int(sys.argv[1]))
"""
    monkeypatch.setattr(
        verify,
        "steps",
        lambda _: [
            (n, [sys.executable, "-c", script, rc])
            for n, rc in (("first", "0"), ("second", "42"))
        ],
    )
    assert verify.verify() == 1
    report = json.loads((verify.OUT / "summary.json").read_text())
    assert [s["code"] for s in report["steps"]] == [0, 42]
    data = [
        Path((verify.OUT / f"{step}.log").read_text().strip())
        for step in ("first", "second")
    ]
    assert data[0] != data[1] and not parent.exists()
    assert not any(p.exists() for p in data)


def test_simultaneous_verify_waits_before_cleaning_an_active_report(tmp_path):
    # Use the real CLI. Replace only the setup tool, without package downloads.
    work = tmp_path / "synthetic-checkout"
    (work / "scripts").mkdir(parents=True)
    shutil.copyfile(verify.__file__, work / "scripts/verify.py")
    make = tmp_path / "make"
    make.write_text("""#!/bin/sh
set -eu
test "$1" = setup
if test "$RUN" = first; then
  echo active > artifacts/verify/backend.xml
  touch ready
  read -r release
  exit 61
fi
touch second-started
exit 62
""")
    make.chmod(0o700)
    out = work / "artifacts/verify"

    def start(name, log):
        env = dict(
            PATH=str(tmp_path) + os.pathsep + os.environ["PATH"],
            HOME=str(tmp_path),
            RUN=name,
            FDG_DATA_DIR=str(tmp_path / name),
        )
        return subprocess.Popen(
            [sys.executable, "-B", "scripts/verify.py", "--prepare", "local"],
            cwd=work,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
            stdin=subprocess.PIPE,
        )

    def wait_for(event):
        deadline = time.monotonic() + 8
        while not event():
            assert time.monotonic() < deadline, "验收进程没有进入指定检查点"
            time.sleep(0.02)

    second_log = tmp_path / "second.log"
    with (tmp_path / "first.log").open("w") as a, second_log.open("w") as b:
        first = start("first", a)
        second = None
        try:
            wait_for((work / "ready").exists)
            initial = (out / "summary.json").read_bytes()
            assert json.loads(initial)["status"] == "running"
            second = start("second", b)
            wait_for(
                lambda: "等待" in second_log.read_text() or second.poll() is not None
            )
            assert not (work / "second-started").exists()
            assert (out / "summary.json").read_bytes() == initial
            assert (out / "backend.xml").read_text().strip() == "active"
            first.communicate(b"go\n", timeout=8)
            second.communicate(timeout=8)
            assert first.returncode == second.returncode == 1
            assert (work / "second-started").exists()
            assert not (out / "backend.xml").exists()
            final = json.loads((out / "summary.json").read_text())
            assert final["status"] == "failed" and final["steps"][0]["code"] == 62
        finally:
            for p in (first, second):
                if p and p.poll() is None:
                    p.kill()
                    p.communicate(timeout=8)


def test_contributor_pytest_examples_never_inherit_delivery_or_data(tmp_path):
    import re

    guide = Path(__file__).resolve().parents[1] / "CONTRIBUTING.md"
    (snippet,) = (
        block
        for block in re.findall(r"```sh\n(.*?)```", guide.read_text(), re.S)
        if "-m pytest" in block
    )
    # Execute the documented shell with synthetic tools, including a first-step failure.
    tools = tmp_path / ".venv/bin"
    tools.mkdir(parents=True)
    for name, body in {
        "python": """if test "$2" = pytest; then
  printf '%s\\n' "$FDG_DATA_DIR" >> attempts
  test -z "$FDG_REPLAY_CHANNELS_FILE" || exit 51
  test "$BREAK" = no || exit 52
fi""",
        "npm": "exit 0",
    }.items():
        tool = tools / name
        tool.write_text("#!/bin/sh\nset -eu\n" + body + "\n")
        tool.chmod(0o700)
    for stop, code in (("no", 0), ("yes", 52)):
        record = tmp_path / "attempts"
        record.unlink(missing_ok=True)
        inherited = tmp_path / "inherited"
        result = subprocess.run(
            ["/bin/sh", "-c", snippet],
            cwd=tmp_path,
            capture_output=True,
            timeout=10,
            env=dict(
                HOME=str(tmp_path),
                TMPDIR=str(tmp_path),
                PATH=str(tools) + os.pathsep + os.environ["PATH"],
                BREAK=stop,
                FDG_DATA_DIR=str(inherited),
                FDG_REPLAY_CHANNELS_FILE="synthetic",
            ),
        )
        assert result.returncode == code
        directories = [Path(s) for s in record.read_text().splitlines()]
        assert len(set(directories)) == len(directories) == (2 if code == 0 else 1)
        assert all(
            d.is_absolute()
            and d.is_relative_to(tmp_path)
            and d != inherited
            and not d.parent.exists()
            for d in directories
        )
