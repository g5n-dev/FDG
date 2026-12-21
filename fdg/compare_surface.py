"""Non-blind comparison review intake. Reads the authorized pair, never reads gold."""

from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query

from .assistant_api import Action, CATALOG, valid_timestamp
from .core import (
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    now,
    require,
    uid,
    VISIBLE_RESOURCE,
    visible_sample,
)
from .quality import current_rules

router = APIRouter(prefix="/api/compare-surfaces")
U, DB = Depends(actor), Depends(get_db)
DAYS = dict(
    zip(
        ["周一", "周二", "周三", "周四", "周五", "周六", "周日"],
        ["MON", "TUE", "WED", "THU", "FRI", "SAT", "SUN"],
    )
)
FIELDS = {"weekday": "期望日期", "time": "期望时刻", "reason": "修订依据"}
NOT_FOUND = "当前身份没有可用的双轨证据。"


def init(db):
    db.execute("""CREATE TABLE IF NOT EXISTS compare_submissions(
        tenant TEXT NOT NULL, surface TEXT NOT NULL, operation TEXT NOT NULL, actor TEXT NOT NULL,
        sample_id TEXT NOT NULL, source_revision INTEGER NOT NULL, revision INTEGER NOT NULL,
        content TEXT NOT NULL, receipt TEXT NOT NULL, status TEXT NOT NULL, created_at TEXT NOT NULL,
        PRIMARY KEY (tenant,surface), UNIQUE(tenant,operation))""")


def _visible_pair(db, u, sid):
    require(u, "fde")
    if u["tenant"] != "jc" or u["mode"] != "full" or sid != "MC-01":
        raise HTTPException(404, NOT_FOUND)
    return visible_sample(db, u["tenant"], sid)


def _pair_identity(u, sid, source):
    stamp = digest(dump([u["tenant"], u["id"], sid, source, "compare-v1"]))
    return "compare_" + stamp[:24], "submit_" + stamp[24:]


def _read_source(db, u, sid):
    sample = _visible_pair(db, u, sid)
    source = _source_snapshot(db, u["tenant"], sample)
    return source, *_pair_identity(u, sid, source)


def _source_snapshot(db, tenant, sample):
    meta = sample["meta"]
    turns = {}
    for n in (1, 2):
        found = [
            m["text"] for m in sample["chat"] if m["turn"] == n and m["role"] == "user"
        ]
        if len(found) != 1:
            raise HTTPException(409, "原始轮次已变化，请重新核实。")
        turns[n] = found[0]
    a, b = meta.get("reference"), turns[2]
    if (
        not a
        or not isinstance(a, str)
        or meta.get("cutoff") != 2
        or not meta.get("complete")
    ):
        raise HTTPException(409, "缺少当前版本的参照输入或共同前缀。")
    anchors = []
    for start, end, quote in [(0, 5, "往后推一天"), (6, 11, "还是这个点")]:
        if b[start:end] != quote:
            raise HTTPException(409, "原文选区已发生变化，需要重新标注。")
        anchors.append({"turn": 2, "start": start, "end": end, "quote": quote})
    rules = current_rules(db, tenant, ["日期", "时刻"])
    return {
        "revision": sample["revision"],
        "shared": turns[1],
        "a": a,
        "b": b,
        "anchors": anchors,
        "rules": {k: rules.get(k, {}).get("revision", 0) for k in ("日期", "时刻")},
    }


def _base(source):
    return [
        {
            "id": "shared",
            "component": "Text",
            "text": "共同前文 · 第 1 轮　" + source["shared"],
        },
        {"id": "branches", "component": "Row", "children": ["left", "right"]},
        {"id": "left", "component": "Text", "text": "A2u · 参照改写　" + source["a"]},
        {"id": "right", "component": "Text", "text": "B2u · 当前原文　" + source["b"]},
        {
            "id": "evidence",
            "component": "Text",
            "text": "B2u 选区　"
            + "　".join(
                f"[{q['start']}, {q['end']}) {q['quote']}" for q in source["anchors"]
            )
            + "。日期和时刻均需结合第一轮核对。",
        },
    ]


def _root(tail):
    return {
        "id": "root",
        "component": "Column",
        "children": ["shared", "branches", "evidence", *tail],
    }


def _closed(receipt):
    return [
        _root(["receipt"]),
        {
            "id": "receipt",
            "component": "Text",
            "text": f"已送审 · 待复核　修订 v{receipt['revision']}　{receipt['weekday']} {receipt['time']}　依据 · {receipt['reason']}　回执 {receipt['id']}",
        },
    ]


