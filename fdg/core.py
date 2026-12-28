"""Server-derived identity, transaction boundaries and tenant-scoped storage."""

import hashlib
import json
import secrets
import sqlite3
from contextlib import asynccontextmanager, closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Any

from anyio import CancelScope, CapacityLimiter
from anyio.lowlevel import RunVar
from fastapi import Depends, HTTPException, Request
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError, InvalidHashError

from .cap_alignment import (
    decode_json,
    digest as snapshot_digest,
    snapshot_quality,
    snapshot_scope,
)

ROOT = Path(__file__).resolve().parents[1]
ROLES = dict(
    admin="租户管理员",
    fde="FDE",
    fde_summary="FDE · 仅汇总",
    expert="独立专家",
    arbiter="仲裁员",
    owner="金标负责人",
    approver="业务审批人",
    auditor="审计员",
)
# This role never inherits general FDE capabilities. New routes are denied until
# explicitly reviewed, including routes that do not call require() themselves.
SUMMARY_ROUTES = frozenset(
    {
        ("GET", "/api/session"),
        ("POST", "/api/switch"),
        ("POST", "/api/logout"),
        ("POST", "/api/password"),
        ("GET", "/api/reviews/summary"),
    }
)
hasher = PasswordHasher(time_cost=2, memory_cost=32768, parallelism=2)


def now():
    return datetime.now(timezone.utc).isoformat()


def uid(prefix=""):
    return prefix + secrets.token_urlsafe(15)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def view_key(csrf: str) -> str:
    """Opaque cache discriminator, never a credential or an authorization check."""
    return digest("fdg-view-v1:" + csrf)[:32]


