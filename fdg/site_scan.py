"""Local browser jobs. Login, observation, and template reuse have separate scopes."""

import asyncio
import threading
from contextlib import asynccontextmanager
from dataclasses import dataclass

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Request
from pydantic import Field

from . import site_browser
from .cap_alignment import digest
from .cap_models import Body
from .core import actor, audit, dump, get_db, load, membership, now, uid, view_key
from .site_contract import Site, configured_sites, entry_url
from .site_model import build_report, project_contracts, report_version, schema
from .target_binding import OperationId
from .workbench import require_model_access

U, DB = Depends(actor), Depends(get_db)
_ACTIVE = ("starting", "login", "scanning")
_DENIED = "原站扫描不存在或授权已变化，请重新核对工作区。"


@asynccontextmanager
async def _lifetime(app):
    # A nested client lifespan must not terminate the outer workspace.
    if getattr(app.state, "site_closing", None) is False:
        yield
        return
    app.state.site_closing = False
    try:
        yield
    finally:
        app.state.site_closing = True
        thread = getattr(app.state, "site_thread", None)
        if thread and thread.is_alive():
            await asyncio.to_thread(thread.join, 10)


router = APIRouter(prefix="/site-scan", lifespan=_lifetime)


class Start(Body):
    url: str = Field(min_length=1, max_length=512)
    operation_id: OperationId