def _message(source, surface, op, receipt):
    data = {}
    if receipt:
        root, *tail = _closed(receipt)
        data["review"] = receipt
    else:
        data["draft"] = {k: "" for k in FIELDS}
        bindings = {k: {"@path": "/draft/" + k} for k in FIELDS}
        root = _root([*FIELDS, "submitReview"])
        tail = [
            {
                "id": k,
                "component": "TextField",
                "label": label,
                "value": bindings[k],
                "variant": "longText" if k == "reason" else "shortText",
            }
            for k, label in FIELDS.items()
        ]
        tail.extend(
            [
                {
                    "id": "submitReview",
                    "component": "Button",
                    "child": "caption",
                    "variant": "primary",
                    "action": {
                        "event": {
                            "name": "submitAnnotationForReview",
                            "context": {"operationId": op, "revision": 0, **bindings},
                        }
                    },
                },
                {"id": "caption", "component": "Text", "text": "确认并送审"},
            ]
        )
    return {
        "version": "1.0",
        "createSurface": {
            "surfaceId": surface,
            "catalogId": CATALOG,
            "sendDataModel": False,
            "dataModel": data,
            "components": [root, *_base(source), *tail],
        },
    }


def _saved(db, u, surface):
    return db.execute(
        "SELECT * FROM compare_submissions WHERE tenant=? AND actor=? AND surface=?",
        (u["tenant"], u["id"], surface),
    ).fetchone()


def _checked(row):
    """Do not combine a saved acknowledgement with another card or a changed draft."""
    content = load(row["content"])
    receipt = load(row["receipt"])
    try:
        source = content["source"]
        submitted = content["submitted"]
        user = {"tenant": row["tenant"], "id": row["actor"]}
        expected, operation = _pair_identity(user, row["sample_id"], source)
        valid = (
            row["surface"] == expected
            and row["operation"] == submitted["operationId"] == operation
            and row["source_revision"] == source["revision"]
            and row["status"] == receipt["status"] == "pending_review"
            and row["revision"] == receipt["revision"] == 1
            and submitted["revision"] == 0
            and receipt["normalized_weekday"] == DAYS[receipt["weekday"]]
            and all(receipt[k] == submitted[k].strip() for k in FIELDS)
        )
    except (KeyError, TypeError, AttributeError):
        valid = False
    if not valid:
        raise HTTPException(409, "送审记录与原对照卡不一致，请重新核对。")
    return source, submitted, receipt


def _current_source(db, tenant, sample):
    # Visibility was checked before reading the snapshot. A changed selection
    # invalidates the card, not the record of what was previously submitted.
    try:
        return _source_snapshot(db, tenant, sample)
    except HTTPException as exc:
        if exc.status_code != 409:
            raise
        return None


def _summary(row, current):
    source, _, receipt = _checked(row)
    return {
        "sample_id": row["sample_id"],
        "source_revision": row["source_revision"],
        "stale": source != current,
        "receipt": receipt,
        "source": source,
        "created_at": row["created_at"],
    }


@router.get("/pending")
def pending(
    before: str | None = Query(None, max_length=96),
    limit: int = Query(100, ge=1, le=100),
    u=U,
    db=DB,
):
    require(u, "owner")
    if u["tenant"] != "jc" or u["mode"] != "full":
        return {"items": []}
    records = db.execute(
        f"""SELECT *
            FROM compare_submissions
            WHERE tenant=:tenant AND status='pending_review' AND actor<>:actor
              AND {VISIBLE_RESOURCE}
              AND (:before IS NULL OR rowid < (
                  SELECT rowid FROM compare_submissions WHERE tenant=:tenant AND surface=:before))
            ORDER BY rowid DESC LIMIT :limit""",
        {"tenant": u["tenant"], "actor": u["id"], "before": before, "limit": limit + 1},
    ).fetchall()
    items = []
    for row in records[:limit]:
        try:
            sample = visible_sample(db, u["tenant"], row["sample_id"])
        except HTTPException as e:
            if e.status_code != 404:
                raise
            continue
        try:
            items.append(_summary(row, _current_source(db, u["tenant"], sample)))
        except HTTPException as exc:
            if exc.status_code != 409:
                raise
            # Preserve the queue slot without crediting unverifiable evidence.
            items.append(
                {
                    "sample_id": row["sample_id"],
                    "source_revision": row["source_revision"],
                    "unverified": True,
                }
            )
    return {
        "items": items,
        "before": records[limit - 1]["surface"] if len(records) > limit else None,
    }


@router.get("/{sid}")
def view(sid: str, u=U, db=DB):
    source, surface, op = _read_source(db, u, sid)
    saved = _saved(db, u, surface)
    receipt = _checked(saved)[2] if saved else None
    return {
        "message": _message(source, surface, op, receipt),
        "receipt": receipt,
        "source_revision": source["revision"],
    }


