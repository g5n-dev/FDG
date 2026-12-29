"""Shared, transactional delivery receipts and internal follow-up work.

Producers run inside the originating writer.  No external jobs, messages, or
customer complaints are created here.  Payloads contain references, not samples.
"""

import logging
from contextlib import contextmanager
from datetime import datetime, timedelta
from typing import Annotated
from zoneinfo import ZoneInfo

from fastapi import Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from .core import (
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    membership,
    now,
    require,
    uid,
)

U, DB = Depends(actor), Depends(get_db)
Key = Annotated[str, Field(min_length=1, max_length=128)]
Text = Annotated[str, Field(min_length=1, max_length=500)]
Day = Annotated[str, Field(pattern=r"^\d{4}-\d\d-\d\d$")]
Version = Annotated[int, Field(ge=1, lt=2**31)]
ZONE = ZoneInfo("Asia/Shanghai")


def today():
    return datetime.fromisoformat(now()).astimezone(ZONE).date().isoformat()


def stamp(value):
    return digest(dump(value))


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )


class Command(Strict):
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")


def human(u, *roles):
    require(u, *roles)
    if u.get("is_agent"):
        raise HTTPException(403, "交付操作需要本人登录。")


def person(db, tenant, ident, role):
    row = membership(db, ident, tenant)
    if not row or row["role"] != role:
        raise HTTPException(409, "经办人或独立验收人的租户授权已变化，请核对人员。")
    return dict(row)


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS delivery_operations(
      tenant TEXT,actor TEXT,operation TEXT,request_digest TEXT NOT NULL,result TEXT NOT NULL,
      PRIMARY KEY(tenant,actor,operation));
    CREATE TABLE IF NOT EXISTS delivery_events(
      seq INTEGER PRIMARY KEY,tenant TEXT,kind TEXT,resource TEXT,version INTEGER,
      action TEXT,actor TEXT,at TEXT,detail TEXT);
    CREATE INDEX IF NOT EXISTS delivery_event_scope ON delivery_events(tenant,kind,resource,version,seq);
    CREATE TABLE IF NOT EXISTS delivery_work(
      tenant TEXT,id TEXT,scope TEXT,kind TEXT,source TEXT,origin TEXT,current TEXT,
      owner TEXT,access TEXT,mode TEXT,status TEXT,revision INTEGER,due TEXT,
      reason TEXT,payload TEXT,created_at TEXT,updated_at TEXT,
      PRIMARY KEY(tenant,id),UNIQUE(tenant,kind,scope));
    CREATE INDEX IF NOT EXISTS delivery_work_status ON delivery_work(tenant,status,due);
    CREATE INDEX IF NOT EXISTS delivery_work_source ON delivery_work(tenant,source,current);
    CREATE INDEX IF NOT EXISTS delivery_open_approvals ON delivery_work(tenant,source,kind,origin)
      WHERE source='optimization' AND kind='approval' AND status NOT IN ('linked','resolved','dismissed');
    CREATE TABLE IF NOT EXISTS delivery_voice_progress(
      tenant TEXT,kind TEXT,scope TEXT,position INTEGER NOT NULL,PRIMARY KEY(tenant,kind,scope));
    CREATE TABLE IF NOT EXISTS delivery_debug_heads(
      tenant TEXT,owner TEXT,work TEXT,tip TEXT,PRIMARY KEY(tenant,work));
    CREATE INDEX IF NOT EXISTS delivery_debug_tip ON delivery_debug_heads(tenant,owner,tip);
    CREATE TABLE IF NOT EXISTS delivery_debug_reports(
      tenant TEXT,owner TEXT,id TEXT,PRIMARY KEY(tenant,owner,id));
    CREATE TABLE IF NOT EXISTS delivery_signals(
      tenant TEXT,work TEXT,event TEXT,at TEXT,PRIMARY KEY(tenant,work,event));
    """)


def once(db, u, command, route, perform):
    """Only immutable identifiers go into the retry ledger. Re-authorize on read."""
    key = u["tenant"], u["id"], command.operation
    mark = stamp([route, command.model_dump(exclude={"operation"})])
    prior = db.execute(
        "SELECT request_digest,result FROM delivery_operations WHERE tenant=? AND actor=? AND operation=?",
        key,
    ).fetchone()
    if prior:
        if prior[0] != mark:
            raise HTTPException(409, "操作号已经用于其他内容，请核对原回执。")
        return load(prior[1])
    receipt = perform()
    db.execute(
        "INSERT INTO delivery_operations VALUES (?,?,?,?,?)",
        (*key, mark, dump(receipt)),
    )
    return receipt


def record(db, u, kind, resource, version, action, detail):
    db.execute(
        """INSERT INTO delivery_events(tenant,kind,resource,version,action,actor,at,detail)
      VALUES(?,?,?,?,?,?,?,?)""",
        (u["tenant"], kind, resource, version, action, u["id"], now(), dump(detail)),
    )
    audit(db, u, f"delivery.{kind}.{action}", resource, {"version": version})


def events(db, tenant, kind, resource, version=None):
    sql = "SELECT seq,version,actor,action,at,detail FROM delivery_events WHERE tenant=? AND kind=? AND resource=?"
    params = [tenant, kind, resource]
    if version is not None:
        sql += " AND version=?"
        params.append(version)
    return [
        dict(r, detail=load(r["detail"]))
        for r in db.execute(sql + " ORDER BY seq DESC", params)
    ]


@contextmanager
def review_item(db, category):
    """A malformed legacy record must not prevent unrelated work from advancing."""
    db.execute("SAVEPOINT delivery_review")
    try:
        yield
    except (
        HTTPException,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OverflowError,
    ):
        db.execute("ROLLBACK TO delivery_review")
        logging.getLogger("fdg.delivery").warning(
            "%s依据无法核对，保留原记录等待复查", category
        )
    finally:
        db.execute("RELEASE delivery_review")


def system(tenant):
    return dict(tenant=tenant, id="system", role="system")


def receive(
    db,
    tenant,
    *,
    source,
    kind,
    scope,
    ref,
    owner,
    reason,
    payload=None,
    access="fde",
    mode="full",
    event=None,
    passed=False,
    due=None,
):
    """One item per affected scope. A later good run still needs confirmation."""
    key = (tenant, kind, stamp([source, scope]))
    row = db.execute(
        "SELECT * FROM delivery_work WHERE tenant=? AND kind=? AND scope=?", key
    ).fetchone()
    if source == "voice":
        # Even a passing result with no prior alert advances the cursor. A late
        # failure for an older execution must not resurrect an obsolete issue.
        advanced = db.execute(
            """INSERT INTO delivery_voice_progress VALUES(?,?,?,?)
            ON CONFLICT(tenant,kind,scope) DO UPDATE SET position=excluded.position
            WHERE excluded.position>delivery_voice_progress.position""",
            (*key, payload["sequence"]),
        )
        if not advanced.rowcount:
            return None
    if passed and (not row or row["status"] in ("resolved", "dismissed", "linked")):
        return None
    ident = row["id"] if row else uid("work_")
    at = now()
    new = db.execute(
        "INSERT OR IGNORE INTO delivery_signals VALUES (?,?,?,?)",
        (tenant, ident, stamp(event if event is not None else [ref, passed]), at),
    )
    if not new.rowcount:
        return ident
    status = "verify" if passed else "open"
    reopened = row and row["status"] in ("resolved", "dismissed", "linked")
    deadline = (
        due
        or (
            datetime.fromisoformat(at).astimezone(ZONE).date() + timedelta(days=3)
        ).isoformat()
    )
    if row:
        version = row["revision"] + 1
        db.execute(
            """UPDATE delivery_work SET current=?,status=?,revision=?,due=?,payload=?,reason=?,updated_at=?
           WHERE tenant=? AND id=?""",
            (
                ref,
                status,
                version,
                deadline if reopened or due else row["due"],
                dump(payload or {}),
                reason,
                at,
                tenant,
                ident,
            ),
        )
    else:
        version = 1
        db.execute(
            "INSERT INTO delivery_work VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                tenant,
                ident,
                key[2],
                kind,
                source,
                ref,
                ref,
                owner,
                access,
                mode,
                status,
                1,
                deadline,
                reason,
                dump(payload or {}),
                at,
                at,
            ),
        )
    record(
        db,
        system(tenant),
        "work",
        ident,
        version,
        "reopen" if reopened else "retest" if passed else "reported",
        dict(
            reference=ref,
            reason=reason,
            status=status,
            owner=row["owner"] if row else owner,
            source=source,
        ),
    )
    return ident


def change(
    db, u, item, status, action, *, note, owner=None, due=None, extra=None, reason=None
):
    version = item["revision"] + 1
    owner = owner or item["owner"]
    due = due or item["due"]
    payload = {**load(item["payload"]), **(extra or {})}
    if not db.execute(
        """UPDATE delivery_work SET status=?,revision=?,owner=?,due=?,updated_at=?,payload=?,reason=coalesce(?,reason)
        WHERE tenant=? AND id=? AND revision=?""",
        (
            status,
            version,
            owner,
            due,
            now(),
            dump(payload),
            reason,
            u["tenant"],
            item["id"],
            item["revision"],
        ),
    ).rowcount:
        raise HTTPException(409, "待办已变化，请重新核对。")
    record(
        db,
        u,
        "work",
        item["id"],
        version,
        action,
        dict(owner=owner, due=due, note=note, status=status, **(extra or {})),
    )
    return {"id": item["id"], "revision": version}