class Save(Body):
    base_revision: int = Field(ge=0, strict=True)
    model_version: str = Field(pattern=r"^[0-9a-f]{16}$")


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS cap_site_jobs(
        id TEXT PRIMARY KEY, tenant TEXT NOT NULL, owner TEXT NOT NULL,
        target TEXT NOT NULL, binding TEXT NOT NULL, viewer TEXT NOT NULL,
        operation TEXT NOT NULL, status TEXT NOT NULL, count INTEGER NOT NULL DEFAULT 0,
        message TEXT NOT NULL DEFAULT '', report TEXT, base_revision INTEGER NOT NULL,
        entry_key TEXT,
        UNIQUE(tenant,owner,operation));
    CREATE INDEX IF NOT EXISTS cap_site_by_owner ON cap_site_jobs(tenant,owner,target);
    CREATE TABLE IF NOT EXISTS cap_site_drafts(
        tenant TEXT NOT NULL, owner TEXT NOT NULL, target TEXT NOT NULL, binding TEXT NOT NULL,
        revision INTEGER NOT NULL, job TEXT NOT NULL, report TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY(tenant,owner,target,binding)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS cap_site_templates(
        family TEXT PRIMARY KEY, features TEXT NOT NULL) WITHOUT ROWID;
    """)
    if not any(
        col[1] == "entry_key" for col in db.execute("PRAGMA table_info(cap_site_jobs)")
    ):
        db.execute("ALTER TABLE cap_site_jobs ADD COLUMN entry_key TEXT")
    # The local launcher has one process. A browser never survives a restart.
    db.execute("""UPDATE cap_site_jobs SET status='stopped',message='服务已重启，请重新打开原站。'
                  WHERE status IN ('starting','login','scanning')""")


@dataclass(frozen=True)
class Grant:
    site: Site
    name: str
    binding: str
    owner: str

    @property
    def scope(self):
        return self.site.tenant, self.owner, self.site.target, self.binding

    @property
    def family(self):
        return digest(
            [
                "site-schema@1",
                self.site.template_group,
                self.site.product,
                self.site.version,
            ]
        )


def _grants(db, u):
    require_model_access(u)
    for site in configured_sites(u["tenant"]):
        row = db.execute(
            """SELECT name,kind,mode,config,created_at FROM targets WHERE tenant=? AND id=?
               AND mode='full' AND kind IN ('business','service')""",
            (u["tenant"], site.target),
        ).fetchone()
        if row:
            config = site.model_dump()
            if site.openapi_file is None:
                # Preserve bindings for existing page-only drafts.
                config.pop("openapi_file")
            binding = digest([config, list(row)])
            yield Grant(site, row["name"], binding, u["id"])


def _report(row):
    report = load(row["report"])
    if not isinstance(report, dict) or report.get("model_version") != report_version(
        row["binding"], report
    ):
        raise HTTPException(409, "扫描记录不完整，请重新核对来源。")
    return report


def _saved(db, grant):
    row = db.execute(
        "SELECT * FROM cap_site_drafts WHERE tenant=? AND owner=? AND target=? AND binding=?",
        grant.scope,
    ).fetchone()
    if row:
        return {
            "revision": row["revision"],
            "report": _report(row),
            "created_at": row["created_at"],
        }


def _job(row):
    return dict(
        **{
            k: row[k]
            for k in (
                "tenant",
                "target",
                "id",
                "count",
                "message",
                "base_revision",
                "status",
            )
        },
        report=_report(row) if row["status"] == "ready" else None,
    )


def _find(request, db, u, job_id):
    require_model_access(u)
    row = db.execute(
        """SELECT * FROM cap_site_jobs WHERE tenant=? AND owner=? AND id=? AND viewer=?
           AND status!='superseded'""",
        (u["tenant"], u["id"], job_id, request.state.view_key),
    ).fetchone()
    if row:
        for grant in _grants(db, u):
            if grant.binding == row["binding"] and grant.site.target == row["target"]:
                return grant, row
    raise HTTPException(404, _DENIED)


@router.get("")
def catalog(request: Request, u=U, db=DB):
    sites = []
    for grant in _grants(db, u):
        site = grant.site
        row = db.execute(
            """SELECT * FROM cap_site_jobs WHERE tenant=? AND owner=? AND target=? AND binding=?
               AND viewer=? AND status!='superseded'""",
            (*grant.scope, request.state.view_key),
        ).fetchone()
        sites.append(
            {
                "url": site.url,
                "entries": site.entries,
                "entry_patterns": site.entry_patterns,
                "has_contract": bool(site.openapi_file),
                "target": site.target,
                "name": grant.name,
                "product": site.product,
                "version": site.version,
                "pages": len(site.pages),
                "shared": bool(site.template_group),
                "job": _job(row) if row else None,
                "saved": _saved(db, grant),
            }
        )
    return {"tenant": u["tenant"], "sites": sites}


@router.get("/jobs/{job_id}")
def inspect(job_id: str, request: Request, u=U, db=DB):
    return _job(_find(request, db, u, job_id)[1])


def _allowed(db, grant, viewer):
    tenant, owner, _, _ = grant.scope
    user = membership(db, owner, tenant)
    if not user or user["role"] != "fde" or user["mode"] != "full":
        return False
    sessions = db.execute(
        "SELECT csrf FROM sessions WHERE user_id=? AND tenant=? AND role='fde' AND expires>?",
        (owner, tenant, now()),
    )
    if not any(view_key(r[0]) == viewer for r in sessions):
        return False
    try:
        return any(g.binding == grant.binding for g in _grants(db, dict(user)))
    except HTTPException:
        return False


def _template(db, grant):
    if grant.site.template_group:
        row = db.execute(
            "SELECT features FROM cap_site_templates WHERE family=?", (grant.family,)
        ).fetchone()
        if row:
            return load(row[0])


def _run(app, u, grant, viewer, job_id, entry):
    """The worker owns no FDG request transaction or original site credentials."""

    def active(db):
        row = db.execute(
            "SELECT status FROM cap_site_jobs WHERE id=? AND tenant=? AND owner=? AND target=? AND binding=?",
            (job_id, *grant.scope),
        ).fetchone()
        return row and row[0] in _ACTIVE

    def cancelled():
        if getattr(app.state, "site_closing", False):
            return True
        with app.state.connect() as db:
            return not active(db) or not _allowed(db, grant, viewer)

    def progress(status, count):
        if status not in ("login", "scanning") or not 0 <= count <= len(
            grant.site.pages
        ):
            raise ValueError("invalid progress")
        with app.state.connect(write=True) as db:
            if not active(db) or not _allowed(db, grant, viewer):
                raise site_browser.ScanError("工作区已变化。")
            db.execute(
                "UPDATE cap_site_jobs SET status=?,count=? WHERE id=?",
                (status, count, job_id),
            )

    def finish(status, message="", raw=None, contracts=None):
        with app.state.connect(write=True) as db:
            if not active(db):
                return
            report = None
            if getattr(app.state, "site_closing", False) or not _allowed(
                db, grant, viewer
            ):
                status, message = "stopped", "原站授权或工作区已变化，请重新打开原站。"
            elif raw is not None:
                saved = _saved(db, grant)
                report = build_report(
                    grant.site,
                    raw,
                    grant.binding,
                    saved["report"] if saved else None,
                    _template(db, grant),
                    contracts,
                )
            count = len(report["pages"]) if report else 0
            db.execute(
                "UPDATE cap_site_jobs SET status=?,count=?,message=?,report=? WHERE id=?",
                (status, count, message, dump(report) if report else None, job_id),
            )
            audit(
                db,
                u,
                "cap.site." + status,
                job_id,
                {"target": grant.site.target, "pages": count},
            )

    try:
        # The concrete page selected by the user is local to this task. It
        # never replaces the installation URL or the grant used for checks.
        browser = grant.site.model_copy(update={"url": entry})
        raw = site_browser.scan(browser, progress, cancelled)
        if not raw["pages"]:
            raise site_browser.ScanError(
                "未找到获准且可见的业务页，请核对账号与页面范围。"
            )
        if cancelled():
            finish("stopped")
            return
        contracts = project_contracts(grant.site, raw["pages"])
        finish("ready", raw=raw, contracts=contracts)
    except site_browser.ScanError as exc:
        finish("failed", str(exc))
    except Exception:  # noqa: BLE001
        # Browser exceptions may include sensitive page URLs or source text.
        finish("failed", "扫描未完成，请检查原站页面和本机浏览器后重试。")


def _launch(app, *args):
    thread = threading.Thread(
        target=_run, args=(app, *args), name="fdg-site", daemon=True
    )
    app.state.site_thread = thread
    thread.start()


@router.post("/start")
def start(body: Start, request: Request, tasks: BackgroundTasks, u=U, db=DB):
    require_model_access(u)
    if not request.app.state.testing and (
        not request.client
        or request.client.host not in {"127.0.0.1", "::1"}
        or request.url.hostname not in {"localhost", "127.0.0.1", "::1"}
    ):
        raise HTTPException(403, "原站登录仅在本机工作台开放。")
    try:
        entry = entry_url(body.url)
    except ValueError:
        raise HTTPException(403, "请使用已授权的业务网址。") from None
    matches = [g for g in _grants(db, u) if g.site.accepts_entry(entry)]
    if len(matches) != 1:
        raise HTTPException(403, "该网址无法唯一匹配本租户的已授权业务入口。")
    grant = matches[0]
    viewer = request.state.view_key
    existing = db.execute(
        "SELECT * FROM cap_site_jobs WHERE tenant=? AND owner=? AND operation=?",
        (u["tenant"], u["id"], body.operation_id),
    ).fetchone()
    if existing:
        if (
            existing["viewer"] != viewer
            or existing["binding"] != grant.binding
            or existing["entry_key"] != digest([existing["id"], entry])
            or existing["status"] == "superseded"
        ):
            raise HTTPException(409, "原申请已失效，请重新打开原站。")
        return _job(existing)
    thread = getattr(request.app.state, "site_thread", None)
    if (thread and thread.is_alive()) or db.execute(
        "SELECT 1 FROM cap_site_jobs WHERE status IN ('starting','login','scanning') LIMIT 1"
    ).fetchone():
        raise HTTPException(409, "本机浏览器正忙，请在当前扫描结束后重试。")
    saved = _saved(db, grant)
    job_id = uid("site_")
    db.execute(
        """UPDATE cap_site_jobs SET report=NULL,status='superseded'
           WHERE tenant=? AND owner=? AND target=? AND status!='superseded'""",
        grant.scope[:3],
    )
    db.execute(
        """INSERT INTO cap_site_jobs(id,tenant,owner,target,binding,viewer,operation,status,base_revision,entry_key)
           VALUES (?,?,?,?,?,?,?,'starting',?,?)""",
        (
            job_id,
            *grant.scope,
            viewer,
            body.operation_id,
            saved["revision"] if saved else 0,
            digest([job_id, entry]),
        ),
    )
    audit(db, u, "cap.site.start", job_id, {"target": grant.site.target})
    tasks.add_task(_launch, request.app, u, grant, viewer, job_id, entry)
    return _job(
        db.execute("SELECT * FROM cap_site_jobs WHERE id=?", (job_id,)).fetchone()
    )


@router.post("/jobs/{job_id}/stop")
def stop(job_id: str, body: Body, request: Request, u=U, db=DB):
    _, row = _find(request, db, u, job_id)
    if row["status"] in _ACTIVE:
        db.execute(
            "UPDATE cap_site_jobs SET status='stopped',message='浏览器可能仍在关闭，请稍后再打开原站。' WHERE id=?",
            (job_id,),
        )
        audit(db, u, "cap.site.stopped", job_id, {"target": row["target"]})
    return _job(_find(request, db, u, job_id)[1])


@router.post("/jobs/{job_id}/save")
def save(job_id: str, body: Save, request: Request, u=U, db=DB):
    grant, row = _find(request, db, u, job_id)
    if row["status"] != "ready":
        raise HTTPException(409, "扫描尚未完成。")
    report = _report(row)
    if (
        report["gaps"]
        or body.model_version != report["model_version"]
        or body.base_revision != row["base_revision"]
    ):
        raise HTTPException(409, "扫描不完整或版本已变化，请重新核对。")
    previous = db.execute(
        "SELECT job,revision FROM cap_site_drafts WHERE tenant=? AND owner=? AND target=? AND binding=?",
        grant.scope,
    ).fetchone()
    if previous and previous["job"] == job_id:
        return _saved(db, grant)
    if (previous["revision"] if previous else 0) != body.base_revision:
        raise HTTPException(409, "草稿已更新，请重新扫描。")
    if project_contracts(grant.site, report["pages"]) != report.get("contracts"):
        raise HTTPException(409, "接口清单已变化，请重新扫描后再保存。")
    revision = body.base_revision + 1
    db.execute(
        """INSERT INTO cap_site_drafts VALUES(?,?,?,?,?,?,?,?)
           ON CONFLICT(tenant,owner,target,binding) DO UPDATE SET
           revision=excluded.revision,job=excluded.job,report=excluded.report,created_at=excluded.created_at""",
        (*grant.scope, revision, job_id, row["report"], now()),
    )
    from . import delivery_site

    delivery_site.on_save(db, u, grant, revision, report)
    if grant.site.template_group:
        # Pin the first complete structural baseline. A customized installation
        # cannot silently replace the standard for the rest of the group.
        db.execute(
            "INSERT OR IGNORE INTO cap_site_templates VALUES(?,?)",
            (grant.family, dump(schema(report["pages"], report.get("contracts")))),
        )
    audit(
        db,
        u,
        "cap.site.save",
        job_id,
        {"target": row["target"], "revision": revision, "match": report["match"]},
    )
    return _saved(db, grant)
