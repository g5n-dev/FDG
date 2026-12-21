"""Compare frozen transcripts and branch from a sandbox candidate without publishing it."""

from fastapi import APIRouter, Depends, HTTPException, Query

from . import replay_store as st, voice_quality
from .core import actor, get_db, load

router = APIRouter(prefix=st.BASE, tags=["多轮对比与优化分支"])
U, DB = Depends(actor), Depends(get_db)


def transcript(item, *, replies=False):
    parts = load(item["segments"])
    if not item["revision"]:
        parts = voice_quality._original({"segments": parts})["segments"]
    text: dict[tuple[int, str], list[str]] = {}
    for part in parts:
        text.setdefault((part["turn"], part["speaker"]), []).append(part["text"])
    result = load(item["output"])
    for turn in result["turns"]:
        turn["text"] = "".join(text.get((turn["turn"], "customer"), []))
        if replies:
            turn["reply"] = "".join(text.get((turn["turn"], "agent"), []))
    return dict(
        **result,
        revision=item["revision"],
        title=item["title"],
        external_id=item["external_id"],
    )


@router.get("/tree")
def history(project_id: str, version: int, u=U, db=DB):
    st.scope(db, u, project_id, version)
    items, _ = st.history(db, u["tenant"], project_id, version)
    return dict(tasks=items)


def _changes(db, params):
    result = db.execute(
        """
        WITH changes AS (
            SELECT m.call_id id,c.title,m.pos,
             j.value ->> '$.turn' turn,j.value ->> '$.intent' AS before,
             j.value ->> '$.candidate' AS after,j.value ->> '$.expected' expected
            FROM replay_members m JOIN voice_calls c ON c.sequence=m.pos AND c.tenant=:tenant
            JOIN json_each(m.output,'$.turns') j
            WHERE m.job=:job AND m.wrong IS NOT NULL
            AND (j.value ->> '$.candidate') <> (j.value ->> '$.intent'))
        SELECT id,title,turn,before,after,expected, count(*) OVER () n,
           CASE WHEN expected<>'' AND expected=after THEN 'fixed'
                WHEN expected<>'' AND expected=before THEN 'regressed'
                ELSE 'changed' END AS effect
        FROM changes ORDER BY (expected='' OR (expected<>before AND expected<>after)),pos DESC,turn LIMIT 100
        """,
        params,
    )
    changes = [dict(r) for r in result]
    total = 0
    for change in changes:
        total = change.pop("n")
    return changes, total


@router.get("/{task}/tree")
def compare(
    project_id: str,
    version: int,
    task: str,
    calls: str = Query("", max_length=700),
    q: str = Query("", max_length=160),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    limit: int = Query(25, ge=1, le=100),
    u=U,
    db=DB,
):
    st.scope(db, u, project_id, version)
    st.get_job(db, u["tenant"], project_id, version, task)
    ids = calls.split(",") if calls else []
    if len(ids) > 6 or len(ids) != len(set(ids)) or "" in ids:
        raise HTTPException(422, "请选择一至六通不同的通话。")
    params = dict(tenant=u["tenant"], job=task, q=q.strip(), off=offset, n=limit)
    base = """ FROM replay_members m JOIN voice_calls c ON c.sequence=m.pos AND c.tenant=:tenant """
    where = """ WHERE m.job=:job AND m.wrong IS NOT NULL """
    search = """ AND (:q='' OR instr(lower(c.title),lower(:q)) OR instr(lower(c.external_id),lower(:q))) """
    total = db.execute("SELECT count(*)" + base + where + search, params).fetchone()[0]
    items = [
        dict(r)
        for r in db.execute(
            """SELECT c.id,c.title,c.external_id,m.revision,
                     json_array_length(m.output,'$.turns') turns,
                     json_extract(m.output,'$.risks') risks,m.wrong"""
            + base
            + where
            + search
            + " ORDER BY m.pos DESC LIMIT :n OFFSET :off",
            params,
        )
    ]
    if not ids:
        ids = [r["id"] for r in items[:3]]
    chosen = {}
    if ids:
        values = ",".join(f":c{i}" for i in range(len(ids)))
        params.update({f"c{i}": ident for i, ident in enumerate(ids)})
        for item in db.execute(
            """SELECT c.id,m.revision,m.output,c.title,c.external_id,
              CASE WHEN m.revision=0 THEN c.segments ELSE l.segments END AS segments"""
            + base
            + """ LEFT JOIN voice_labels l ON l.tenant=c.tenant AND l.call_id=c.id AND l.revision=m.revision """
            + where
            + f" AND m.call_id IN ({values})",
            params,
        ):
            chosen[item["id"]] = transcript(item, replies=True)
        if len(chosen) != len(ids):
            raise HTTPException(404, "所选通话不在本次已完成的评测样本中。")
    changes, count = _changes(db, params)
    return dict(
        items=items,
        total=total,
        selected=[chosen[i] for i in ids],
        changes=changes,
        changed_total=count,
    )


@router.post("/{task}/optimize")
def optimize(project_id: str, version: int, task: str, body: st.Action, u=U, db=DB):
    st.scope(db, u, project_id, version)
    row = st.get_job(db, u["tenant"], project_id, version, task)
    if row["status"] != "completed":
        raise HTTPException(409, "请先完成父任务的对照评测。")
    frozen = load(row["inputs"])
    baseline = frozen["candidate"]
    if not baseline and load(row["doc"]).get("baseline_source") == "parent_candidate":
        baseline = frozen["rules"]
    return st.restart(
        db, u, row, body, source="assistant", optimize=True, baseline=baseline
    )
