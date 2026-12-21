"""Independent tenant permission for read-only outcome sources.

Only the local operator changes the ceiling. Tenant admins bind individual
sources, and only human FDEs may use protected outcome projections.
"""

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .core import actor, audit, digest, dump, get_db, now, require, uid

router = APIRouter()
U, DB = Depends(actor), Depends(get_db)
DENIED = "本租户尚未获得独立结果读取授权，请联系本机运营者。"


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS result_grants(
        tenant TEXT PRIMARY KEY REFERENCES tenants(id),
        granted INTEGER NOT NULL CHECK(granted IN (0,1)), epoch INTEGER NOT NULL)""")
    db.execute("""CREATE TABLE IF NOT EXISTS result_bindings(
        tenant TEXT NOT NULL, target TEXT NOT NULL, epoch INTEGER NOT NULL,
        revision INTEGER NOT NULL, active INTEGER NOT NULL CHECK(active IN (0,1)),
        binding TEXT NOT NULL, PRIMARY KEY(tenant,target)) WITHOUT ROWID""")


def _ceiling(db, tenant):
    item = db.execute(
        "SELECT granted,epoch FROM result_grants WHERE tenant=?", (tenant,)
    ).fetchone()
    return (bool(item[0]), item[1]) if item else (False, 0)


def set_access(db, tenant, enabled):
    """Local maintenance only. Caller holds the write transaction."""
    if (
        type(enabled) is not bool
        or not db.execute("SELECT 1 FROM tenants WHERE id=?", (tenant,)).fetchone()
    ):
        raise ValueError("请选择数据库中已有的租户及明确的授权动作。")
    current, epoch = _ceiling(db, tenant)
    if current != enabled:
        epoch += 1
        db.execute(
            """INSERT INTO result_grants(tenant,granted,epoch) VALUES(?,?,?)
            ON CONFLICT(tenant) DO UPDATE SET granted=excluded.granted,epoch=excluded.epoch""",
            (tenant, int(enabled), epoch),
        )
        audit(
            db,
            {"tenant": tenant, "role": "operator", "id": "local-operator"},
            "result.grant" if enabled else "result.revoke",
            tenant,
            {"version": epoch},
        )
    return {"tenant": tenant, "granted": enabled, "grant_version": epoch}


def _grant_version(binding, epoch, revision):
    return digest(dump([binding, epoch, revision]))


def _sources(db, tenant, ceiling, ident=None):
    granted, epoch = ceiling
    sql = """SELECT t.id,t.name,t.config,t.created_at,b.epoch,b.revision,b.active,b.binding
        FROM targets t LEFT JOIN result_bindings b ON t.tenant=b.tenant AND t.id=b.target
        WHERE t.tenant=? AND t.kind='result' AND t.mode='io'"""
    params = (tenant,)
    if ident is not None:
        sql += " AND t.id=?"
        params += (ident,)
    for key, name, config, stamp, bound_epoch, rev, enabled, old in db.execute(
        sql + " ORDER BY t.rowid", params
    ):
        binding = digest(dump([tenant, key, name, config, stamp]))
        replaced = bool(old and old != binding)
        revision = (rev or 0) + int(replaced)
        active = bool(granted and bound_epoch == epoch and enabled and not replaced)
        source = {
            "id": key,
            "name": name,
            "kind": "result",
            "mode": "io",
            "active": active,
            "version": epoch + revision,
            "grant_version": _grant_version(binding, epoch, revision),
        }
        yield source, revision, binding


def _find(db, tenant, ident, ceiling):
    # None means "all sources" only for the catalog, never for a specific read.
    if not isinstance(ident, str) or not ident.strip():
        raise HTTPException(404, "结果来源不存在或无权访问。")
    row = next(_sources(db, tenant, ceiling, ident), None)
    if row is None:
        raise HTTPException(404, "结果来源不存在或无权访问。")
    return row


def catalog(db, u):
    require(u, "admin", "fde")
    if u.get("is_agent"):
        raise HTTPException(403, "委托无权读取独立结果来源。")
    ceiling = _ceiling(db, u["tenant"])
    return {
        "granted": ceiling[0],
        "grant_version": ceiling[1],
        "sources": [source for source, _, _ in _sources(db, u["tenant"], ceiling)],
    }


def require_source(db, u, target_id):
    require(u, "fde")
    if u.get("is_agent"):
        raise HTTPException(403, "委托无权读取独立结果。")
    tenant = u["tenant"]
    ceiling = _ceiling(db, tenant)
    source, _, _ = _find(db, tenant, target_id, ceiling)
    if not source["active"]:
        raise HTTPException(
            403, "结果来源未启用或授权已变化，请保留补证清单并联系管理员。"
        )
    return source


def _bind(db, u, ident, active, version, grant_version=None):
    tenant = u["tenant"]
    ceiling = _ceiling(db, tenant)
    old, rev, binding = _find(db, tenant, ident, ceiling)
    if not ceiling[0]:
        raise HTTPException(409, DENIED)
    changed = "结果来源版本已变化，请重新核对来源后再操作。"
    if version is not None and old["version"] != version:
        # An identical retry may read the just-committed receipt, never apply
        # its former intent to a replaced target or a fresh grant.
        if (
            old["version"] == version + 1
            and old["active"] == active
            and (
                grant_version is None
                or grant_version == _grant_version(binding, ceiling[1], rev - 1)
            )
            and db.execute(
                """SELECT 1 FROM result_bindings WHERE tenant=? AND target=?
               AND epoch=? AND revision=? AND active=? AND binding=?""",
                (tenant, ident, ceiling[1], rev, int(active), binding),
            ).fetchone()
        ):
            return old
        raise HTTPException(409, changed)
    if grant_version is not None and grant_version != old["grant_version"]:
        raise HTTPException(409, changed)
    # Two successive replacements can have the same numeric version before
    # either has been enabled. Only the installation actually shown to the
    # administrator may be activated. An old client must refresh first.
    if (
        version is not None
        and grant_version is None
        and db.execute(
            "SELECT 1 FROM result_bindings WHERE tenant=? AND target=? AND binding<>?",
            (tenant, ident, binding),
        ).fetchone()
    ):
        raise HTTPException(409, changed)
    if old["active"] == active:
        return old
    db.execute(
        """INSERT INTO result_bindings(tenant,target,epoch,revision,active,binding)
        VALUES(?,?,?,?,?,?) ON CONFLICT(tenant,target) DO UPDATE SET
        epoch=excluded.epoch,revision=excluded.revision,active=excluded.active,binding=excluded.binding""",
        (tenant, ident, ceiling[1], rev + 1, int(active), binding),
    )
    result = _find(db, tenant, ident, ceiling)[0]
    audit(
        db,
        u,
        "result.enable" if active else "result.disable",
        ident,
        {"version": result["version"]},
    )
    return result


def create_target(db, u, name, mode="io"):
    require(u, "admin")
    if mode != "io":
        raise HTTPException(422, "结果源仅支持独立只读接入。")
    if not _ceiling(db, u["tenant"])[0]:
        raise HTTPException(409, DENIED)
    ident = uid("target_")
    db.execute(
        "INSERT INTO targets VALUES(?,?,?,?,?,?,?)",
        (u["tenant"], ident, name, "result", "io", dump({"source": "file"}), now()),
    )
    audit(db, u, "target.create", ident, {"kind": "result", "mode": "io"})
    return _bind(db, u, ident, True, None)


class AccessChange(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    active: bool
    version: int = Field(ge=0)
    grant_version: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")


@router.post("/targets/{ident}/result-access")
def source_access(ident: str, body: AccessChange, u=U, db=DB):
    require(u, "admin")
    return _bind(db, u, ident, body.active, body.version, body.grant_version)
