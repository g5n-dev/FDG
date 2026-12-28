"""Run version checks, history, and audit entries share the caller's transaction."""

from fastapi import HTTPException

from .core import audit, dump, load, now
from . import delivery_hooks


def superseded(db, tenant, run_id):
    return db.execute(
        "SELECT 1 FROM delivery_successors WHERE tenant=? AND prior=?",
        (tenant, run_id),
    ).fetchone() is not None


def fetch(db, tenant, run_id):
    row = db.execute(
        "SELECT data FROM opt_runs WHERE tenant=? AND id=?", (tenant, run_id)
    ).fetchone()
    if not row:
        raise HTTPException(404, "未找到运行记录")
    return load(row[0])


def persist(db, u, r, action, note="", *, automation=None):
    tenant = u["tenant"]
    r["version"] += 1
    r["updated_at"] = now()
    detail = {
        "state": r["state"],
        "version": r["version"],
        "note": note,
        "replays": r["used"],
        "round": len(r["rounds"]),
    }
    if automation:
        detail["automation"] = {
            k: automation[k] for k in ("version", "requested_by", "auto_gate", "status")
        }
    if r.get("plan_digest"):
        detail["plan_digest"] = r["plan_digest"]
    if r.get("outcome"):
        detail["outcome"] = r["outcome"]
    if action == "feed" and r.get("last_batch", {}).get("version") == r["version"]:
        detail["batch"] = r["last_batch"]
    if action == "create":
        db.execute(
            "INSERT INTO opt_runs VALUES (?,?,?,?,?,?,?)",
            (
                tenant,
                r["id"],
                r["state"],
                r["version"],
                r["created_at"],
                r["updated_at"],
                dump(r),
            ),
        )
    else:
        changed = db.execute(
            """UPDATE opt_runs SET data=?,version=?,state=?,updated_at=?
                     WHERE tenant=? AND id=? AND version=?""",
            (
                dump(r),
                r["version"],
                r["state"],
                r["updated_at"],
                tenant,
                r["id"],
                r["version"] - 1,
            ),
        )
        if not changed.rowcount:
            raise HTTPException(409, "任务版本已变化，请重新载入")
    db.execute(
        "INSERT INTO opt_history VALUES (?,?,?,?,?,?,?,?)",
        (
            tenant,
            r["id"],
            r["version"],
            action,
            u["id"],
            r["updated_at"],
            r["state"],
            dump(detail),
        ),
    )
    audit(db, u, "optimization." + action, r["id"], detail)
    delivery_hooks.optimization(db, tenant, r)
