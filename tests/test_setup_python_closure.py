"""Exercise Make's Python cache with a local wheel, no package index or user cache."""

import base64
import hashlib
import os
from zipfile import ZipFile

import pytest

from tests import test_setup_revision_closure

checkout = test_setup_revision_closure.checkout


def wheel(work):
    info = "fdg_setup_fixture-1.0.0.dist-info/"
    entries = {
        "fdg_setup_fixture/__init__.py": b'def main():\n    print("fixture-ready")\n',
        "fdg_setup_fixture/detail.py": b"answer = 42\n",
        info
        + "METADATA": b"Metadata-Version: 2.1\nName: fdg-setup-fixture\nVersion: 1.0.0\n",
        info
        + "WHEEL": b"Wheel-Version: 1.0\nRoot-Is-Purelib: true\nTag: py3-none-any\n",
        info
        + "entry_points.txt": b"[console_scripts]\nfdg-demo = fdg_setup_fixture:main\n",
    }
    path = work / "fdg_setup_fixture-1.0.0-py3-none-any.whl"
    with ZipFile(path, "w") as archive:
        records = []
        for name, data in entries.items():
            archive.writestr(name, data)
            digest = base64.urlsafe_b64encode(hashlib.sha256(data).digest()).rstrip(
                b"="
            )
            records.append(f"{name},sha256={digest.decode()},{len(data)}\n")
        archive.writestr(info + "RECORD", "".join(records) + info + "RECORD,,\n")
    (work / "requirements-dev.lock").write_text("fdg-setup-fixture==1.0.0\n")
    return path


@pytest.fixture
def installed(checkout):
    work, tools, run = checkout
    wheel(work)
    stamp = work / ".venv/.fdg-ready"
    command = work / ".venv/bin/fdg-demo"

    def setup(success=True):
        return run(
            "make",
            ".venv/.fdg-ready",
            "UV_FIND_LINKS=.",
            "PIP_FIND_LINKS=.",
            "UV_NO_INDEX=1",
            "UV_LINK_MODE=copy",
            success=success,
        )

    setup()
    assert stamp.is_file() and run(str(command)).stdout.strip() == "fixture-ready"
    (site,) = (work / ".venv/lib").glob("python*/site-packages")
    detail = site / "fdg_setup_fixture/detail.py"
    assert detail.is_file()
    return stamp, command, detail, tools, setup, run


def check_hot(stamp, command, detail, setup, run):
    before = stamp.stat().st_mtime_ns
    assert detail.exists() and os.access(command, os.X_OK)
    assert run(str(command)).stdout.strip() == "fixture-ready"
    setup()
    assert stamp.stat().st_mtime_ns == before


@pytest.mark.parametrize("fault", ["module", "command", "mode"])
def test_setup_reinstalls_missing_python_payload_with_intact_metadata(installed, fault):
    stamp, command, detail, _, setup, run = installed
    check_hot(stamp, command, detail, setup, run)
    if fault == "mode":
        command.chmod(0o644)
    else:
        (detail if fault == "module" else command).unlink()
    assert stamp.is_file()
    setup()
    assert detail.is_file(), "cache hit left the installed module missing"
    assert command.is_file() and os.access(command, os.X_OK), "missing console command"
    check_hot(stamp, command, detail, setup, run)


def restore_other_content(detail):
    original = detail.stat()
    detail.write_bytes(b"answer = 24\n")
    os.utime(detail, ns=(original.st_atime_ns, original.st_mtime_ns))
    assert detail.stat().st_size == original.st_size


def test_setup_repairs_same_size_python_restore_before_reusing_stamp(installed):
    stamp, command, detail, _, setup, run = installed
    check_hot(stamp, command, detail, setup, run)
    restore_other_content(detail)
    assert stamp.is_file()
    setup()
    assert detail.read_bytes() == b"answer = 42\n"
    check_hot(stamp, command, detail, setup, run)


@pytest.mark.parametrize("fault", ["missing", "same-size"])
def test_setup_rechecks_python_after_installer_success_before_certifying(
    installed, fault
):
    stamp, command, detail, tools, setup, run = installed
    installer = tools / "uv"
    installer.write_text("#!/bin/sh\necho invoked >> attempts\nexit 0\n")
    installer.chmod(0o755)
    if fault == "missing":
        detail.unlink()
    else:
        restore_other_content(detail)
    result = setup(success=False)
    assert not stamp.exists()
    if fault == "missing":
        assert not detail.exists()
    else:
        assert detail.read_bytes() == b"answer = 24\n"
    assert "detail.py" in result.stderr
    assert (stamp.parent.parent / "attempts").read_text().splitlines() == ["invoked"]
    installer.unlink()
    setup()
    assert detail.read_bytes() == b"answer = 42\n"
    check_hot(stamp, command, detail, setup, run)
