from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field
from typing import Literal

from .core import (
    get_db,
    actor,
    digest,
    dump,
    load,
    rows,
    require,
    now,
    audit,
    visible_sample,
)
from .workbench import Body, _project_visible_sample
from .trajectory import difference
from . import trajectory_examples

router = APIRouter(prefix="/api")
router.include_router(trajectory_examples.router)
U, DB = Depends(actor), Depends(get_db)


class Pair(Body):
    source: str = Field(min_length=1, max_length=96)
    other: str | None = Field(default=None, max_length=96)
    anchors: list[tuple[int, int]] = Field(default_factory=list, max_length=128)
    stop: int | None = Field(None, ge=0)
    save: bool = False
    previous: int = Field(0, ge=0)
    basis: str | None = Field(None, min_length=1, max_length=128)


def _comparison_sources(db, u, source, other):
    tenant = u["tenant"]
    identities = []
    samples = []
    for sid in [source, other] if other else [source]:
        sample = visible_sample(db, tenant, sid)
        full = _project_visible_sample(db, u, sample)
        meta = sample["meta"]
        identities.append(
            [
                sid,
                sample["revision"],
                full,
                sample["chat"],
                meta.get("target_id"),
                meta.get("snapshot_id"),
                meta.get("environment"),
            ]
        )
        samples.append(sample)
    if not other:
        meta = samples[0]["meta"]
        identities.append(
            [meta.get("cutoff"), meta.get("reference"), samples[0]["outputs"]]
        )
    return samples, digest(dump([tenant, identities]))


@router.post("/comparison")
def compare_pair(body: Pair, u=U, db=DB):
    require(u, "fde")
    t = u["tenant"]
    samples, basis = _comparison_sources(db, u, body.source, body.other)
    # The legacy one-shot form is retained for the original local examples.
    bound = any(s["meta"].get("snapshot_id") or s["revision"] != 1 for s in samples)
    if (body.basis is not None and body.basis != basis) or (
        bound and body.save and body.basis is None
    ):
        raise HTTPException(409, "原文或来源已变化，请重新核对后设置锚点。")
    s = samples[0]
    right = s["chat"]
    if body.other:
        left = samples[1]["chat"]
    else:
        meta = s["meta"]
        left = [dict(item) for item in right]
        if meta.get("reference"):
            for item in left:
                if item["turn"] == meta.get("cutoff") and item["role"] == "user":
                    item["text"] = meta["reference"]
        else:
            left = []
        if left:
            end = next(
                (
                    i + 1
                    for i, m in enumerate(left)
                    if m["turn"] == meta.get("cutoff") and m["role"] == "user"
                ),
                len(left),
            )
            left = left[:end]
            right = right[:end]
        elif len(s["outputs"]) == 2:
            cut = meta.get("cutoff", 1)
            prefix = [
                x
                for x in right
                if x["turn"] < cut or (x["turn"] == cut and x["role"] == "user")
            ]
            left = prefix + [
                {"turn": cut, "role": "assistant", "text": s["outputs"][0]}
            ]
            right = prefix + [
                {"turn": cut, "role": "assistant", "text": s["outputs"][1]}
            ]
        else:
            raise HTTPException(422, "需选择一条参照对话。")
    out = difference(left, right, body.anchors, body.stop)
    key = digest(dump([body.source, body.other]))
    revision = db.execute(
        "SELECT coalesce(max(revision),0) FROM series WHERE tenant=? AND id=?", (t, key)
    ).fetchone()[0]
    if body.save:
        if revision != body.previous:
            raise HTTPException(409, "对齐版本已变更，请重新核对。")
        revision += 1
        db.execute(
            "INSERT INTO series VALUES(?,?,?,?,?,?,?)",
            (
                t,
                key,
                "alignment",
                u["id"],
                revision,
                dump(dict(plan={**body.model_dump(), "basis": basis}, rows=out)),
                now(),
            ),
        )
        audit(db, u, "comparison.save", body.source, {"version": revision})
    return {
        "basis": basis,
        "source_revision": s["revision"],
        "rows": out,
        "version": revision,
        "a": left,
        "b": right,
        "draft": not body.save,
        "history": rows(
            db,
            "SELECT revision,created_at FROM series WHERE tenant=? AND id=? ORDER BY revision DESC LIMIT 25",
            (t, key),
        ),
    }


