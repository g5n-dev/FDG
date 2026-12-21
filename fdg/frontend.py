"""Serve the compiled Next.js shell on the API origin, with a narrow script CSP."""

from base64 import b64encode
from functools import lru_cache
from hashlib import sha256
from html.parser import HTMLParser
import os
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse, FileResponse
from fastapi.staticfiles import StaticFiles

from .core import ROOT

EXPORT = (
    ROOT
    / "frontend"
    / ("out-verify" if os.environ.get("FDG_VERIFY_BUILD") == "1" else "out")
)
POLICY = (
    "default-src 'self'; script-src 'self'{hashes}; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data:; media-src 'self' blob:; frame-ancestors 'none'; object-src 'none'; "
    "base-uri 'none'; form-action 'self'; connect-src 'self'"
)


class _ScriptHashes(HTMLParser):
    """Trust only inline bootstrap scripts in our own build artifact."""

    def __init__(self):
        super().__init__()
        self.hashes = set()
        self.inline = False

    def handle_starttag(self, tag, attrs):
        self.inline = tag == "script" and "src" not in dict(attrs)

    def handle_endtag(self, tag):
        self.inline = False

    def handle_data(self, data):
        if self.inline:
            value = b64encode(sha256(data.encode()).digest()).decode("ascii")
            self.hashes.add(f" 'sha256-{value}'")


@lru_cache(maxsize=2)
def _document(path: Path, modified_ns: int):
    html = path.read_text(encoding="utf-8")
    parser = _ScriptHashes()
    parser.feed(html)
    parser.close()
    return html, POLICY.format(hashes="".join(sorted(parser.hashes)))


def mount_ui(app: FastAPI):
    mode = os.environ.get("FDG_FRONTEND", "").lower()
    static = EXPORT / "_next" / "static"
    mounted = static.is_dir()

    @app.get("/", include_in_schema=False)
    def index():
        path = EXPORT / "index.html"
        if mode == "next" and (not mounted or not path.is_file()):
            return HTMLResponse(
                '<html lang="zh-CN"><meta charset="utf-8"><title>FDG</title>'
                "<h1>工作台构建未就绪</h1><p>请执行 make build 后重启服务。</p></html>",
                status_code=503,
            )
        if mode == "native" or not mounted or not path.is_file():
            # An API-only checkout can still open the previous offline interface.
            return FileResponse(ROOT / "web" / "index.html")
        html, csp = _document(path, path.stat().st_mtime_ns)
        return HTMLResponse(html, headers={"Content-Security-Policy": csp})

    app.mount("/assets", StaticFiles(directory=ROOT / "web"), name="assets")
    if not mounted:
        return
    app.mount(
        "/_next/static",
        StaticFiles(directory=static),
        name="next-static",
    )
