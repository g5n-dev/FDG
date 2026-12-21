"""One command for Next HMR and a loopback-only FastAPI reloader."""

from http.client import HTTPConnection, HTTPException
import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
HOST = "127.0.0.1"
API_START_TIMEOUT = 30


def check_ports():
    ports = []
    for name, default in (("FDG_PORT", "8417"), ("PORT", "3000")):
        raw = os.getenv(name, default)
        if not (raw.isascii() and raw.isdecimal() and 1 <= int(raw) <= 65535):
            raise ValueError(f"{name} 端口需要填写 1 到 65535 之间的整数。")
        port = int(raw)
        if port in ports:
            raise ValueError(
                "开发页面和 API 端口不能相同，请分别设置 PORT 和 FDG_PORT。"
            )
        with socket.socket() as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind((HOST, port))
            except OSError as error:
                raise ValueError(
                    f"端口 {port} 不可用，请检查占用情况或更改 {name}。"
                ) from error
        ports.append(port)
    return ports[0]


def api_ready(process, port):
    # The reload supervisor stays alive even when the application failed to start.
    deadline = time.monotonic() + API_START_TIMEOUT
    while process.poll() is None and time.monotonic() < deadline:
        connection = HTTPConnection(HOST, port, timeout=0.5)
        try:
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            if response.status == 200:
                body = json.loads(response.read(65536))
                if isinstance(body, dict) and body.get("status") == "ok":
                    return True
        except (OSError, HTTPException, ValueError):
            pass
        finally:
            connection.close()
        time.sleep(0.15)
    return False


def main():
    try:
        port = check_ports()
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    folder = os.getenv("FDG_DATA_DIR", str(ROOT / "var"))
    if not folder.strip() or (Path(folder).exists() and not Path(folder).is_dir()):
        print("数据目录不可用，请检查 FDG_DATA_DIR 后重试。", file=sys.stderr)
        return 2
    commands = [
        [
            sys.executable,
            "-m",
            "uvicorn",
            "fdg.main:app",
            "--host",
            HOST,
            "--port",
            str(port),
            "--no-proxy-headers",
            "--no-access-log",
            "--reload",
            "--reload-dir",
            "fdg",
        ],
        ["node", "scripts/dev.mjs"],
    ]
    processes = []
    try:
        processes.append(subprocess.Popen(commands[0], cwd=ROOT))
        if not api_ready(processes[0], port):
            print(
                "API 未就绪，未启动开发页面。请核对服务日志、数据目录和端口后重试。",
                file=sys.stderr,
            )
            return 1
        processes.append(subprocess.Popen(commands[1], cwd=ROOT / "frontend"))
        while True:
            for proc in processes:
                if proc.poll() is not None:
                    return proc.returncode or 1
            time.sleep(0.4)
    except KeyboardInterrupt:
        return 0
    finally:
        for proc in processes:
            if proc.poll() is None:
                proc.terminate()
        for proc in processes:
            try:
                proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


if __name__ == "__main__":
    os.umask(0o077)
    sys.exit(main())
