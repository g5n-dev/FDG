"""Frozen contract baselines and append-only, independently scored follow-up cohorts."""

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from .voice_evidence import independent, register
from .assistant_api import once
from .core import (
    VISIBLE_RESOURCE,
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    now,
    require,
    uid,
)
from .workbench import Body

router = APIRouter(prefix="/api/voice")
U, DB = Depends(actor), Depends(get_db)
PATH = "/projects/{project_id}/contracts/{version}/cycles"


class Start(Body):
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")
    action: str = Field(min_length=2, max_length=1000)
    min_new_calls: int = Field(strict=True, ge=1, le=1_000_000)


class StartReceipt(Body):
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")


class CloseReceipt(Body):
    cycle_id: str = Field(pattern=r"^cycle_[A-Za-z0-9_-]{1,120}$")


def _caller(u):
    return "voice-cycle:" + u["id"]


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS voice_cycles(
        tenant TEXT NOT NULL, id TEXT NOT NULL, project_id TEXT NOT NULL,
        version INTEGER NOT NULL, action TEXT NOT NULL, min_new_calls INTEGER NOT NULL,
        cutoff INTEGER NOT NULL, through_rowid INTEGER NOT NULL,
        baseline TEXT NOT NULL, observation TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('collecting','pass','fail','unknown')),
        restricted INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL, closed_at TEXT,
        PRIMARY KEY(tenant,id)
    );
    CREATE UNIQUE INDEX IF NOT EXISTS voice_active_cycle
        ON voice_cycles(tenant,project_id,version) WHERE closed_at IS NULL;
    CREATE INDEX IF NOT EXISTS voice_cycle_history
        ON voice_cycles(tenant,project_id,version,created_at DESC);
    CREATE TABLE IF NOT EXISTS voice_cycle_members(
        tenant TEXT NOT NULL, cycle_id TEXT NOT NULL, position INTEGER NOT NULL,
        sample_id TEXT NOT NULL, fingerprint TEXT NOT NULL,
        PRIMARY KEY(tenant,cycle_id,position),
        FOREIGN KEY(tenant,cycle_id) REFERENCES voice_cycles(tenant,id)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS voice_cycle_times(
        tenant TEXT NOT NULL, cycle_id TEXT NOT NULL, metric TEXT NOT NULL,
        ms INTEGER NOT NULL, position INTEGER NOT NULL,
        PRIMARY KEY(tenant,cycle_id,metric,ms,position),
        FOREIGN KEY(tenant,cycle_id,position)
          REFERENCES voice_cycle_members(tenant,cycle_id,position)
    ) WITHOUT ROWID;
    """)


def _active(db, tenant, project_id, version):
    return db.execute(
        """SELECT * FROM voice_cycles WHERE tenant=? AND project_id=? AND version=?
           AND closed_at IS NULL""",
        (tenant, project_id, version),
    ).fetchone()


def _last(db, tenant, project_id, version):
    # The calls index ends in SQLite rowid. Import order, not call timestamps,
    # keeps late deliveries on the correct side of the baseline boundary.
    return db.execute(
        """SELECT coalesce(max(rowid),0) FROM voice_calls
           WHERE tenant=? AND project_id=? AND contract_version=?""",
        (tenant, project_id, version),
    ).fetchone()[0]


def _evidence_fingerprint(alias):
    # Old snapshots that counted a placeholder must remain masked. A fresh
    # snapshot records the new "unknown" interpretation without changing source data.
    return f"""CASE WHEN {alias}.resolved IS NOT NULL AND NOT voice_valid_receipt({alias}.receipt)
              THEN 'unverified:' || {alias}.fingerprint ELSE {alias}.fingerprint END"""


def _freeze(db, tenant, project_id, version, cycle, start, end):
    # One INSERT ... SELECT for the new slice, without transferring transcripts.
    register(db)
    return db.execute(
        f"""INSERT INTO voice_cycle_members
           SELECT tenant,:cycle,rowid,sample_id,{_evidence_fingerprint("c")} FROM voice_calls c
           WHERE tenant=:tenant AND project_id=:project AND contract_version=:version
             AND rowid>:start AND rowid<=:end AND {independent("c")} AND {VISIBLE_RESOURCE}""",
        {
            "tenant": tenant,
            "project": project_id,
            "version": version,
            "cycle": cycle,
            "start": start,
            "end": end,
        },
    ).rowcount


def _scope_restricted(u, contract):
    from .voice import _metric_allowed

    return any(
        not _metric_allowed(u, goal["key"])
        for goal in [contract["north_star"], *contract["guards"]]
    )


def _require_scope(u, contract):
    if _scope_restricted(u, contract):
        raise HTTPException(
            403, "仅会话工作区不能操作包含业务解决指标的复测，请刷新结果。"
        )


def _read(db, tenant, where, args, limit=1, offset=0, *, restricted=False):
    # Replay, history and close must all enforce today's family visibility.
    # Insertion order keeps the active cycle first even if the clock moves back.
    # Check only rows actually used: a family already hidden at start was never
    # part of the cohort. Query the whole page at once and never rescore history.
    register(db)
    records = db.execute(
        f"""WITH page AS (
              SELECT *, rowid AS sequence FROM voice_cycles WHERE tenant=:tenant AND {where}
              ORDER BY rowid DESC LIMIT :limit OFFSET :offset
            )
            SELECT p.*, p.restricted OR EXISTS (
                SELECT 1 FROM voice_cycle_members m
                WHERE m.tenant=:tenant AND m.cycle_id=p.id AND NOT EXISTS (
                    SELECT 1 FROM voice_calls v
                    WHERE v.rowid=m.position AND v.tenant=p.tenant AND v.project_id=p.project_id
                      AND v.contract_version=p.version AND v.sample_id=m.sample_id
                      AND {_evidence_fingerprint("v")}=m.fingerprint AND {independent("v")} AND {VISIBLE_RESOURCE}
                )
            ) AS masked FROM page p ORDER BY p.sequence DESC""",
        dict(tenant=tenant, limit=limit, offset=offset, **args),
    )
    result = []
    for row in records:
        masked = restricted or bool(row["masked"])
        # Closing stops collection. An underfilled cohort remains inconclusive,
        # including historical snapshots frozen before close.
        active = row["closed_at"] is None
        incomplete = not active and row["status"] == "collecting"
        item = {
            k: row[k]
            for k in (
                "id",
                "project_id",
                "version",
                "action",
                "min_new_calls",
                "created_at",
                "updated_at",
                "closed_at",
            )
        }
        result.append(
            dict(
                **item,
                active=active,
                restricted=masked,
                status="unknown" if masked or incomplete else row["status"],
                baseline=None if masked else load(row["baseline"]),
                observation=None if masked else load(row["observation"]),
            )
        )
    return result


def _one(db, tenant, cycle_id):
    found = _read(db, tenant, "id=:cycle", {"cycle": cycle_id})
    if not found:
        raise HTTPException(404, "复测不存在或无权访问。")
    return found[0]


@router.get(PATH)
def history(
    project_id: str,
    version: int,
    limit: int = Query(50, ge=1, le=100),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    before: str | None = Query(None, pattern=r"^cycle_[A-Za-z0-9_-]{1,120}$"),
    u=U,
    db=DB,
):
    from .voice import get_contract

    require(u, "fde")
    contract = get_contract(db, u["tenant"], project_id, version)
    restricted = _scope_restricted(u, contract)
    scope = "project_id=:project AND version=:version"
    params = {"project": project_id, "version": version}
    where = scope
    if before:
        if offset:
            raise HTTPException(422, "翻页时请只指定复测编号或偏移量。")
        cursor = db.execute(
            """SELECT rowid FROM voice_cycles
               WHERE tenant=? AND project_id=? AND version=? AND id=?""",
            (u["tenant"], project_id, version, before),
        ).fetchone()
        if not cursor:
            raise HTTPException(409, "复测分页位置已失效，请返回最新复测。")
        where += " AND rowid<:cursor"
        params["cursor"] = cursor[0]
    items = _read(
        db, u["tenant"], where, params, limit + 1, offset, restricted=restricted
    )
    result = {"items": items[:limit]}
    if len(items) > limit:
        result["before"] = items[limit - 1]["id"]
    if restricted:
        result["scope_restricted"] = True
    if before:
        # A new cycle can start between page reads. Never reuse a cached
        # active row or include the live card in the history cursor.
        live = _read(
            db,
            u["tenant"],
            scope + " AND closed_at IS NULL",
            params,
            restricted=restricted,
        )
        result["active_cycle"] = live[0] if live else None
    return result


def _scoped_cycle(db, tenant, project_id, version, cycle_id):
    # Never substitute the newest cycle for a missing or closed receipt.
    found = _read(
        db,
        tenant,
        "id=:cycle AND project_id=:project AND version=:version",
        {"cycle": cycle_id, "project": project_id, "version": version},
    )
    if not found:
        raise HTTPException(404, "复测不存在或无权访问。")
    return found[0]


def _binding(u, operation, cycle_id):
    return digest(dump([u["tenant"], _caller(u), operation, cycle_id]))


def _start_receipt(db, u, project_id, version, operation):
    entry = db.execute(
        "SELECT payload,result FROM agent_ops WHERE tenant=? AND caller=? AND op=?",
        (u["tenant"], _caller(u), operation),
    ).fetchone()
    if entry is None:
        return None
    result = load(entry["result"])
    conflict = "启动回执与原复测不一致，请核对复测编号。"
    if not isinstance(result, dict) or not isinstance(result.get("id"), str):
        raise HTTPException(409, conflict)
    cycle_id = result["id"]
    cycle = _scoped_cycle(db, u["tenant"], project_id, version, cycle_id)
    # Historical receipts contain only an ID. Always check the immutable
    # action and minimum against the original payload saved by once().
    original = {
        "operation": operation,
        "action": cycle["action"],
        "min_new_calls": cycle["min_new_calls"],
    }
    if entry["payload"] != digest(dump([project_id, version, original])) or (
        "binding" in result and result["binding"] != _binding(u, operation, cycle_id)
    ):
        raise HTTPException(409, conflict)
    return cycle


@router.post(PATH + "/receipt")
def receipt(
    project_id: str,
    version: int,
    body: StartReceipt | CloseReceipt,
    u=U,
    db=DB,
):
    """Read the original cycle without starting, closing or replaying any write."""
    from .voice import get_contract

    require(u, "fde")
    tenant = u["tenant"]
    _require_scope(u, get_contract(db, tenant, project_id, version))
    if isinstance(body, StartReceipt):
        cycle = _start_receipt(db, u, project_id, version, body.operation)
    else:
        cycle = _scoped_cycle(db, tenant, project_id, version, body.cycle_id)
    return {**body.model_dump(), "cycle": cycle}


@router.post(PATH)
def start(project_id: str, version: int, body: Start, u=U, db=DB):
    from .voice import get_contract, measure

    require(u, "fde")
    tenant = u["tenant"]
    contract = get_contract(db, tenant, project_id, version)
    _require_scope(u, contract)

    def create():
        if _active(db, tenant, project_id, version):
            raise HTTPException(409, "本版合同已有进行中的复测，请先结束当前复测。")
        cid, stamp = uid("cycle_"), now()
        cutoff = _last(db, tenant, project_id, version)
        baseline = measure(db, tenant, contract, through_rowid=cutoff)
        empty = measure(db, tenant, contract, after_rowid=cutoff, through_rowid=cutoff)
        db.execute(
            """INSERT INTO voice_cycles(tenant,id,project_id,version,action,min_new_calls,
                cutoff,through_rowid,baseline,observation,status,created_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,'collecting',?,?)""",
            (
                tenant,
                cid,
                project_id,
                version,
                body.action,
                body.min_new_calls,
                cutoff,
                cutoff,
                dump(baseline),
                dump(empty),
                stamp,
                stamp,
            ),
        )
        if (
            _freeze(db, tenant, project_id, version, cid, 0, cutoff)
            != baseline["total"]
        ):
            raise HTTPException(409, "基线证据范围已发生变化，请重新加载。")
        audit(
            db,
            u,
            "voice.cycle.start",
            cid,
            {
                "project_id": project_id,
                "version": version,
                "min_new_calls": body.min_new_calls,
            },
        )
        return {"id": cid, "binding": _binding(u, body.operation, cid)}

    # Receipts never cache an aggregate that might later become restricted.
    once(
        db,
        {**u, "delegate_id": _caller(u)},
        body.operation,
        [project_id, version, body.model_dump()],
        create,
    )
    return _start_receipt(db, u, project_id, version, body.operation)


def _percentile(db, cycle, key, known):
    # Only the newly admitted slice is indexed. Equal latencies from different
    # calls remain separate observations. Finding rank ceil(.95*n) backwards
    # skips floor(n/20) keys without fetching transcripts or sorting the cohort.
    column = {"response_p95_ms": "response_ms", "silence_p95_ms": "silence_ms"}[key]
    params = (cycle["tenant"], cycle["id"], key)
    db.execute(
        f"""INSERT INTO voice_cycle_times
            SELECT m.tenant,m.cycle_id,?,v.{column},m.position
            FROM voice_cycle_members m JOIN voice_calls v ON v.rowid=m.position
            WHERE m.tenant=? AND m.cycle_id=? AND m.position>?
              AND v.tenant=m.tenant AND v.{column} IS NOT NULL""",
        (key, cycle["tenant"], cycle["id"], cycle["through_rowid"]),
    )
    return db.execute(
        """SELECT ms FROM voice_cycle_times WHERE tenant=? AND cycle_id=? AND metric=?
           ORDER BY ms DESC LIMIT 1 OFFSET ?""",
        (*params, known // 20),
    ).fetchone()[0]


def _combine(db, contract, cycle, previous, delta):
    from .voice import _metric

    total = previous["total"] + delta["total"]
    metrics = []
    for goal, before, after in zip(
        [contract["north_star"], *contract["guards"]],
        [previous["north_star"], *previous["guards"]],
        [delta["north_star"], *delta["guards"]],
        strict=True,
    ):
        known = before["known"] + after["known"]
        if after["unit"] == "ms":
            quantile = _percentile(db, cycle, goal["key"], known) if known else None
            metrics.append(_metric(goal, contract, total, known, None, quantile))
        else:
            numerator = before["numerator"] + after["numerator"]
            metrics.append(_metric(goal, contract, total, known, numerator))
    states = {m["status"] for m in metrics}
    return {
        "total": total,
        "north_star": metrics[0],
        "guards": metrics[1:],
        "verdict": "fail"
        if "fail" in states
        else "unknown"
        if "unknown" in states
        else "pass",
    }


def record_change(db, tenant, project_id, version):
    """Advance one matching active cycle in the importing transaction."""
    cycle = _active(db, tenant, project_id, version)
    if not cycle or cycle["restricted"]:
        return
    end = _last(db, tenant, project_id, version)
    if end <= cycle["through_rowid"]:
        return
    from .voice import get_contract, measure

    cid = cycle["id"]
    added = _freeze(db, tenant, project_id, version, cid, cycle["through_rowid"], end)
    if not added:
        # Never reconsider a hidden import after its visibility changes.
        db.execute(
            "UPDATE voice_cycles SET through_rowid=? WHERE tenant=? AND id=?",
            (end, tenant, cid),
        )
        return
    contract = get_contract(db, tenant, project_id, version)
    delta = measure(
        db, tenant, contract, after_rowid=cycle["through_rowid"], through_rowid=end
    )
    original = load(cycle["observation"])
    restricted = delta["total"] != added
    if restricted:
        # Preserve the last coherent snapshot and do not score a changed cohort.
        observation, status = original, "unknown"
    else:
        observation = _combine(db, contract, cycle, original, delta)
        if observation["total"] < cycle["min_new_calls"]:
            status = "collecting"
        elif observation["north_star"]["known"] < cycle["min_new_calls"]:
            status = "unknown"
        else:
            status = observation["verdict"]
    db.execute(
        """UPDATE voice_cycles SET through_rowid=?,observation=?,status=?,restricted=?,
            updated_at=? WHERE tenant=? AND id=? AND closed_at IS NULL""",
        (end, dump(observation), status, restricted, now(), tenant, cid),
    )
    audit(
        db,
        {"tenant": tenant, "id": "voice-observer", "role": "system"},
        "voice.cycle.observe",
        cid,
        {"version": version},
    )


@router.post("/cycles/{cycle_id}/close")
def close(cycle_id: str, u=U, db=DB):
    from .voice import get_contract

    require(u, "fde")
    if u["mode"] == "io":
        scope = db.execute(
            "SELECT project_id, version FROM voice_cycles WHERE tenant=? AND id=?",
            (u["tenant"], cycle_id),
        ).fetchone()
        if scope is None:
            raise HTTPException(404, "复测不存在或无权访问。")
        _require_scope(u, get_contract(db, u["tenant"], *scope))
    stamp = now()
    changed = db.execute(
        """UPDATE voice_cycles SET closed_at=?,updated_at=?
           WHERE tenant=? AND id=? AND closed_at IS NULL""",
        (stamp, stamp, u["tenant"], cycle_id),
    )
    if changed.rowcount:
        audit(db, u, "voice.cycle.close", cycle_id)
    return _one(db, u["tenant"], cycle_id)
