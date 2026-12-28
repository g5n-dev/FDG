"""Single-process, loopback-only launcher used by make start."""

import os
import socket
import sys
from pathlib import Path

import uvicorn

HOST = "127.0.0.1"


class LocalServer(uvicorn.Server):
    def __init__(self, config: uvicorn.Config, data: Path):
        super().__init__(config)
        self.data = data

    async def startup(self, sockets: list[socket.socket] | None = None) -> None:
        await super().startup(sockets=sockets)
        if self.started:
            accounts = self.data / "initial-accounts.txt"
            hint = (
                f"　首次启动的本地初始账号见 {accounts}" if accounts.is_file() else ""
            )
            print(f"FDG · http://{HOST}:{self.config.port}{hint}", flush=True)


def main() -> int:
    os.umask(0o077)
    # Invalid workspaces and occupied ports should fail before importing the
    # API, initializing password handling, or touching any business data.
    folder = os.environ.get(
        "FDG_DATA_DIR", str(Path(__file__).resolve().parents[1] / "var")
    )
    data = Path(folder)
    if not folder.strip() or (data.exists() and not data.is_dir()):
        print("数据目录不可用，请检查 FDG_DATA_DIR 后重试。", file=sys.stderr)
        return 2
    raw = os.environ.get("FDG_PORT", "8417").lstrip("0")
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 5 and int(raw) <= 65535):
        print("FDG_PORT 端口需要填写 1 到 65535 之间的整数。", file=sys.stderr)
        return 2
    port = int(raw)
    # Hold this exact socket across application startup. A probe followed by
    # reopening the port could start database migrations and jobs in a losing process.
    # asyncio enables TCP_NODELAY on accepted sockets only when the listener
    # identifies itself as TCP. Protocol 0 can leave small responses buffered.
    with socket.socket(
        socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP
    ) as listener:
        if os.name != "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
            listener.listen()
        except OSError:
            print(
                f"端口 {port} 不可用，请检查占用情况或更改 FDG_PORT。", file=sys.stderr
            )
            return 2
        config = uvicorn.Config(
            "fdg.main:app",
            host=HOST,
            port=port,
            workers=1,
            access_log=False,
            proxy_headers=False,
        )
        server = LocalServer(config, data)
        try:
            server.run(sockets=[listener])
        except KeyboardInterrupt:
            pass
        return 0 if server.started else 3


if __name__ == "__main__":
    sys.exit(main())