@router.get("/{sid}/history")
def history(
    sid: str,
    before: str | None = Query(None, pattern=r"^compare_[a-f0-9]{24}$"),
    limit: int = Query(10, ge=1, le=100),
    u=U,
    db=DB,
):
    """Recover only this submitter’s persisted cards, even after changing devices."""
    sample = _visible_pair(db, u, sid)
    current = _current_source(db, u["tenant"], sample)
    scope = (u["tenant"], u["id"], sid)
    cutoff = None
    if before:
        cursor = db.execute(
            """SELECT rowid FROM compare_submissions
               WHERE tenant=? AND actor=? AND sample_id=? AND surface=?""",
            (*scope, before),
        ).fetchone()
        if cursor is None:
            raise HTTPException(409, "无法核对原来的分页位置，请重新读取送审记录。")
        cutoff = cursor[0]
    rows = db.execute(
        """SELECT * FROM compare_submissions
           WHERE tenant=? AND actor=? AND sample_id=? AND (? IS NULL OR rowid<?)
           ORDER BY rowid DESC LIMIT ?""",
        (*scope, cutoff, cutoff, limit + 1),
    ).fetchall()
    return {
        "items": [_summary(row, current) for row in rows[:limit]],
        "before": rows[limit - 1]["surface"] if len(rows) > limit else None,
    }


@router.get("/{sid}/receipt")
def read_receipt(
    sid: str,
    surface: str = Query(..., pattern=r"^compare_[a-f0-9]{24}$"),
    u=U,
    db=DB,
):
    """Reconcile the original write without opening or exposing a new draft."""
    sample = _visible_pair(db, u, sid)
    source = _current_source(db, u["tenant"], sample)
    current = source is not None and _pair_identity(u, sid, source)[0] == surface
    saved = _saved(db, u, surface)
    submitted = receipt = None
    if saved:
        _, submitted, receipt = _checked(saved)
    return {
        "surface": surface,
        "current": current,
        "submitted": submitted,
        "receipt": receipt,
    }


@router.post("/{sid}/actions")
def submit(sid: str, body: Action, u=U, db=DB):
    source, surface, op = _read_source(db, u, sid)
    event = body.action
    ctx = event.get("context")
    if (
        set(event) != {"name", "surfaceId", "sourceComponentId", "timestamp", "context"}
        or event["name"] != "submitAnnotationForReview"
        or event["sourceComponentId"] != "submitReview"
        or not valid_timestamp(event["timestamp"])
        or not isinstance(ctx, dict)
        or set(ctx) != {"operationId", "revision", *FIELDS}
        or type(ctx["revision"]) is not int
        or any(not isinstance(ctx[k], str) for k in FIELDS)
    ):
        raise HTTPException(422, "动作或可编辑字段未经授权。")
    if (
        event["surfaceId"] != surface
        or ctx["operationId"] != op
        or ctx["revision"] != 0
    ):
        raise HTTPException(409, "来源、字段规则或草稿版本已更新，请重新核对。")
    values = {k: ctx[k].strip() for k in FIELDS}
    if (
        values["weekday"] not in DAYS
        or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", values["time"])
        or not 2 <= len(values["reason"]) <= 500
    ):
        raise HTTPException(
            422, "请填写周一至周日、24 小时时刻和 2 至 500 字修订依据。"
        )
    saved = _saved(db, u, surface)
    if saved:
        _, submitted, receipt = _checked(saved)
        if submitted != ctx:
            raise HTTPException(409, "本草稿已送审，提交内容与原回执不一致。")
    else:
        receipt = {
            "id": uid("review_"),
            "status": "pending_review",
            "revision": 1,
            **values,
            "normalized_weekday": DAYS[values["weekday"]],
        }
        content = {"submitted": ctx, "source": source, "checkpoint": "B2-state"}
        db.execute(
            "INSERT INTO compare_submissions VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (
                u["tenant"],
                surface,
                op,
                u["id"],
                sid,
                source["revision"],
                1,
                dump(content),
                dump(receipt),
                "pending_review",
                now(),
            ),
        )
        audit(
            db,
            u,
            "compare.review.submit",
            sid,
            {
                "receipt": receipt["id"],
                "revision": 1,
                "source_revision": source["revision"],
            },
        )
    return {
        "receipt": receipt,
        "messages": [
            {
                "version": "1.0",
                "updateDataModel": {
                    "surfaceId": surface,
                    "path": "/review",
                    "value": receipt,
                },
            },
            {
                "version": "1.0",
                "updateComponents": {
                    "surfaceId": surface,
                    "components": _closed(receipt),
                },
            },
        ],
    }