def dump(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def load(data, default=None):
    try:
        return json.loads(data)
    except (TypeError, ValueError, RecursionError):
        return default


def verify(encoded, password):
    try:
        return hasher.verify(encoded, password)
    except (VerificationError, InvalidHashError):
        return False


def _snapshot_matches(mapping, *target):
    """Check the import-time target fingerprint without querying from a SQLite callback."""
    try:
        original = decode_json(mapping)
    except HTTPException:
        return False
    return (
        isinstance(original, dict)
        and all(isinstance(value, str) for value in target)
        and original.get("target_digest") == snapshot_digest(target)
    )


def _open(path):
    db = sqlite3.connect(
        path, timeout=15, check_same_thread=False, isolation_level=None
    )
    try:
        db.row_factory = sqlite3.Row
        db.create_function(
            "fdg_snapshot_quality", 4, snapshot_quality, deterministic=True
        )
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA busy_timeout=15000")
    except BaseException:
        db.close()
        raise
    return db


@contextmanager
def _snapshot(db, write):
    # Never retain an import, target binding or authorization across transactions.
    scope = lru_cache(maxsize=16)(snapshot_scope)
    matches = lru_cache(maxsize=64)(_snapshot_matches)
    try:
        db.create_function("fdg_snapshot_scope", 2, scope, deterministic=True)
        db.create_function("fdg_snapshot_matches", 7, matches, deterministic=True)
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        yield db
        db.commit()
    except BaseException:
        db.rollback()
        raise
    finally:
        scope.cache_clear()
        matches.cache_clear()


@contextmanager
def connect(path: Path, write=False):
    with closing(_open(path)) as db, _snapshot(db, write):
        yield db


class ReadPool:
    """Reuse SQLite schema pages only on explicitly read-only HTTP paths.

    Owned by one ASGI lifespan. Each checkout is exclusive and starts a new
    transaction. Writers and background workers always use separate handles.
    """

    def __init__(self, path: Path):
        self.path = path
        self.identity = path.stat()
        self.lock = Lock()
        self.idle: list[sqlite3.Connection] = []
        self.closed = False

    @contextmanager
    def read(self):
        # A restored workspace must be reopened, never serve the old inode.
        try:
            current = self.path.stat()
        except OSError:
            current = None
        if not current or (current.st_dev, current.st_ino) != (
            self.identity.st_dev,
            self.identity.st_ino,
        ):
            raise HTTPException(503, "数据文件已变化，请核对工作区并重启服务。")
        with self.lock:
            if self.closed:
                raise HTTPException(503, "工作区已关闭。")
            db = self.idle.pop() if self.idle else None
        if db is None:
            db = _open(self.path)
        try:
            db.execute("PRAGMA query_only=ON")
            with _snapshot(db, False):
                yield db
        except BaseException:
            db.close()
            raise
        with self.lock:
            if not self.closed and len(self.idle) < 4:
                self.idle.append(db)
                return
        db.close()

    def close(self):
        with self.lock:
            self.closed = True
            idle, self.idle = self.idle, []
        for db in idle:
            db.close()


def concurrency_limit(name: str, capacity: int):
    """Create an independent queue for each application and event loop."""
    if capacity < 1:
        raise ValueError(f"{name} 必须是正整数")
    slot = RunVar[CapacityLimiter](name)

    def current() -> CapacityLimiter:
        limiter = slot.get(None)
        if limiter is None:
            limiter = CapacityLimiter(capacity)
            slot.set(limiter)
        return limiter

    return current


async def read_only(request: Request):
    """Allow a lookup with a POST body to use a read transaction."""
    request.state.read_only = True


async def pooled_read(request: Request):
    """Opt in only for handlers without connection-local user state."""
    await read_only(request)
    request.state.reader = getattr(request.state, "fdg_readers", None)


async def transaction_slot(request: Request):
    """Wait outside the worker pool. Keep a write slot available during read bursts."""
    state = request.app.state
    write = request.method not in ("GET", "HEAD", "OPTIONS") and not getattr(
        request.state, "read_only", False
    )
    limit = state.write_limit if write else state.read_limit
    async with limit():
        yield write


@asynccontextmanager
async def suspend_writer(request: Request, db: sqlite3.Connection):
    """Yield the request's writer while waiting outside a transaction."""
    if db.in_transaction:
        raise RuntimeError("请先提交写入事务")
    limit = request.app.state.write_limit()
    limit.release()
    try:
        yield
    finally:
        # transaction_slot must own its token again, even when cancelled.
        with CancelScope(shield=True):
            await limit.acquire()


def _transaction(request: Request, write=Depends(transaction_slot, scope="function")):
    with request_transaction(request, write) as db:
        yield db


@contextmanager
def request_transaction(request: Request, write: bool):
    """Open a request transaction after its read or write slot was acquired."""
    try:
        pool = getattr(request.state, "reader", None) if not write else None
        source = pool.read() if pool else request.app.state.connect(write=write)
        with source as db:
            if not pool and getattr(request.state, "read_only", False):
                db.execute("PRAGMA query_only=ON")
            yield db
    except HTTPException as exc:
        # Denials live outside the rolled-back business transaction. Never log
        # request bodies, raw URLs, invitation tokens, or another tenant's IDs.
        u = getattr(request.state, "actor", None)
        route = getattr(request.scope.get("route"), "path", "")
        if (
            u
            and route.startswith(
                ("/api/agent/", "/api/surfaces/", "/api/reviews/", "/api/samples/")
            )
            and exc.status_code in (403, 404, 409, 410, 422)
        ):
            with request.app.state.connect(write=True) as journal:
                audit(
                    journal,
                    u,
                    "access.denied",
                    u.get("delegate_id", u["id"]),
                    {
                        "route": route,
                        "status": exc.status_code,
                        "reason": getattr(
                            request.state, "denial_code", "access_or_validation"
                        ),
                        "tool": getattr(request.state, "agent_tool", None),
                        "partition": getattr(exc, "partition", None),
                    },
                )
        raise


async def get_db(
    db: sqlite3.Connection = Depends(_transaction, scope="function"),
) -> sqlite3.Connection:
    """Commit or roll back before sending a response, independently of client speed."""
    return db


def audit(db, u, action, resource, detail=None):
    db.execute(
        "INSERT INTO events(tenant,actor,role,action,resource,detail,created_at) VALUES(?,?,?,?,?,?,?)",
        (
            u["tenant"],
            u["id"],
            u["role"],
            action,
            str(resource),
            dump(detail if detail is not None else {}),
            now(),
        ),
    )


def require(u, *roles):
    if u["role"] not in roles:
        raise HTTPException(403, "当前身份没有此操作的授权。")


def sample_dict(row):
    s = dict(row)
    for k in ["tags", "chat", "outputs", "trace", "meta"]:
        if k in s:
            s[k] = load(s[k], {} if k in ("meta", "trace") else [])
    return s


def membership(db, user, tenant):
    return db.execute(
        """SELECT u.id,u.username,u.name,m.role,t.id AS tenant,t.name AS tenant_name,t.mode,t.industry
                       FROM users u JOIN memberships m ON u.id=m.user_id JOIN tenants t ON t.id=m.tenant
                       WHERE u.active=1 AND u.id=? AND t.id=?""",
        (user, tenant),
    ).fetchone()


def actor(request: Request, db: sqlite3.Connection = Depends(get_db)):
    auth = request.headers.get("authorization", "")
    if auth:
        if not auth.startswith("Bearer ") or not request.url.path.startswith(
            "/api/agent/"
        ):
            raise HTTPException(403, "委托密钥仅可用于授权的外部 AI 接口。")
        token = db.execute(
            "SELECT * FROM delegates WHERE hash=? AND revoked=0 AND expires>?",
            (digest(auth[7:]), now()),
        ).fetchone()
        if not token:
            raise HTTPException(401, "委托已失效。")
        m = membership(db, token["user_id"], token["tenant"])
        if not m or m["role"] != "fde":
            raise HTTPException(403, "委托人的授权已改变。")
        u = dict(
            m, is_agent=True, delegate_id=token["id"], scopes=load(token["scopes"], [])
        )
    else:
        key = digest(request.cookies.get("fdg", ""))
        session = db.execute(
            "SELECT * FROM sessions WHERE hash=? AND expires>?", (key, now())
        ).fetchone()
        if not session:
            raise HTTPException(401, "请重新登录。")
        m = membership(db, session["user_id"], session["tenant"])
        if not m or m["role"] != session["role"]:
            raise HTTPException(401, "成员权限已变化，请重新登录。")
        if request.method not in (
            "GET",
            "HEAD",
            "OPTIONS",
        ) and not secrets.compare_digest(
            session["csrf"].encode(), request.headers.get("x-csrf-token", "").encode()
        ):
            raise HTTPException(403, "会话校验失败，请刷新后重试。")
        if (
            request.url.path != "/api/session"
            and request.headers.get("x-tenant") != m["tenant"]
        ):
            raise HTTPException(409, "工作区已变化，请刷新后重新确认。")
        request.state.view_key = view_key(session["csrf"])
        u = dict(m, is_agent=False)
    request.state.actor = u
    if (
        u["role"] == "fde_summary"
        and (request.method, request.url.path) not in SUMMARY_ROUTES
    ):
        request.state.denial_code = "summary_only"
        raise HTTPException(403, "当前身份仅获本租户问卷汇总权限。")
    return u


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS tenants(id TEXT PRIMARY KEY,name TEXT NOT NULL,mode TEXT NOT NULL CHECK(mode IN ('full','io')),industry TEXT NOT NULL,created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT NOT NULL UNIQUE,name TEXT NOT NULL,password_hash TEXT NOT NULL,active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS memberships(tenant TEXT REFERENCES tenants(id),user_id TEXT REFERENCES users(id),role TEXT NOT NULL,PRIMARY KEY(tenant,user_id));
CREATE TABLE IF NOT EXISTS sessions(hash TEXT PRIMARY KEY, user_id TEXT NOT NULL,tenant TEXT NOT NULL,role TEXT NOT NULL,csrf TEXT NOT NULL,expires TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY AUTOINCREMENT,tenant TEXT,actor TEXT,role TEXT,action TEXT,resource TEXT,detail TEXT,created_at TEXT);
CREATE INDEX IF NOT EXISTS event_scope ON events(tenant,id DESC);
CREATE TABLE IF NOT EXISTS delegates(id TEXT PRIMARY KEY,tenant TEXT,user_id TEXT,name TEXT,hash TEXT UNIQUE,scopes TEXT,expires TEXT,revoked INTEGER DEFAULT 0,created_at TEXT);
CREATE TABLE IF NOT EXISTS samples(tenant TEXT REFERENCES tenants(id),id TEXT,title TEXT,turns INTEGER,score REAL,uncertainty REAL,tags TEXT,chat TEXT,outputs TEXT,trace TEXT,meta TEXT,revision INTEGER,created_at TEXT,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS gold(id TEXT PRIMARY KEY,tenant TEXT,sample_id TEXT,revision INTEGER,expectation TEXT,evidence TEXT,source TEXT,created_at TEXT,UNIQUE(tenant,sample_id,revision));
CREATE TABLE IF NOT EXISTS targets(tenant TEXT,id TEXT,name TEXT,kind TEXT,mode TEXT,config TEXT,created_at TEXT,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS target_operations(
    tenant TEXT NOT NULL,actor TEXT NOT NULL,operation_id TEXT NOT NULL,
    target TEXT NOT NULL,binding TEXT NOT NULL,
    PRIMARY KEY(tenant,actor,operation_id)) WITHOUT ROWID;
CREATE TABLE IF NOT EXISTS cases(tenant TEXT,id TEXT, sample_id TEXT, title TEXT,reason TEXT, state TEXT,owner TEXT,version INTEGER,created_at TEXT,updated_at TEXT,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS case_updates(tenant TEXT,case_id TEXT,version INTEGER,actor TEXT,note TEXT,state TEXT,at TEXT,PRIMARY KEY(tenant,case_id,version));
CREATE TABLE IF NOT EXISTS evaluations(id TEXT PRIMARY KEY,tenant TEXT,sample_id TEXT,revision INTEGER,gold_id TEXT,gold_version INTEGER,report TEXT,created_at TEXT,actor TEXT);
CREATE TABLE IF NOT EXISTS surfaces(tenant TEXT,id TEXT, sample_id TEXT,source_revision INTEGER, spec TEXT,actor TEXT,created_at TEXT,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS agent_ops(tenant TEXT,caller TEXT,op TEXT,payload TEXT,result TEXT,PRIMARY KEY(tenant,caller,op));
CREATE TABLE IF NOT EXISTS feedback(tenant TEXT,id TEXT,sample_id TEXT,effort TEXT,comment TEXT,followup INTEGER,created_at TEXT,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS service_links(tenant TEXT,id TEXT,hash TEXT UNIQUE,sample_id TEXT,expires TEXT,revoked INTEGER DEFAULT 0,PRIMARY KEY(tenant,id));
CREATE TABLE IF NOT EXISTS guides(tenant TEXT, user_id TEXT,step TEXT,completed TEXT,updated_at TEXT,PRIMARY KEY(tenant,user_id,step));
CREATE INDEX IF NOT EXISTS membership_user ON memberships(user_id,role,tenant);
CREATE INDEX IF NOT EXISTS session_expiry ON sessions(expires);
CREATE INDEX IF NOT EXISTS session_user ON sessions(user_id,tenant);
CREATE INDEX IF NOT EXISTS event_trend ON events(tenant,created_at);
CREATE INDEX IF NOT EXISTS held_families ON samples(tenant,coalesce(json_extract(meta,'$.family'),id))
    WHERE json_extract(meta,'$.holdout')=1;
CREATE INDEX IF NOT EXISTS sample_rank ON samples(tenant,score DESC,id,
    coalesce(json_extract(meta,'$.family'),id),coalesce(json_extract(meta,'$.status'),'UNKNOWN'),
    coalesce(json_extract(meta,'$.complete'),1));
-- Group a tenant's families for the dashboard scan and index the metadata
-- expressions used by the counters. Access to linked sources is still checked
-- against the live tenant, target and import records on every read.
CREATE INDEX IF NOT EXISTS sample_dashboard ON samples(
    tenant,coalesce(json_extract(meta,'$.family'),id),id,turns,score,
    coalesce(json_extract(meta,'$.status'),'UNKNOWN'),coalesce(json_extract(meta,'$.complete'),1),
    json_type(meta,'$.snapshot_id'),json_type(meta,'$.claim_source'),json_type(meta,'$.target_instance_id'),
    json_extract(meta,'$.snapshot_id'),meta ->> '$.source_mode',meta ->> '$.target_id');
CREATE INDEX IF NOT EXISTS recent_cases ON cases(tenant,updated_at DESC,id);
CREATE INDEX IF NOT EXISTS case_state ON cases(tenant,state);
CREATE INDEX IF NOT EXISTS recent_gold ON gold(tenant,created_at DESC);
CREATE INDEX IF NOT EXISTS eval_history ON evaluations(tenant,sample_id,created_at DESC);
CREATE INDEX IF NOT EXISTS recent_evaluations ON evaluations(tenant,created_at DESC);
CREATE INDEX IF NOT EXISTS recent_feedback ON feedback(tenant,created_at DESC);
CREATE INDEX IF NOT EXISTS service_sample ON service_links(tenant,sample_id);
"""


# Index only the mode bit, never report bodies. Old workspaces can contain
# damaged JSON. It must not prevent startup or grant IO-only access.
IO_REPORT = (
    "CASE WHEN json_valid(report) THEN json_extract(report,'$.mode')='io' ELSE 0 END"
)


def init_base(db):
    db.executescript(SCHEMA)
    db.execute(
        f"CREATE INDEX IF NOT EXISTS eval_scope ON evaluations(tenant,sample_id,{IO_REPORT})"
    )


# Bind the tenant on both sides so SQLite builds the excluded family set once
# per statement. Apply any requested IDs only to the outer query.
VISIBLE_SAMPLES = """tenant=:tenant AND coalesce(json_extract(meta,'$.family'),id) NOT IN
    (SELECT coalesce(json_extract(meta,'$.family'),id) FROM samples
     WHERE tenant=:tenant AND json_extract(meta,'$.holdout')=1)"""


def visible_family_sql(alias):
    """Use the held_families index for a single sample or a linked resource."""
    assert alias in ("samples", "scoped")
    return f"""NOT EXISTS (
        SELECT 1 FROM samples AS hidden WHERE hidden.tenant=:tenant
        AND json_extract(hidden.meta,'$.holdout')=1
        AND coalesce(json_extract(hidden.meta,'$.family'),hidden.id)=
            coalesce(json_extract({alias}.meta,'$.family'),{alias}.id))"""


# Detail tables carry both tenant and sample_id. Filter before counting or
# paginating, including reports saved before a family became a holdout.
VISIBLE_RESOURCE = f"""EXISTS (SELECT 1 FROM samples AS scoped
    WHERE scoped.tenant=:tenant AND scoped.id=sample_id AND {visible_family_sql("scoped")})"""


def visible_sample(db, tenant, sid):
    row = db.execute(
        "SELECT * FROM samples WHERE tenant=? AND id=?", (tenant, sid)
    ).fetchone()
    if not row:
        raise HTTPException(404, "数据不存在或无权访问。")
    family = load(row["meta"], {}).get("family") or sid
    if db.execute(
        """SELECT 1 FROM samples WHERE tenant=? AND json_extract(meta,'$.holdout')=1
        AND coalesce(json_extract(meta,'$.family'),id)=?""",
        (tenant, family),
    ).fetchone():
        err = HTTPException(404, "数据不存在或无权访问。")
        setattr(
            err,
            "partition",
            {
                "family": digest(dump([tenant, family])),
                "reason": "holdout_family",
                "scope": "source_family",
                "resolution": "deny",
            },
        )
        raise err
    return sample_dict(row)


def rows(db, query, args=()):
    return [dict(r) for r in db.execute(query, args)]


def safe_error(status: int, detail: Any):
    raise HTTPException(status, detail)
