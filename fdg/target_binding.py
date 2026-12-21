"""Keep target creation, grant and operation receipt in one write transaction."""

from typing import Annotated

from fastapi import HTTPException
from pydantic import Field

from . import result_access
from .core import audit, digest, dump, now, require, uid

OperationId = Annotated[str, Field(pattern=r"^[a-zA-Z0-9_-]{8,96}$")]


def _snapshot(db, u, ident):
    row = db.execute(
        "SELECT name,kind,mode,config,created_at FROM targets WHERE tenant=? AND id=?",
        (u["tenant"], ident),
    ).fetchone()
    if not row:
        return None, None
    detail = {
        "id": ident,
        "name": row["name"],
        "kind": row["kind"],
        "mode": row["mode"],
    }
    if row["kind"] == "result":
        source = next(
            (s for s in result_access.catalog(db, u)["sources"] if s["id"] == ident),
            None,
        )
        if not source or not source["active"]:
            return None, None
        detail.update(source)
    elif row["mode"] == "full" and u["mode"] != "full":
        return None, None
    return detail, digest(dump([u["tenant"], ident, *row, detail.get("grant_version")]))


def receipt(db, u, operation_id):
    require(u, "admin")
    scope = {"tenant": u["tenant"], "actor": u["id"], "operation_id": operation_id}
    item = db.execute(
        """SELECT target,binding FROM target_operations
        WHERE tenant=:tenant AND actor=:actor AND operation_id=:operation_id""",
        scope,
    ).fetchone()
    if not item:
        return dict(scope, status="missing")
    detail, version = _snapshot(db, u, item["target"])
    if not detail or item["binding"] != version:
        return dict(scope, id=item["target"], status="changed")
    return dict(scope, **detail, status="recorded")


def register(db, u, body, mode, *, catalog):
    require(u, "admin")
    if (
        body.kind != "result"
        and u["mode"] != "full"
        and (mode == "full" or body.kind != "service")
    ):
        raise HTTPException(403 if catalog else 409, "当前租户未开放内部轨迹接入。")
    operation = body.operation_id
    if operation:
        prior = receipt(db, u, operation)
        if prior["status"] != "missing":
            if prior["status"] == "recorded" and (
                prior["name"],
                prior["kind"],
                prior["mode"],
            ) == (body.name, body.kind, mode):
                return prior
            raise HTTPException(409, "原申请或来源授权已变化，请核对目标实例。")
    if body.kind == "result":
        result = result_access.create_target(db, u, body.name, mode)
    else:
        ident = uid("target_")
        db.execute(
            "INSERT INTO targets VALUES(?,?,?,?,?,?,?)",
            (
                u["tenant"],
                ident,
                body.name,
                body.kind,
                mode,
                dump({"source": "file"}) if catalog or operation else "{}",
                now(),
            ),
        )
        audit(
            db,
            u,
            "target.bind" if catalog else "target.create",
            ident,
            {"kind": body.kind, "mode": mode},
        )
        result = {"id": ident, "mode": mode} if catalog else {"id": ident}
    if not operation:
        return result
    ident = result["id"]
    detail, version = _snapshot(db, u, ident)
    if not detail:
        raise HTTPException(409, "无法核对本次绑定，未保存目标。")
    db.execute(
        "INSERT INTO target_operations(tenant,actor,operation_id,target,binding) VALUES(?,?,?,?,?)",
        (u["tenant"], u["id"], operation, ident, version),
    )
    return dict(
        detail,
        tenant=u["tenant"],
        actor=u["id"],
        operation_id=operation,
        status="recorded",
    )
