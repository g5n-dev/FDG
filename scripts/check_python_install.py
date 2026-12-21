"""Verify the locked wheel payloads in this checkout without importing the app."""

from base64 import urlsafe_b64encode
import csv
import hashlib
from importlib import metadata
from io import StringIO
import os
from pathlib import Path
import stat
import sys


def check_wheel(name, version):
    package = metadata.distribution(name)
    if package.version != version:
        raise ValueError(f"{name} 应安装 {version}，当前为 {package.version}")
    # Distribution.files may silently filter out the very files we need to detect.
    record = package.read_text("RECORD")
    if not record or not record.strip():
        raise ValueError(f"{name} 缺少安装清单 RECORD")
    prefix = Path(sys.prefix)
    for relative, checksum, size in csv.reader(StringIO(record), strict=True):
        if relative.endswith((".pyc", ".pyo")):
            continue
        path = Path(os.path.abspath(package.locate_file(relative)))
        if not path.is_relative_to(prefix):
            raise ValueError(f"{name} 安装路径不在虚拟环境内")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or (size and info.st_size != int(size)):
            raise ValueError(f"{name} 文件不完整 {relative}")
        # A restored file may have the right version, size and timestamps.
        # RECORD itself and some installer-generated files have no checksum.
        if checksum:
            algorithm, _, expected = checksum.partition("=")
            with path.open("rb") as stream:
                digest = hashlib.file_digest(stream, algorithm)
            if not digest.digest_size or (
                urlsafe_b64encode(digest.digest()).rstrip(b"=").decode("ascii")
                != expected
            ):
                raise ValueError(f"{name} 文件摘要不符 {relative}")
        if path.parent == prefix / "bin" and not os.access(path, os.X_OK):
            raise ValueError(f"{name} 命令不可执行 {relative}")


def check_lock():
    for line in Path("requirements-dev.lock").read_text(encoding="utf-8").splitlines():
        requirement = line.partition("#")[0].strip()
        if not requirement:
            continue
        if Path(sys.prefix).resolve() != Path(".venv").resolve():
            raise ValueError("请在当前项目的 .venv 中检查 Python 安装")
        pin, _, marker = requirement.partition(";")
        if marker:
            from packaging.markers import Marker

            if not Marker(marker.strip()).evaluate():
                continue
        name, version = pin.strip().split("==")
        check_wheel(name, version)


if __name__ == "__main__":
    try:
        check_lock()
    except (ImportError, ValueError, OSError, csv.Error) as exc:
        sys.exit(f"Python 依赖未就绪，{exc}")