@router.get("/comparison/{revision}")
def comparison_version(
    revision: int, source: str, other: str | None = None, u=U, db=DB
):
    require(u, "fde")
    samples, basis = _comparison_sources(db, u, source, other)
    r = db.execute(
        "SELECT body FROM series WHERE tenant=? AND id=? AND revision=?",
        (u["tenant"], digest(dump([source, other])), revision),
    ).fetchone()
    if not r:
        raise HTTPException(404, "记录不存在或无权访问。")
    data = load(r["body"])
    for key, sample in (("a", samples[-1]), ("b", samples[0])):
        if sample["meta"].get("source_mode") == "io" and any(
            row.get(key) and row[key]["role"] not in ("user", "assistant")
            for row in data["rows"]
        ):
            # Removing individual messages would also move anchors and stop indices.
            raise HTTPException(404, "记录不存在或无权访问。")
    return {**data, "stale": data["plan"].get("basis") != basis}


class Rubric(Body):
    previous: int = Field(ge=0)
    method: Literal["exact", "normalize", "contains"]
    field: str = Field(min_length=1, max_length=60)
    rationale: str = Field(min_length=4, max_length=500)


def current_rules(db, t, fields):
    """One indexed seek per requested field, independent of its revision history."""
    active = {}
    for r in db.execute(
        """SELECT s.revision,s.body FROM json_each(?) f JOIN series s ON s.rowid=(
               SELECT rowid FROM series
               WHERE tenant=? AND id='rubric:'||f.value AND kind='rubric'
               ORDER BY revision DESC LIMIT 1)""",
        (dump(list(fields)), t),
    ):
        rule = load(r["body"])
        active[rule["field"]] = dict(rule, revision=r["revision"])
    return active


@router.get("/rubrics")
def rubrics(field: str | None = Query(None, min_length=1, max_length=60), u=U, db=DB):
    require(u, "fde", "owner")
    if field is None:
        q = rows(
            db,
            "SELECT revision,body,created_at FROM series WHERE tenant=? AND kind='rubric' ORDER BY created_at DESC LIMIT 100",
            (u["tenant"],),
        )
    else:
        q = rows(
            db,
            """SELECT revision,body,created_at FROM series WHERE tenant=? AND id=?
               AND kind='rubric' ORDER BY revision DESC LIMIT 100""",
            (u["tenant"], "rubric:" + field.strip()),
        )
    return [
        dict(load(r["body"]), revision=r["revision"], created_at=r["created_at"])
        for r in q
    ]


@router.post("/rubrics")
def create_rule(body: Rubric, u=U, db=DB):
    require(u, "owner")
    if body.field in ("constructor", "prototype", "__proto__"):
        raise HTTPException(422, "字段名无效。")
    t = u["tenant"]
    prev = db.execute(
        "SELECT coalesce(max(revision),0) FROM series WHERE tenant=? AND id=?",
        (t, "rubric:" + body.field),
    ).fetchone()[0]
    if body.previous != prev:
        raise HTTPException(409, "已有更新的规则版本，请刷新核对。")
    db.execute(
        "INSERT INTO series VALUES(?,?,?,?,?,?,?)",
        (
            t,
            "rubric:" + body.field,
            "rubric",
            u["id"],
            prev + 1,
            dump(body.model_dump()),
            now(),
        ),
    )
    audit(db, u, "rubric.publish", body.field, {"revision": prev + 1})
    return {"revision": prev + 1}
