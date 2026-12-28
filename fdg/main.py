"""HTTP application factory. The server never exposes the repository or its credentials."""

import asyncio
import logging
import os
import sqlite3
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from importlib import import_module, util
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Lock
from time import monotonic

from anyio import to_thread
from fastapi import FastAPI, Request, Response, Depends, HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from .frontend import POLICY, mount_ui
from pydantic import BaseModel, Field, ConfigDict
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.datastructures import MutableHeaders

from .core import (
    ROOT,
    ReadPool,
    get_db,
    actor,
    rows,
    digest,
    view_key,
    uid,
    audit,
    connect,
    concurrency_limit,
    hasher,
    verify,
    membership,
    ROLES,
    now,
    init_base,
)
from .seed import seed

log = logging.getLogger("fdg")
INCOMPLETE_WORKSPACE = (
    "工作区不完整，已停止初始化。请保留原目录，核对 FDG_DATA_DIR 和数据库备份。"
    "若需全新演练，请另选空目录。"
)
MODULES = (
    "reviews",
    "capabilities",
    "debug_workspace",
    "optimization",
    "workbench",
    "assistant_api",
    "review_surface",
    "compare_surface",
    "quality",
    "voice",
    "replay_assistant",
    "replay_metrics",
    "replay_tree",
    "voice_replay",
    "replay_protocols",
    "delivery",
)


class _Guards:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        request = Request(scope)
        h = request.headers
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = h.get("origin")
            if origin and origin != f"{request.url.scheme}://{request.url.netloc}":
                return await JSONResponse({"detail": "请求来源与工作台不一致。"}, 403)(
                    scope, receive, send
                )
            size = h.get("content-length", "0")
            if (
                not size.isdecimal()
                or int(size) > 12 * 1024 * 1024
                or "transfer-encoding" in h
            ):
                return await JSONResponse(
                    {"detail": "请使用有明确长度且小于 12 MB 的请求。"}, 413
                )(scope, receive, send)

        async def guarded_send(message):
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                if request.method == "GET" and (
                    view := getattr(request.state, "view_key", None)
                ):
                    headers["X-FDG-View"] = view
                    headers.add_vary_header("Cookie, X-Tenant, Authorization")
                headers.setdefault("Content-Security-Policy", POLICY.format(hashes=""))
                static = request.url.path.startswith("/_next/static/")
                immutable = static and message["status"] in (200, 304)
                headers.update(
                    {
                        "X-Frame-Options": "DENY",
                        "X-Content-Type-Options": "nosniff",
                        "Referrer-Policy": "no-referrer",
                        "Cache-Control": "public, max-age=31536000, immutable"
                        if immutable
                        else "no-store",
                        "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                    }
                )
            await send(message)

        await self.app(scope, receive, guarded_send)


class Login(BaseModel):
    model_config = ConfigDict(extra="forbid")
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=200)
    tenant: str | None = Field(None, max_length=80)


class Password(BaseModel):
    current: str = Field(min_length=1, max_length=200)
    new: str = Field(min_length=12, max_length=160)


class Switch(BaseModel):
    tenant: str = Field(min_length=1, max_length=80)


def snapshot(db, u, csrf):
    allowed = rows(
        db,
        """SELECT t.id,t.name,t.industry,t.mode,m.role FROM tenants t JOIN memberships m ON t.id=m.tenant
                    WHERE m.user_id=? ORDER BY t.created_at,t.id""",
        (u["id"],),
    )
    return dict(
        user=dict(u), tenants=allowed, csrf=csrf, view=view_key(csrf), roles=ROLES
    )


def session(db, resp, u, request):
    sid = uid("sid_")
    csrf = uid("csrf_")
    expiry = (datetime.now(timezone.utc) + timedelta(hours=8)).isoformat()
    db.execute(
        "DELETE FROM sessions WHERE expires<=? OR hash=?",
        (now(), digest(request.cookies.get("fdg", ""))),
    )
    db.execute(
        "INSERT INTO sessions VALUES(?,?,?,?,?,?)",
        (digest(sid), u["id"], u["tenant"], u["role"], csrf, expiry),
    )
    resp.set_cookie(
        "fdg",
        sid,
        httponly=True,
        samesite="strict",
        secure=request.url.scheme == "https",
        max_age=28800,
        path="/",
    )
    return snapshot(db, u, csrf)


def create_app(path=None, testing=False, workers=True):
    folder = (
        Path(path).parent
        if path
        else Path(os.environ.get("FDG_DATA_DIR", ROOT / "var")).resolve()
    )
    file = Path(path) if path else folder / "fdg.sqlite3"
    modules = []
    for name in MODULES:
        if util.find_spec("fdg." + name):
            modules.append(import_module("fdg." + name))

    def prepare():
        # Importing fdg.main creates a default ASGI application. A later
        # launcher may have chosen a different workspace before startup.
        # Fail before mkdir, migrations, secret creation or any worker.
        if path is None:
            configured = os.environ.get("FDG_DATA_DIR", str(ROOT / "var"))
            if not configured.strip() or Path(configured).resolve() != folder:
                raise RuntimeError("FDG_DATA_DIR 已变化或为空，请按当前目录重新启动。")
        if app.state.ready:
            return
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Opening a missing primary can create a fresh database and discard
        # recovery files. Do this check before the first SQLite connection.
        accounts = not testing and os.path.lexists(folder / "initial-accounts.txt")
        if (not file.exists() or file.stat().st_size == 0) and (
            accounts
            or any(
                os.path.lexists(str(file) + ext) for ext in ("-wal", "-shm", "-journal")
            )
        ):
            raise RuntimeError(INCOMPLETE_WORKSPACE)
        # A concurrent first launch writes the account file before committing
        # its tenants. Wait for that transaction before deciding to stop.
        with app.state.connect(write=accounts) as db:
            if accounts and (
                not db.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='tenants'"
                ).fetchone()
                or not db.execute("SELECT 1 FROM tenants LIMIT 1").fetchone()
            ):
                raise RuntimeError(INCOMPLETE_WORKSPACE)
            if "voice" in app.state.modules:
                from .voice_evidence import check_recording_versions

                check_recording_versions(db)
            init_base(db)
            db.execute("BEGIN IMMEDIATE")
            seed(db, folder, testing)
            db.commit()
            for mod in modules:
                if hasattr(mod, "init"):
                    mod.init(db)
        if not testing:
            os.chmod(file, 0o600)
        app.state.ready = True

    def sweep():
        if "optimization" in app.state.modules:
            with app.state.connect(write=True) as db:
                app.state.modules["optimization"].sweep(db)
        if "delivery" in app.state.modules:
            with app.state.connect(write=True) as db:
                app.state.modules["delivery"].reconcile(db)

    async def maintain():
        while True:
            await asyncio.sleep(15)
            try:
                await asyncio.to_thread(sweep)
            except Exception:
                log.exception("实验与交付状态核对失败")

    @asynccontextmanager
    async def lifespan(app):
        prepare()
        readers = ReadPool(file)
        jobs = []
        if workers:
            sweep()
            jobs.append(asyncio.create_task(maintain()))
        if workers and (optimizer := app.state.modules.get("optimization")):
            jobs.append(
                asyncio.create_task(optimizer.automation_worker(app.state.connect))
            )
        if workers and "voice" in app.state.modules:
            from . import replay_engine, voice_assessment_flow_jobs

            jobs.append(
                asyncio.create_task(
                    replay_engine.worker(
                        app.state.connect, voice_assessment_flow_jobs.run_once
                    )
                )
            )
        # The replay queue consumers compete with the scripted run_once and
        # schedule_once drives in core-layer tests the same way the automation
        # worker does: a stolen lease makes drain() return early while the task
        # is still running. Gate them behind the same flag.
        if workers and "voice_replay" in app.state.modules:
            from . import replay_engine

            for step in (
                replay_engine.run_once,
                replay_engine.schedule_once,
                replay_engine.deliver_once,
            ):
                jobs.append(
                    asyncio.create_task(replay_engine.worker(app.state.connect, step))
                )
            if metrics := app.state.modules.get("replay_metrics"):
                jobs.append(
                    asyncio.create_task(
                        replay_engine.worker(app.state.connect, metrics.deliver_once)
                    )
                )
        try:
            yield {"fdg_readers": readers}
        finally:
            readers.close()
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)

    app = FastAPI(
        title="FDG 企业级 FDE 治理工具",
        version="0.4",
        lifespan=lifespan,
        docs_url=None,
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.modules = {m.__name__.split(".")[-1]: m for m in modules}
    app.state.ready = False
    app.state.connect = lambda write=False: connect(file, write)
    app.state.prepare = prepare
    app.state.testing = testing
    app.state.attempts = {}
    app.state.dashboard_totals = OrderedDict()
    app.state.dashboard_totals_lock = Lock()
    app.state.dashboard_requests = {}
    app.state.read_limit = concurrency_limit(
        "FDG_READ_CONCURRENCY", int(os.getenv("FDG_READ_CONCURRENCY", "4"))
    )
    app.state.write_limit = concurrency_limit("fdg_writer", 1)
    # Slow adapters must not exhaust the worker pool needed to read and settle.
    app.state.model_limit = concurrency_limit("fdg_model_calls", 4)
    # Bound Argon2 memory independently from SQLite writers and readers.
    password_budget = concurrency_limit("fdg_password_slots", 4)
    attempts_lock = Lock()
    app.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=["127.0.0.1", "localhost", "testserver"]
        + [
            h.strip()
            for h in os.getenv("FDG_ALLOWED_HOSTS", "").split(",")
            if h.strip()
        ],
    )

    app.add_middleware(_Guards)

    @app.exception_handler(RequestValidationError)
    async def invalid(request: Request, exc: RequestValidationError):
        fields = ", ".join(
            ".".join(map(str, e["loc"][1:]))[:75] for e in exc.errors()[:4]
        )
        return JSONResponse({"detail": "请检查输入格式、取值与必填项。 " + fields}, 422)

    @app.exception_handler(sqlite3.IntegrityError)
    async def conflict(request: Request, exc: sqlite3.IntegrityError):
        return JSONResponse({"detail": "记录已存在或引用不再有效，请刷新后重试。"}, 409)

    @app.exception_handler(sqlite3.OperationalError)
    async def busy(request: Request, exc: sqlite3.OperationalError):
        code = getattr(exc, "sqlite_errorcode", 0) & 0xFF
        if code not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
            raise exc
        return JSONResponse(
            {"detail": "数据库正忙，请稍后重试。"}, 503, headers={"Retry-After": "1"}
        )

    @app.get("/api/health")
    def health(db=Depends(get_db)):
        db.execute("SELECT 1").fetchone()
        return {"status": "ok", "modules": list(app.state.modules)}

    def verify_login(body: Login, request: Request):
        t = monotonic()
        ip = request.client.host if request.client else "unknown"
        rate = app.state.attempts
        with attempts_lock:
            recent = [v for v in rate.get(ip, []) if t - v < 60]
            if len(recent) >= 12:
                raise HTTPException(429, "尝试过于频繁，请稍后再试。")
            rate[ip] = recent + [t]
        with app.state.connect() as db:
            who = db.execute(
                "SELECT id,password_hash FROM users WHERE username=? AND active=1",
                (body.username.strip(),),
            ).fetchone()
            encoded = (
                who["password_hash"]
                if who
                else db.execute("SELECT password_hash FROM users LIMIT 1").fetchone()[0]
            )
        if not verify(encoded, body.password) or not who:
            raise HTTPException(401, "账号或密码不正确。")
        with attempts_lock:
            rate[ip] = [v for v in rate[ip] if v != t]
        return who, body.tenant

    async def authenticate(body: Login, request: Request):
        return await to_thread.run_sync(
            verify_login, body, request, limiter=password_budget()
        )

    @app.post("/api/login")
    def login(
        request: Request,
        response: Response,
        checked=Depends(authenticate),
        db=Depends(get_db),
    ):
        who, tenant = checked
        # Verification ran without a write lock. Recheck credentials under the lock.
        if not db.execute(
            "SELECT 1 FROM users WHERE id=? AND active=1 AND password_hash=?",
            (who["id"], who["password_hash"]),
        ).fetchone():
            raise HTTPException(401, "账号或密码不正确。")
        row = db.execute(
            "SELECT m.tenant FROM memberships m JOIN tenants t ON t.id=m.tenant WHERE m.user_id=? ORDER BY t.created_at,m.tenant LIMIT 1",
            (who["id"],),
        ).fetchone()
        u = membership(db, who["id"], tenant or (row[0] if row else ""))
        if not u:
            raise HTTPException(403, "当前账号没有对应租户授权。")
        u = dict(u, is_agent=False)
        audit(db, u, "session.login", u["id"])
        return session(db, response, u, request)

    @app.get("/api/session")
    def current(request: Request, u=Depends(actor), db=Depends(get_db)):
        return snapshot(
            db,
            u,
            db.execute(
                "SELECT csrf FROM sessions WHERE hash=?",
                (digest(request.cookies["fdg"]),),
            ).fetchone()[0],
        )

    @app.post("/api/switch")
    def switch(
        body: Switch,
        request: Request,
        response: Response,
        u=Depends(actor),
        db=Depends(get_db),
    ):
        m = membership(db, u["id"], body.tenant)
        if not m:
            raise HTTPException(403, "无权进入此工作区。")
        new = dict(m, is_agent=False)
        audit(db, new, "session.switch", new["id"])
        return session(db, response, new, request)

    @app.post("/api/logout")
    def logout(
        request: Request, response: Response, u=Depends(actor), db=Depends(get_db)
    ):
        db.execute(
            "DELETE FROM sessions WHERE hash=?", (digest(request.cookies["fdg"]),)
        )
        audit(db, u, "session.logout", u["id"])
        response.delete_cookie("fdg", path="/")
        return {"ok": True}

    def verify_rotation(body: Password, request: Request):
        with app.state.connect() as db:
            u = actor(request, db)
            old = db.execute(
                "SELECT password_hash FROM users WHERE id=?", (u["id"],)
            ).fetchone()[0]
        if not verify(old, body.current) or body.new == body.current:
            raise HTTPException(400, "当前密码不匹配，或新旧密码相同。")
        return old, hasher.hash(body.new)

    async def password_change(body: Password, request: Request):
        return await to_thread.run_sync(
            verify_rotation, body, request, limiter=password_budget()
        )

    @app.post("/api/password")
    def password(
        request: Request,
        response: Response,
        hashes=Depends(password_change),
        u=Depends(actor),
        db=Depends(get_db),
    ):
        old, new = hashes
        changed = db.execute(
            "UPDATE users SET password_hash=? WHERE id=? AND password_hash=?",
            (new, u["id"], old),
        )
        if not changed.rowcount:
            raise HTTPException(409, "登录凭据已变化，请重新登录。")
        db.execute("DELETE FROM sessions WHERE user_id=?", (u["id"],))
        db.execute("UPDATE delegates SET revoked=1 WHERE user_id=?", (u["id"],))
        audit(db, u, "session.password", u["id"])
        return session(db, response, u, request)

    for mod in modules:
        app.include_router(mod.router)

    mount_ui(app)
    if testing:
        prepare()
    return app


app = create_app()
