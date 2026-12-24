"""Tenant-bound, snapshot-based questionnaire delivery and independent review."""

from __future__ import annotations

import secrets
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field

from fdg.core import (
    VISIBLE_SAMPLES,
    actor,
    audit,
    dump,
    get_db,
    load,
    now,
    require,
    sample_dict,
    uid,
)
from fdg.review_forms import (
    canonical,
    check,
    classify,
    compact,
    digest,
    project,
    route,
    short_text,
    validate_answer,
)

router = APIRouter(prefix="/api/reviews")
U = Depends(actor)
DB = Depends(get_db)
NOT_FOUND = "任务不存在、已失效或当前身份无权访问。"


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS rev_campaigns(
        tenant TEXT NOT NULL, id TEXT NOT NULL, creator TEXT NOT NULL, title TEXT NOT NULL,
        kind TEXT NOT NULL, created_at TEXT NOT NULL, expires_at TEXT NOT NULL,
        arbiter TEXT NOT NULL, owner TEXT NOT NULL, plan_digest TEXT NOT NULL,
        operation TEXT NOT NULL, request_digest TEXT NOT NULL, revoked_at TEXT,
        PRIMARY KEY(tenant,id), UNIQUE(tenant,creator,operation)
    );
    CREATE TABLE IF NOT EXISTS rev_items(
        tenant TEXT NOT NULL, id TEXT NOT NULL, campaign TEXT NOT NULL, sample TEXT NOT NULL,
        revision INTEGER NOT NULL, family TEXT NOT NULL, snapshot_hash TEXT NOT NULL,
        form TEXT NOT NULL, required INTEGER NOT NULL, state TEXT NOT NULL,
        independent TEXT, decision TEXT, decision_reason TEXT, gold_id TEXT, reviewed_at TEXT,
        return_reason TEXT,
        PRIMARY KEY(tenant,id), UNIQUE(tenant,campaign,sample),
        FOREIGN KEY(tenant,campaign) REFERENCES rev_campaigns(tenant,id)
    );
    CREATE TABLE IF NOT EXISTS rev_evidence_links(
        tenant TEXT NOT NULL, original TEXT NOT NULL, successor TEXT NOT NULL, confirmed_at TEXT NOT NULL,
        PRIMARY KEY(tenant,original,successor),
        FOREIGN KEY(tenant,original) REFERENCES rev_items(tenant,id),
        FOREIGN KEY(tenant,successor) REFERENCES rev_items(tenant,id)
    );
    CREATE TABLE IF NOT EXISTS rev_selection(
        tenant TEXT NOT NULL,item TEXT NOT NULL,record TEXT NOT NULL,
        PRIMARY KEY(tenant,item), FOREIGN KEY(tenant,item) REFERENCES rev_items(tenant,id)
    );
    CREATE TABLE IF NOT EXISTS rev_arbiter_history(
        tenant TEXT NOT NULL, item TEXT NOT NULL, seq INTEGER NOT NULL,
        assignee TEXT NOT NULL, prior TEXT NOT NULL, prior_judgement TEXT, at TEXT NOT NULL,
        PRIMARY KEY(tenant,item,seq), FOREIGN KEY(tenant,item) REFERENCES rev_items(tenant,id)
    );
    CREATE TABLE IF NOT EXISTS rev_packets(
        tenant TEXT NOT NULL,id TEXT NOT NULL,campaign TEXT NOT NULL,expert TEXT NOT NULL,
        token TEXT NOT NULL UNIQUE, status TEXT NOT NULL, revision INTEGER NOT NULL DEFAULT 0,
        position INTEGER NOT NULL DEFAULT 0, updated_at TEXT NOT NULL, claimed_at TEXT,
        reminder_at TEXT, receipt TEXT, submit_op TEXT, submit_digest TEXT,
        PRIMARY KEY(tenant,id), FOREIGN KEY(tenant,campaign) REFERENCES rev_campaigns(tenant,id)
    );
    CREATE TABLE IF NOT EXISTS rev_slots(
        tenant TEXT NOT NULL,packet TEXT NOT NULL,item TEXT NOT NULL,ordinal INTEGER NOT NULL,
        flipped INTEGER NOT NULL, answer TEXT,PRIMARY KEY(tenant,packet,item),
        FOREIGN KEY(tenant,packet) REFERENCES rev_packets(tenant,id),
        FOREIGN KEY(tenant,item) REFERENCES rev_items(tenant,id)
    );
    CREATE INDEX IF NOT EXISTS rev_expert_queue ON rev_packets(tenant,expert,status);
    CREATE INDEX IF NOT EXISTS rev_item_slots ON rev_slots(tenant,item);
    CREATE INDEX IF NOT EXISTS rev_family ON rev_items(tenant,family);
    CREATE INDEX IF NOT EXISTS rev_target ON rev_items(tenant,sample,revision,state);
    CREATE TRIGGER IF NOT EXISTS rev_revoke_membership AFTER DELETE ON memberships
    WHEN OLD.role='expert'
    BEGIN
      UPDATE rev_packets SET status='revoked', updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
      WHERE tenant=OLD.tenant AND expert=OLD.user_id AND status IN ('invited','started');
    END;
    CREATE TRIGGER IF NOT EXISTS rev_change_membership AFTER UPDATE OF role ON memberships
    WHEN OLD.role='expert' AND NEW.role<>'expert'
    BEGIN
      UPDATE rev_packets SET status='revoked', updated_at=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
      WHERE tenant=OLD.tenant AND expert=OLD.user_id AND status IN ('invited','started');
    END;
    """)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if not any(
            col[1] == "return_reason"
            for col in db.execute("PRAGMA table_info(rev_items)")
        ):
            db.execute("ALTER TABLE rev_items ADD COLUMN return_reason TEXT")
            # The old single field on returned items contains the last return,
            # not a recoverable copy of the preceding arbitration rationale.
            db.execute(
                """UPDATE rev_items SET return_reason=decision_reason
                   WHERE state='needs_evidence' AND decision_reason IS NOT NULL"""
            )


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Correction(StrictBody):
    score: float | None = Field(None, ge=0, le=100, strict=True)
    uncertainty: float | None = Field(None, ge=0, le=1, strict=True)
    reason: str = Field(min_length=1, max_length=240)
    revision: int = Field(ge=1)


class Selection(StrictBody):
    q: str = Field("", max_length=160)
    tag: str = Field("", max_length=160)
    min_turns: int = Field(0, ge=0)
    source: Literal["priority", "business"] = "priority"
    direction: Literal["", "higher", "lower"] = ""
    corrections: dict[str, Correction] = Field(default_factory=dict, max_length=50)


class Plan(StrictBody):
    reissue_item: str | None = Field(None, min_length=1, max_length=128)
    evidence_for: str | None = Field(None, min_length=1, max_length=128)
    reissue_for: str | None = Field(None, min_length=1, max_length=128)
    selection: Selection | None = None
    title: str = Field(min_length=1, max_length=80)
    kind: str = Field(pattern="^(label|rating)$")
    samples: list[str] = Field(min_length=1, max_length=50)
    experts: list[str] = Field(min_length=1, max_length=100)
    threshold: float = Field(80, ge=0, le=100)
    hours: int = Field(48, ge=1, le=720)


class Publish(Plan):
    digest: str = Field(min_length=64, max_length=64)
    operation: str = Field(min_length=8, max_length=128)


class AnswerSheet(StrictBody):
    revision: int = Field(ge=0)
    position: int = Field(0, ge=0)
    answers: dict[str, Any] = Field(max_length=50)
    operation: str = Field("", max_length=128)


class Decision(StrictBody):
    action: str = Field(pattern="^(independent|resolve|freeze|accept|return)$")
    answer: dict | None = None
    reason: str = Field(default="", max_length=1500)
    review_version: str | None = Field(default=None, min_length=64, max_length=64)


class CampaignAction(StrictBody):
    action: str = Field(pattern="^(remind|revoke|reassign)$")
    packet: str = ""
    # Explicit confirmation is required before changing the scope of a sheet.
    retained_items: list[str] | None = Field(None, min_length=1, max_length=50)
    expert: str = ""
    # Older integrations send unconditional actions. The workbench pins the
    # invitation set shown when the operator chose the action.
    expected: (
        dict[str, Literal["invited", "started", "stale", "revoked", "declined"]] | None
    ) = Field(None, max_length=100)


def _only(u, *roles):
    require(u, *roles)
    check(not u.get("is_agent"), "此操作需要本人授权身份。", 403)


def _one(db, sql, args):
    row = db.execute(sql, args).fetchone()
    check(row is not None, NOT_FOUND, 404)
    return dict(row)


def _members(db, t, role):
    return [
        dict(r)
        for r in db.execute(
            """SELECT u.id,u.name FROM memberships m JOIN users u ON u.id=m.user_id
           WHERE m.tenant=? AND m.role=? AND u.active=1 ORDER BY u.id""",
            (t, role),
        )
    ]


def _stamp(hours):
    return (datetime.fromisoformat(now()) + timedelta(hours=hours)).isoformat()


def _config(sample):
    return sample["meta"] if isinstance(sample.get("meta"), dict) else {}


def _source_family(sample):
    return str(_config(sample).get("family") or sample["id"])


def _samples(db, t, ids):
    """Load only requested snapshots, but honor holdouts anywhere in this tenant."""
    selected = list(dict.fromkeys(ids))
    if not selected:
        return {}
    rows = db.execute(
        f"""SELECT id,title,turns,score,uncertainty,tags,revision,chat,outputs,meta FROM samples
            WHERE {VISIBLE_SAMPLES} AND id IN (SELECT value FROM json_each(:ids))""",
        {"tenant": t, "ids": dump(selected)},
    )
    return {r["id"]: sample_dict(r) for r in rows}


def _form(s, kind):
    """Immutable, minimally disclosed snapshot. Never pass source metadata through."""
    meta = _config(s)
    cutoff = meta.get("cutoff")
    check(type(cutoff) is int and cutoff > 0, "请先配置可见检查点。")
    fields = meta.get("fields") or ["预期结果"]
    check(
        isinstance(fields, list)
        and 1 <= len(fields) <= 12
        and all(
            isinstance(x, str)
            and x.strip()
            and len(x) <= 60
            and x not in {"__proto__", "constructor", "prototype"}
            for x in fields
        )
        and len(fields) == len(set(fields)),
        "标注字段配置无效，请修复样本后重试。",
    )
    messages = []
    for i, m in enumerate(s["chat"]):
        n = m.get("turn")
        if (
            type(n) is not int
            or not 0 < n <= cutoff
            or m.get("role") not in ("assistant", "user")
        ):
            continue
        if n == cutoff and m["role"] != "user":
            continue
        if not isinstance(m.get("text"), str) or not m["text"].strip():
            continue
        messages.append(
            {"key": f"m{i}", "turn": n, "speaker": m["role"], "text": m["text"]}
        )
    check(
        any(m["turn"] == cutoff and m["speaker"] == "user" for m in messages),
        "检查点没有可展示的用户消息，请先补证。",
    )
    focus = [
        m["key"] for m in messages if m["turn"] in (1, 3) or m["turn"] >= cutoff - 3
    ]
    result = {
        "messages": messages,
        "fields": fields,
        "cutoff": cutoff,
        "focus": focus,
        "complete": meta.get("complete") is True,
        "prompt": str(meta.get("question") or "根据以上材料，应该得出什么结果？"),
    }
    if kind == "rating":
        outputs = s.get("outputs")
        check(
            isinstance(outputs, list)
            and len(outputs) == 2
            and all(isinstance(v, str) and v.strip() for v in outputs),
            "该样本缺少两份可供盲评的输出。",
        )
        result.update(
            outputs=outputs, fields=[], prompt="根据对话，分别评价两份匿名回复。"
        )
    check(
        len(compact(result).encode()) <= 512000,
        "题面超出可安全展示的范围，请先划分受控片段。",
    )
    return result


def require_current_gold(db, sample, gold):
    """A replacement answer may reuse labels only on the same blind input."""
    evidence = load(gold["evidence"], [])
    if not gold["source"].startswith("campaign") and not any(
        isinstance(a, dict) and "snapshot" in a for a in evidence
    ):
        # Original built-in examples have no questionnaire snapshot.
        return
    item = db.execute(
        """SELECT family,snapshot_hash FROM rev_items
            WHERE tenant=? AND campaign=? AND sample=? AND gold_id=? AND state='frozen'""",
        (gold["tenant"], gold["source"], sample["id"], gold["id"]),
    ).fetchone()
    message = "原始诉求、题面或证据来源已变化，请重新核对并冻结金标。"
    check(item and item["family"] == _source_family(sample), message, 409)
    try:
        snapshot = digest(_form(sample, "label"))
    except HTTPException as exc:
        raise HTTPException(409, message) from exc
    check(
        item["snapshot_hash"] == snapshot
        and evidence
        and all(
            isinstance(a, dict) and a.get("snapshot") == snapshot for a in evidence
        ),
        message,
        409,
    )


def _origins(s, selector):
    """Intersect active filters while preserving the distinct reasons for each hit."""
    hits = []
    term = selector.q.strip().casefold()
    if term:
        values = [
            s["title"],
            s["id"],
            *s["tags"],
            *(m.get("text", "") for m in s.get("chat", [])),
        ]
        if not any(term in str(v).casefold() for v in values):
            return []
        hits.append({"kind": "search", "query": selector.q.strip()})
    if selector.min_turns or selector.tag:
        if (
            s["turns"] < selector.min_turns
            or selector.tag
            and selector.tag not in s["tags"]
        ):
            return []
        hits.append(
            {"kind": "rule", "min_turns": selector.min_turns, "tag": selector.tag}
        )
    return hits or [{"kind": "manual"}]


def _candidate(s, threshold, selection=None):
    selector = selection or Selection()
    business = selector.source == "business"
    raw = _config(s).get("business_score") if business else s["score"]
    uncertainty = s["uncertainty"]
    fix = selector.corrections.get(s["id"])

    def valid(x, maximum):
        return type(x) in (int, float) and 0 <= x <= maximum

    if fix:
        check(fix.revision == s["revision"], "评分依据已更新，请刷新后核对。", 409)
        check(
            fix.reason.strip()
            and (fix.score is not None or fix.uncertainty is not None),
            "请注明补录依据及数值。",
        )
        if fix.score is not None:
            check(not valid(raw, 100), "有效分数不可在分发时改写。")
            raw = fix.score
        if fix.uncertainty is not None:
            check(not valid(uncertainty, 1), "有效不确定性不可在分发时改写。")
            uncertainty = fix.uncertainty
    raw = raw if valid(raw, 100) else None
    uncertainty = uncertainty if valid(uncertainty, 1) else None
    direction = selector.direction if business else "higher"
    score = (
        (100 - raw if direction == "lower" else raw)
        if direction and raw is not None
        else None
    )
    blocked = []
    if not direction:
        blocked.append("direction")
    if raw is None:
        blocked.append("score")
    if uncertainty is None:
        blocked.append("uncertainty")
    count, reason = route(score, uncertainty, threshold)
    if blocked:
        count = 0
        reason = "请校验" + "、".join(
            {
                "direction": "业务评分方向",
                "score": "业务评分" if business else "优先分",
                "uncertainty": "不确定性",
            }[k]
            for k in blocked
        )
    record = {
        "source": selector.source,
        "direction": direction,
        "raw": raw,
        "priority": score,
        "threshold": threshold,
        "uncertainty": uncertainty,
        "version": 1,
        "origins": _origins(s, selector),
    }
    if fix:
        record["correction"] = fix.model_dump()
    return {
        **{k: s[k] for k in ("id", "title", "turns", "tags", "revision")},
        "count": count,
        "reason": reason,
        "score": score,
        "uncertainty": uncertainty,
        "blocked": blocked,
        "selection": record,
        "cutoff": _config(s).get("cutoff"),
        "complete": _config(s).get("complete") is True,
    }


@router.get("/candidates")
def candidates(
    q: str = Query("", max_length=160),
    min_turns: int = Query(0, ge=0),
    tag: str = Query("", max_length=160),
    source: Literal["priority", "business"] = "priority",
    direction: Literal["", "higher", "lower"] = "",
    threshold: float = Query(80, ge=0, le=100),
    u=U,
    db=DB,
):
    _only(u, "fde")
    rows = []
    selector = Selection(
        q=q, tag=tag, min_turns=min_turns, source=source, direction=direction
    )
    term = q.strip().casefold()
    columns = "id,title,turns,score,uncertainty,tags,revision,meta"
    if term:
        columns += ",chat"
    pool = db.execute(
        f"SELECT {columns} FROM samples WHERE {VISIBLE_SAMPLES}",
        {"tenant": u["tenant"]},
    )
    tags = set()
    for row in pool:
        s = sample_dict(row)
        tags.update(s["tags"])
        candidate = _candidate(s, threshold, selector)
        if candidate["selection"]["origins"]:
            rows.append(candidate)
    rows.sort(key=lambda s: (-(s["score"] or 0), s["id"]))
    return {
        "items": rows,
        "tags": sorted(tags),
        "experts": _members(db, u["tenant"], "expert"),
    }


class Repair(StrictBody):
    selection: Selection
    threshold: float = Field(80, ge=0, le=100)


@router.post("/samples/{sample_id}/check-score")
def check_score(sample_id: str, data: Repair, u=U, db=DB):
    _only(u, "fde")
    s = _samples(db, u["tenant"], [sample_id]).get(sample_id)
    check(s, NOT_FOUND, 404)
    check(set(data.selection.corrections) == {sample_id}, "仅能校验当前样本。")
    return _candidate(s, data.threshold, data.selection)


@router.get("/samples/{sample_id}")
def inspect_sample(sample_id: str, u=U, db=DB):
    _only(u, "fde")
    s = _samples(db, u["tenant"], [sample_id]).get(sample_id)
    check(s, NOT_FOUND, 404)
    return {
        **_candidate(s, 80),
        "messages": [
            {k: m.get(k) for k in ("turn", "role", "text")}
            for m in s["chat"]
            if m.get("role") in ("user", "assistant")
        ],
        "question": _config(s).get("question"),
    }


def _exposed(db, t, family):
    rows = db.execute(
        """SELECT DISTINCT p.expert FROM rev_slots x
        JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
        JOIN rev_items i ON i.tenant=x.tenant AND i.id=x.item
        JOIN rev_campaigns c ON c.tenant=p.tenant AND c.id=p.campaign
        WHERE x.tenant=? AND i.family=? AND
        (p.claimed_at IS NOT NULL OR (p.status='invited' AND c.expires_at>? AND c.revoked_at IS NULL))""",
        (t, family, now()),
    )
    return {r["expert"] for r in rows}


# Rehearsals and issuance must agree on actual slot membership, even when
# other questions on a withdrawn sheet still have invited experts.
_LIVE_TARGET = """c.revoked_at IS NULL AND c.expires_at>:at AND i.state IN ('collecting','disputed','arbitrating','ready','adjudicated')
            AND EXISTS (SELECT 1 FROM rev_slots x JOIN rev_packets p ON p.tenant=x.tenant AND x.packet=p.id
            WHERE x.tenant=i.tenant AND x.item=i.id AND p.status IN ('invited','started','submitted'))"""


def _plan(data, u, db):
    t = u["tenant"]
    title = short_text(data.title, 80, True)
    check(len(set(data.experts)) == len(data.experts), "专家不可重复。")
    experts = {e["id"]: e["name"] for e in _members(db, t, "expert")}
    check(
        set(data.experts) <= experts.keys() and u["id"] not in data.experts,
        "受邀人必须是本租户独立专家。",
    )
    pool = _samples(db, t, data.samples)
    arbiters, owners = _members(db, t, "arbiter"), _members(db, t, "owner")
    check(owners, "请先为当前租户配置金标负责人。", 409)
    if data.selection:
        check(
            set(data.selection.corrections) <= set(data.samples),
            "补录只能用于所选样本。",
        )
    plan = {
        "tenant": t,
        "creator": u["id"],
        "title": title,
        "hours": data.hours,
        "kind": data.kind,
        "threshold": data.threshold,
        "arbiter": arbiters[0]["id"] if arbiters else "",
        "owner": owners[0]["id"],
        "items": [],
    }
    if data.reissue_item:
        original = _one(
            db,
            f"""SELECT i.*,c.kind,c.revoked_at,c.expires_at,
                (SELECT count(*) FROM rev_items r WHERE r.tenant=i.tenant AND r.campaign=i.campaign) item_count
                FROM rev_items i JOIN rev_campaigns c ON c.tenant=i.tenant AND c.id=i.campaign
                WHERE i.tenant=:tenant AND i.id=:item AND c.creator=:creator AND {_VISIBLE_CAMPAIGN}""",
            {"tenant": t, "creator": u["id"], "item": data.reissue_item},
        )
        sample = pool.get(original["sample"])
        statuses = [
            r[0]
            for r in db.execute(
                """SELECT p.status FROM rev_slots x JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
               WHERE x.tenant=? AND x.item=?""",
                (t, original["id"]),
            )
        ]
        check(
            not data.reissue_for
            and not data.evidence_for
            and data.samples == [original["sample"]]
            and data.kind == original["kind"]
            and sample
            and sample["revision"] > original["revision"]
            and not original["revoked_at"]
            and original["expires_at"] > now()
            and original["state"] == "collecting"
            and original["id"] not in _displaced_items(db, t, u["id"])
            and (original["item_count"] > 1 or "submitted" in statuses)
            and not {"invited", "started"}.intersection(statuses),
            "仅可为未收齐且已撤回未交邀请的原题单独发起新版，请刷新后核对。",
            409,
        )
        plan["reissue_item"] = original["id"]
    if data.reissue_for:
        old = _campaign(db, t, u["id"], data.reissue_for)
        args = (t, old["id"])
        originals = db.execute(
            "SELECT id,sample,revision FROM rev_items WHERE tenant=? AND campaign=?",
            args,
        ).fetchall()
        sample = pool.get(originals[0]["sample"]) if len(originals) == 1 else None
        check(
            not data.evidence_for
            and sample
            and data.samples == [originals[0]["sample"]]
            and originals[0]["id"] not in _displaced_items(db, t, u["id"])
            and data.kind == old["kind"]
            and sample["revision"] > originals[0]["revision"]
            and not db.execute(
                """SELECT 1 FROM rev_packets WHERE tenant=? AND campaign=?
                AND status NOT IN ('revoked','replaced')""",
                args,
            ).fetchone()
            and not db.execute(
                "SELECT 1 FROM events WHERE tenant=? AND resource=? AND action='reviews.reissue'",
                args,
            ).fetchone(),
            "仅可为已撤回全部邀请、无人交卷的单题活动重发同类新版，请刷新后核对。",
            409,
        )
        plan["reissue_for"] = old["id"]
    if data.evidence_for:
        original = _one(
            db,
            f"""SELECT i.*,c.kind FROM rev_items i JOIN rev_campaigns c
             ON c.tenant=i.tenant AND c.id=i.campaign WHERE i.tenant=:tenant
             AND i.id=:item AND c.creator=:creator AND {_VISIBLE_CAMPAIGN}""",
            {"tenant": t, "creator": u["id"], "item": data.evidence_for},
        )
        sample = pool.get(original["sample"])
        check(
            data.samples == [original["sample"]]
            and data.kind == original["kind"]
            and original["state"]
            in ("needs_evidence", "ready", "disputed", "arbitrating", "adjudicated")
            and sample
            and sample["revision"] > original["revision"]
            and _can_replace(
                load(original["form"]), _form(sample, data.kind), original["state"]
            ),
            "请先补齐同一原题的可见材料，更新样本版本后再预览。",
            409,
        )
        plan["evidence_for"] = data.evidence_for
    load_count = dict.fromkeys(data.experts, 0)
    busy = {}
    for sid in dict.fromkeys(data.samples):
        s = pool.get(sid)
        check(s, NOT_FOUND, 404)
        candidate = _candidate(s, data.threshold, data.selection)
        check(
            candidate["selection"]["origins"], "样本不再符合检索条件，请重新选样。", 409
        )
        count = candidate["count"]
        check(count, f"{sid} · {candidate['reason']}，请重新选样。")
        check(
            not db.execute(
                f"""SELECT 1 FROM rev_items i JOIN rev_campaigns c
            ON c.tenant=i.tenant AND c.id=i.campaign
            WHERE i.tenant=:tenant AND i.sample=:sample AND i.revision=:revision AND c.kind=:kind
            AND {_LIVE_TARGET}""",
                {
                    "tenant": t,
                    "sample": sid,
                    "revision": s["revision"],
                    "kind": data.kind,
                    "at": now(),
                },
            ).fetchone(),
            "相同目标已有进行中的任务，请在回收页查看。",
            409,
        )
        family = _source_family(s)
        if family not in busy:
            busy[family] = _exposed(db, t, family)
        eligible = [e for e in data.experts if e not in busy[family]]
        selected = sorted(eligible, key=load_count.get)[:count]
        check(
            len(selected) == count,
            f"样本 {sid} 需要 {count} 位未接触同源题目的专家，请增加专家或调整选样。",
            409,
        )
        for expert in selected:
            load_count[expert] += 1
        busy[family].update(selected)
        form = _form(s, data.kind)
        plan["items"].append(
            {
                "sample": sid,
                "revision": s["revision"],
                "family": family,
                "assigned": selected,
                "selection": candidate["selection"],
                "form": form,
                "snapshot_hash": digest(form),
            }
        )
    return plan


@router.post("/preview")
def preview(data: Plan, u=U, db=DB):
    _only(u, "fde")
    plan = _plan(data, u, db)
    return {
        "digest": digest(plan),
        "awaiting_arbiter": not plan["arbiter"],
        "items": [
            {
                "sample": row["sample"],
                "revision": row["revision"],
                "assigned": row["assigned"],
                "selection": row["selection"],
                "form": project(row["form"], False),
            }
            for row in plan["items"]
        ],
    }


def _create_packet(db, t, cid, expert, items):
    pid = uid("packet")
    db.execute(
        """INSERT INTO rev_packets(tenant,id,campaign,expert,token,status,updated_at)
                  VALUES(?,?,?,?,?,'invited',?)""",
        (t, pid, cid, expert, secrets.token_urlsafe(30), now()),
    )
    for i, item_id in enumerate(items):
        db.execute(
            "INSERT INTO rev_slots(tenant,packet,item,ordinal,flipped) VALUES(?,?,?,?,?)",
            (t, pid, item_id, i, secrets.randbelow(2)),
        )
    return pid


@router.post("/campaigns")
def publish(data: Publish, u=U, db=DB):
    _only(u, "fde")
    t, creator = u["tenant"], u["id"]
    request_hash = digest(
        data.model_dump(
            exclude={
                k
                for k in ("selection", "evidence_for", "reissue_for", "reissue_item")
                if getattr(data, k) is None
            }
        )
    )
    previous = db.execute(
        "SELECT * FROM rev_campaigns WHERE tenant=? AND creator=? AND operation=?",
        (t, creator, data.operation),
    ).fetchone()
    if previous:
        check(previous["request_digest"] == request_hash, "重复操作的参数不一致。", 409)
        check(
            _campaign_visible(db, t, previous["id"]),
            "原活动已不可见，请重新核对分发范围。",
            409,
        )
        return {"id": previous["id"]}
    plan = _plan(data, u, db)
    check(data.digest == digest(plan), "指派、权限或题面已变化，请重新预览。", 409)
    cid = uid("campaign")
    db.execute(
        """INSERT INTO rev_campaigns(tenant,id,creator,title,kind,created_at,expires_at,
                  arbiter,owner,plan_digest,operation,request_digest) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            t,
            cid,
            creator,
            plan["title"],
            plan["kind"],
            now(),
            _stamp(plan["hours"]),
            plan["arbiter"],
            plan["owner"],
            data.digest,
            data.operation,
            request_hash,
        ),
    )
    roster: dict[str, list[str]] = {}
    for entry in plan["items"]:
        iid = uid("question")
        db.execute(
            """INSERT INTO rev_items(tenant,id,campaign,sample,revision,family,snapshot_hash,
                      form,required,state) VALUES(?,?,?,?,?,?,?,?,?,'collecting')""",
            (
                t,
                iid,
                cid,
                entry["sample"],
                entry["revision"],
                entry["family"],
                entry["snapshot_hash"],
                dump(entry["form"]),
                len(entry["assigned"]),
            ),
        )
        db.execute(
            "INSERT INTO rev_selection VALUES(?,?,?)",
            (t, iid, dump(entry["selection"])),
        )
        for eid in entry["assigned"]:
            roster.setdefault(eid, []).append(iid)
    for eid, items in roster.items():
        _create_packet(db, t, cid, eid, items)
    if data.reissue_item:
        # A new version has its own independent quorum. Retire only the old
        # unfilled slots. Its receipts and the rest of the campaign stay intact.
        check(
            db.execute(
                """UPDATE rev_items SET state='superseded' WHERE tenant=? AND id=? AND state='collecting'""",
                (t, data.reissue_item),
            ).rowcount
            == 1,
            "原题已变化，请重新核对。",
            409,
        )
        audit(
            db,
            u,
            "reviews.reissue_item",
            data.reissue_item,
            {"campaign": cid, "revision": plan["items"][0]["revision"]},
        )
    if data.reissue_for:
        # Individual withdrawals keep a reassignable gap. Retire that gap only
        # in the same transaction as the explicitly confirmed replacement.
        db.execute(
            """UPDATE rev_campaigns SET revoked_at=coalesce(revoked_at,?)
               WHERE tenant=? AND creator=? AND id=?""",
            (now(), t, creator, data.reissue_for),
        )
        audit(db, u, "reviews.reissue", data.reissue_for, {"campaign": cid})
    audit(
        db,
        u,
        "reviews.dispatch",
        cid,
        {
            "items": len(plan["items"]),
            "packets": len(roster),
            "plan_digest": data.digest,
            **({"evidence_for": data.evidence_for} if data.evidence_for else {}),
        },
    )
    return {"id": cid}


# A survey is one frozen selection. A packet may contain only a subset of
# its items, so matching the current packet alone leaves orphaned assignments.
# "c" is always the tenant-scoped campaign in the enclosing query.
_VISIBLE_CAMPAIGN = f"""NOT EXISTS (
    SELECT 1 FROM rev_items scope
    WHERE scope.tenant=:tenant AND scope.campaign=c.id AND NOT EXISTS (
        SELECT 1 FROM samples WHERE {VISIBLE_SAMPLES} AND id=scope.sample
        AND coalesce(nullif(json_extract(meta,'$.family'),''),id)=scope.family
    )
)"""


def _campaign_visible(db, tenant, cid):
    return (
        db.execute(
            f"""SELECT 1 FROM rev_campaigns c
        WHERE c.tenant=:tenant AND c.id=:id AND {_VISIBLE_CAMPAIGN}""",
            {"tenant": tenant, "id": cid},
        ).fetchone()
        is not None
    )


def _matches_question(sample, item, kind):
    if (
        not sample
        or sample["revision"] != item["revision"]
        or _source_family(sample) != item["family"]
    ):
        return False
    try:
        return digest(_form(sample, kind)) == item["snapshot_hash"]
    except HTTPException as exc:
        # A corrected source can cease to be a valid questionnaire.
        if exc.status_code not in (409, 422):
            raise
        return False


def _stale_packets(db, tenant, *, creator=None, expert=None, campaign=None):
    """One stale question invalidates its whole sheet, not another expert's sheet."""
    records = db.execute(
        """SELECT p.id packet,i.id,i.sample,i.revision,i.family,i.snapshot_hash,c.kind
            FROM rev_packets p
            JOIN rev_campaigns c ON c.tenant=p.tenant AND c.id=p.campaign
            JOIN rev_slots x ON x.tenant=p.tenant AND x.packet=p.id
            JOIN rev_items i ON i.tenant=p.tenant AND i.id=x.item
            WHERE p.tenant=:tenant AND (p.status IN ('invited','started')
                OR (:creator IS NOT NULL AND p.status IN ('revoked','declined')))
            AND c.revoked_at IS NULL AND c.expires_at>:at
            AND (:creator IS NULL OR c.creator=:creator)
            AND (:expert IS NULL OR p.expert=:expert)
            AND (:campaign IS NULL OR c.id=:campaign)""",
        {
            "tenant": tenant,
            "creator": creator,
            "expert": expert,
            "campaign": campaign,
            "at": now(),
        },
    ).fetchall()
    pool = _samples(db, tenant, (r["sample"] for r in records))
    checks = {}
    stale = set()
    for row in records:
        if row["id"] not in checks:
            checks[row["id"]] = _matches_question(
                pool.get(row["sample"]), row, row["kind"]
            )
        if not checks[row["id"]]:
            stale.add(row["packet"])
    return stale


def _independent_reviewer(person):
    """Internal SQL expressions only. Use the same exclusions for work and its blockers."""
    return f"""c.creator<>{person}
        AND NOT EXISTS(SELECT 1 FROM rev_arbiter_history h WHERE h.tenant=i.tenant
                       AND h.item=i.id AND h.prior={person} AND h.prior_judgement IS NOT NULL)
        AND NOT EXISTS(SELECT 1 FROM rev_slots x JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
                       WHERE x.tenant=i.tenant AND x.item=i.id AND p.expert={person})"""


def _review_blockers(db, tenant, *, creator=None):
    """Sealed submissions remain receipts, even if review of this snapshot is now blocked."""
    rows = db.execute(
        f"""SELECT i.id,i.sample,i.revision,i.family,i.snapshot_hash,i.campaign,i.state,c.kind,c.owner,
        CASE WHEN :creator IS NULL THEN 0
             WHEN c.owner=coalesce(a.assignee,c.arbiter) THEN 1
             WHEN i.state IN ('ready','adjudicated') THEN NOT ({_independent_reviewer("c.owner")})
             ELSE NOT ({_independent_reviewer("coalesce(a.assignee,c.arbiter)")})
        END AS independence_conflict
        FROM rev_items i JOIN rev_campaigns c ON c.tenant=i.tenant AND c.id=i.campaign
        LEFT JOIN rev_arbiter_history a ON a.tenant=i.tenant AND a.item=i.id
            AND a.seq=(SELECT max(h.seq) FROM rev_arbiter_history h WHERE h.tenant=i.tenant AND h.item=i.id)
        WHERE i.tenant=:tenant AND i.state IN ('disputed','arbitrating','ready','adjudicated')
        AND (:creator IS NULL OR c.creator=:creator) AND {_VISIBLE_CAMPAIGN}""",
        {"tenant": tenant, "creator": creator},
    ).fetchall()
    pool = _samples(db, tenant, (r["sample"] for r in rows))
    changed = {
        r["id"]
        for r in rows
        if not _matches_question(pool.get(r["sample"]), r, r["kind"])
    }
    # Only the creator sees blocked reviews. A new tenant owner cannot take
    # over another person's sealed work, and stale sources need evidence first.
    if creator is None:
        return changed, {}, set()
    conflicts = {
        r["id"] for r in rows if r["id"] not in changed and r["independence_conflict"]
    }
    owners = {r["id"] for r in _members(db, tenant, "owner")}
    awaiting_owner = {
        r["id"]: r["campaign"]
        for r in rows
        if r["state"] in ("ready", "adjudicated")
        and r["id"] not in changed
        and (r["owner"] not in owners or r["id"] in conflicts)
    }
    return changed, awaiting_owner, conflicts


def _can_replace(before, after, state):
    if not after.get("complete"):
        return False
    if any(
        before.get(k) != after.get(k) for k in ("prompt", "fields", "cutoff", "outputs")
    ):
        return False

    def request(form):
        return [m["text"] for m in form["messages"] if m["turn"] == form["cutoff"]]

    if request(before) != request(after):
        return False
    if state != "needs_evidence":
        return True

    # Source array indexes are citation keys, not new evidence. Neither
    # deleting context nor inserting invisible messages supplements a return.
    def visible(form):
        return {(m["turn"], m["speaker"], m["text"].strip()) for m in form["messages"]}

    return bool(visible(after) - visible(before))


def _evidence_links(db, tenant, creator, changed):
    """Only the creator can acknowledge a later, independently reviewed version.

    Re-evaluate both whole campaigns and the current source on every read. A
    historical acknowledgement never makes an old answer or gold valid again.
    """
    rows = db.execute(
        f"""WITH visible AS (
            SELECT c.id,c.kind FROM rev_campaigns c
            WHERE c.tenant=:tenant AND c.creator=:creator AND {_VISIBLE_CAMPAIGN}
        )
        SELECT a.id original,a.form prior,a.state prior_state,b.id,b.campaign,b.sample,
               b.revision,b.family,b.form,b.snapshot_hash,n.kind,l.confirmed_at
        FROM rev_items a JOIN visible o ON o.id=a.campaign
        JOIN samples s ON s.tenant=a.tenant AND s.id=a.sample AND s.revision>a.revision
        JOIN rev_items b ON b.tenant=a.tenant AND b.sample=a.sample AND b.revision=s.revision
            AND b.family=a.family AND b.rowid>a.rowid
        JOIN visible n ON n.id=b.campaign AND n.kind=o.kind
        LEFT JOIN rev_evidence_links l ON l.tenant=a.tenant AND l.original=a.id AND l.successor=b.id
        WHERE a.tenant=:tenant AND (a.state='needs_evidence' OR a.id IN (SELECT value FROM json_each(:changed)))
          AND b.reviewed_at IS NOT NULL AND (
            (n.kind='rating' AND b.state='accepted') OR
            (n.kind='label' AND b.state='frozen' AND EXISTS (
                SELECT 1 FROM gold g WHERE g.tenant=b.tenant AND g.id=b.gold_id
                AND g.sample_id=b.sample AND g.source=b.campaign)))
        ORDER BY b.rowid DESC""",
        {"tenant": tenant, "creator": creator, "changed": dump(sorted(changed))},
    ).fetchall()
    pool = _samples(db, tenant, (r["sample"] for r in rows))
    links = {}
    for row in rows:
        original = row["original"]
        if original in links or not _matches_question(
            pool.get(row["sample"]), row, row["kind"]
        ):
            continue
        before, after = load(row["prior"]), load(row["form"])
        if not _can_replace(before, after, row["prior_state"]):
            continue
        links[original] = {
            "campaign": row["campaign"],
            "item": row["id"],
            "revision": row["revision"],
            "confirmed": row["confirmed_at"] is not None,
        }
    return links


def summary(db, tenant):
    if not db.execute(
        "SELECT 1 FROM rev_campaigns WHERE tenant=? LIMIT 1", (tenant,)
    ).fetchone():
        return dict(campaigns=0, submitted=0, pending=0, conflicts=0)
    changed, _, _ = _review_blockers(db, tenant)
    row = db.execute(
        f"""SELECT count(DISTINCT c.id) AS campaigns,
          count(CASE WHEN p.status='submitted' THEN 1 END) AS submitted,
          count(CASE WHEN p.status IN ('invited','started') AND c.revoked_at IS NULL
                         AND c.expires_at>:at AND p.id NOT IN (SELECT value FROM json_each(:stale)) THEN 1 END) AS pending,
          count(DISTINCT CASE WHEN i.state IN ('disputed','arbitrating')
                         AND i.id NOT IN (SELECT value FROM json_each(:changed)) THEN i.id END) AS conflicts
        FROM rev_campaigns c
        JOIN rev_items i ON i.tenant=:tenant AND i.campaign=c.id
        JOIN rev_slots x ON x.tenant=:tenant AND x.item=i.id
        JOIN rev_packets p ON p.tenant=:tenant AND p.id=x.packet
        WHERE c.tenant=:tenant AND {_VISIBLE_CAMPAIGN}""",
        {
            "tenant": tenant,
            "at": now(),
            "stale": dump(sorted(_stale_packets(db, tenant))),
            "changed": dump(sorted(changed)),
        },
    ).fetchone()
    return dict(row)


_SAME_VERSION_SUCCESSOR = """EXISTS (
    SELECT 1 FROM rev_items newer JOIN rev_campaigns c
    ON c.tenant=newer.tenant AND c.id=newer.campaign
    WHERE newer.tenant=old.tenant AND newer.sample=old.sample
    AND newer.revision=old.revision AND c.kind=original.kind AND newer.rowid>old.rowid)"""


def _displaced_items(db, tenant, creator):
    """A newer issue permanently closes empty slots, never live work or receipts."""
    return {
        row["id"]
        for row in db.execute(
            f"""SELECT old.id FROM rev_items old JOIN rev_campaigns original
            ON original.tenant=old.tenant AND original.id=old.campaign
            WHERE old.tenant=? AND original.creator=? AND old.state='collecting'
            AND NOT EXISTS (SELECT 1 FROM rev_slots x JOIN rev_packets p
              ON p.tenant=x.tenant AND p.id=x.packet WHERE x.tenant=old.tenant
              AND x.item=old.id AND p.status IN ('invited','started','submitted'))
            AND {_SAME_VERSION_SUCCESSOR}""",
            (tenant, creator),
        )
    }


def creator_work(db, tenant, creator):
    """Count assignments, including unfilled slots, for the caller's own queue."""
    fields = ("submitted", "pending", "shortfall", "conflicts", "missing_evidence")
    # The existing unique (tenant, creator, operation) index proves an empty
    # queue without preparing the item, evidence and packet queries.
    if not db.execute(
        "SELECT 1 FROM rev_campaigns WHERE tenant=? AND creator=? LIMIT 1",
        (tenant, creator),
    ).fetchone():
        return dict(
            dict.fromkeys(fields, 0),
            focus=None,
            campaigns=0,
            awaiting_owner=0,
            owner_focus=None,
        )
    changed, awaiting_owner, _ = _review_blockers(db, tenant, creator=creator)
    links = _evidence_links(db, tenant, creator, changed)
    # Group by item first. A reissued packet may leave multiple historical
    # slots for the same question, but the original requirement counts once.
    rows = db.execute(
        f"""WITH items AS (
          SELECT c.id, c.expires_at,
            c.revoked_at IS NULL AND c.expires_at>:at AS active,
            CASE WHEN i.state='superseded' OR i.id IN (SELECT value FROM json_each(:displaced)) THEN 0 ELSE i.required END AS required, i.state IN ('disputed','arbitrating')
                AND i.id NOT IN (SELECT value FROM json_each(:changed)) AS conflict,
            (i.state='needs_evidence' OR i.id IN (SELECT value FROM json_each(:changed)))
                AND i.id NOT IN (SELECT value FROM json_each(:resolved)) AS missing,
            count(*) FILTER (WHERE p.status='submitted') AS received,
            count(*) FILTER (WHERE p.status IN ('invited','started')
              AND p.id NOT IN (SELECT value FROM json_each(:stale))) AS outstanding
          FROM rev_campaigns c
          JOIN rev_items i ON i.tenant=:tenant AND i.campaign=c.id
          JOIN rev_slots x ON x.tenant=:tenant AND x.item=i.id
          JOIN rev_packets p ON p.tenant=:tenant AND p.id=x.packet
          WHERE c.tenant=:tenant AND c.creator=:creator AND {_VISIBLE_CAMPAIGN}
          GROUP BY c.id,i.id)
        SELECT id, sum(received) AS submitted, sum(conflict) AS conflicts,
               sum(missing) AS missing_evidence, sum(active * outstanding) AS pending,
               sum(active * max(0,required-received-outstanding)) AS shortfall
        FROM items GROUP BY id
        ORDER BY pending>0 DESC, shortfall>0 DESC, conflicts>0 DESC, missing_evidence>0 DESC, expires_at, id""",
        {
            "tenant": tenant,
            "creator": creator,
            "at": now(),
            "stale": dump(sorted(_stale_packets(db, tenant, creator=creator))),
            "displaced": dump(sorted(_displaced_items(db, tenant, creator))),
            "changed": dump(sorted(changed)),
            "resolved": dump([k for k, v in links.items() if v["confirmed"]]),
        },
    ).fetchall()
    result = {key: sum(row[key] for row in rows) for key in fields}
    blocked_campaigns = set(awaiting_owner.values())
    owner_focus = next(
        (row["id"] for row in rows if row["id"] in blocked_campaigns), None
    )
    focus = next(
        (
            row["id"]
            for row in rows
            if row["pending"]
            or row["shortfall"]
            or row["conflicts"]
            or row["missing_evidence"]
        ),
        owner_focus,
    )
    return dict(
        result,
        focus=focus,
        campaigns=len(rows),
        awaiting_owner=len(awaiting_owner),
        owner_focus=owner_focus,
    )


@router.get("/summary")
def summary_view(request: Request, u=U, db=DB):
    """Fixed projection only. A caller cannot vary filters to infer membership."""
    _only(u, "fde_summary")
    check(not request.query_params, "汇总视图不接受筛选条件。", 403)
    return summary(db, u["tenant"])


def _state(packet, expires):
    if packet["status"] in ("invited", "started") and expires <= now():
        return "expired"
    return packet["status"]


def _campaign(db, t, creator, cid):
    return _one(
        db,
        f"""SELECT c.* FROM rev_campaigns c WHERE c.tenant=:tenant
        AND c.creator=:creator AND c.id=:id AND {_VISIBLE_CAMPAIGN}""",
        {"tenant": t, "creator": creator, "id": cid},
    )


def _assigned(db, t, iid, initial):
    row = db.execute(
        "SELECT assignee FROM rev_arbiter_history WHERE tenant=? AND item=? ORDER BY seq DESC LIMIT 1",
        (t, iid),
    ).fetchone()
    return row[0] if row else initial


@router.post("/campaigns/{cid}/items/{iid}/assign-arbiter")
def assign_arbiter(cid: str, iid: str, u=U, db=DB):
    _only(u, "fde")
    t = u["tenant"]
    c = _campaign(db, t, u["id"], cid)
    item = _one(
        db,
        "SELECT * FROM rev_items WHERE tenant=? AND campaign=? AND id=?",
        (t, cid, iid),
    )
    check(item["state"] in ("disputed", "arbitrating"), "当前没有待接手的争议。", 409)
    _fresh(db, t, [item], c["kind"])
    previous = _assigned(db, t, iid, c["arbiter"])
    active = [
        row["id"]
        for row in db.execute(
            f"""SELECT u.id FROM rev_items i
            JOIN rev_campaigns c ON c.tenant=i.tenant AND c.id=i.campaign
            JOIN memberships m ON m.tenant=i.tenant AND m.role='arbiter'
            JOIN users u ON u.id=m.user_id AND u.active=1
            WHERE i.tenant=? AND i.id=? AND u.id<>c.owner
            AND {_independent_reviewer("u.id")} ORDER BY u.id""",
            (t, iid),
        )
    ]
    check(previous not in active, "已有有效仲裁员在处理。", 409)
    excluded = _exposed(db, t, item["family"])
    chosen = next((r for r in active if r not in excluded), None)
    check(chosen, "请由租户管理员添加独立仲裁员，再重试。争议仍在排队。", 409)
    seq = db.execute(
        "SELECT coalesce(max(seq),0)+1 FROM rev_arbiter_history WHERE tenant=? AND item=?",
        (t, iid),
    ).fetchone()[0]
    db.execute(
        "INSERT INTO rev_arbiter_history VALUES(?,?,?,?,?,?,?)",
        (t, iid, seq, chosen, previous, item["independent"], now()),
    )
    db.execute(
        "UPDATE rev_items SET state='disputed',independent=NULL WHERE tenant=? AND id=?",
        (t, iid),
    )
    audit(
        db,
        u,
        "reviews.assign_arbiter",
        iid,
        {"from": previous, "to": chosen, "revision": seq},
    )
    return {"state": "disputed", "revision": seq}


class EvidenceLink(StrictBody):
    successor: str = Field(min_length=1, max_length=128)


@router.post("/campaigns/{cid}/items/{iid}/reconcile")
def reconcile(cid: str, iid: str, data: EvidenceLink, u=U, db=DB):
    _only(u, "fde")
    t, creator = u["tenant"], u["id"]
    _campaign(db, t, creator, cid)
    _one(
        db,
        "SELECT id FROM rev_items WHERE tenant=? AND campaign=? AND id=?",
        (t, cid, iid),
    )
    changed, _, _ = _review_blockers(db, t, creator=creator)
    proof = _evidence_links(db, t, creator, changed).get(iid)
    check(
        proof and proof["item"] == data.successor,
        "补证依据未通过核验或已变化，请刷新后重试。",
        409,
    )
    if not proof["confirmed"]:
        db.execute(
            "INSERT INTO rev_evidence_links VALUES(?,?,?,?)",
            (t, iid, data.successor, now()),
        )
        audit(
            db,
            u,
            "reviews.reconcile",
            iid,
            {
                "campaign": cid,
                "successor": data.successor,
                "revision": proof["revision"],
            },
        )
    return {**proof, "confirmed": True}


def _retained(db, tenant, kind, items):
    """Eligible remainder in original sheet order, excluding later reissues."""
    current = _samples(db, tenant, (x["sample"] for x in items))
    displaced = {
        row["id"]
        for row in db.execute(
            f"""SELECT old.id FROM rev_items old JOIN rev_campaigns original
            ON original.tenant=old.tenant AND original.id=old.campaign
            WHERE old.tenant=? AND old.id IN (SELECT value FROM json_each(?))
            AND {_SAME_VERSION_SUCCESSOR}""",
            (tenant, dump([x["id"] for x in items])),
        )
    }
    return [
        x
        for x in items
        if x["state"] == "collecting"
        and x["id"] not in displaced
        and _matches_question(current.get(x["sample"]), x, kind)
    ]


def _detail(db, c, stale, changed, links, displaced, awaiting_owner, conflicts):
    t, cid = c["tenant"], c["id"]
    packets = db.execute(
        """SELECT p.id,p.expert,p.token,p.status,p.reminder_at,u.name,count(x.item) as count
        FROM rev_packets p JOIN users u ON u.id=p.expert
        JOIN rev_slots x ON x.tenant=p.tenant AND x.packet=p.id
        WHERE p.tenant=? AND p.campaign=? GROUP BY p.id ORDER BY p.rowid""",
        (t, cid),
    ).fetchall()
    visible = []
    for r in packets:
        row = dict(r)
        row["status"] = _state(row, c["expires_at"])
        if row["id"] in stale:
            row["question_changed"] = True
            if row["status"] in ("invited", "started"):
                row["status"] = "stale"
        if (
            row["status"] in ("revoked", "declined")
            and not c["revoked_at"]
            and c["expires_at"] > now()
            and (displaced or row["id"] in stale)
        ):
            slots = _slots(db, t, row["id"])
            if any(x["id"] in displaced for x in slots):
                row["displaced"] = True
            if row["count"] > 1 and (row.get("displaced") or row["id"] in stale):
                retained = _retained(db, t, c["kind"], slots)
                if 0 < len(retained) < row["count"]:
                    row["recoverable_items"] = [x["id"] for x in retained]
        if row["status"] not in ("invited", "started"):
            row.pop("token")
        visible.append(row)
    items = [
        dict(r)
        for r in db.execute(
            """SELECT i.id,i.sample,i.revision,i.state,i.required,sel.record,
        (SELECT revision FROM samples s WHERE s.tenant=i.tenant AND s.id=i.sample) AS current_revision,
        sum(CASE WHEN p.status IN ('invited','started') THEN 1 ELSE 0 END) AS unfinished,
        (SELECT assignee FROM rev_arbiter_history h WHERE h.tenant=i.tenant
            AND h.item=i.id ORDER BY seq DESC LIMIT 1) AS successor,
        sum(CASE WHEN p.status='submitted' THEN 1 ELSE 0 END) AS received
        FROM rev_items i JOIN rev_slots x ON x.tenant=i.tenant AND x.item=i.id
        LEFT JOIN rev_selection sel ON sel.tenant=i.tenant AND sel.item=i.id
        JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
        WHERE i.tenant=? AND i.campaign=? GROUP BY i.id ORDER BY i.rowid""",
            (t, cid),
        )
    ]
    available = {r["id"] for r in _members(db, t, "arbiter")}
    reviewers = {c["owner"], c["arbiter"]}
    for item in items:
        item["selection"] = load(item.pop("record"))
        revision, unfinished = item.pop("current_revision"), item.pop("unfinished")
        if item["id"] in displaced:
            item["displaced"] = True
        elif (
            item["state"] == "collecting"
            and revision > item["revision"]
            and (len(items) > 1 or item["received"])
        ):
            item["revision_changed"] = True
            if not unfinished and not c["revoked_at"] and c["expires_at"] > now():
                item["can_reissue"] = True
        assigned = item.pop("successor") or c["arbiter"]
        reviewers.add(assigned)
        if item["id"] in changed:
            item["question_changed"] = True
        if item["id"] in links:
            item["evidence"] = links[item["id"]]
        item["awaiting_owner"] = item["id"] in awaiting_owner
        item["awaiting_arbiter"] = (
            item["id"] not in changed
            and item["state"] in ("disputed", "arbitrating")
            and (assigned not in available or item["id"] in conflicts)
        )
        if item["id"] in conflicts:
            item["independence_conflict"] = True
    # Legacy rosters can themselves reveal a reviewer through an old invitation.
    for packet in visible:
        if packet["expert"] in reviewers and packet["status"] not in (
            "invited",
            "started",
        ):
            packet.pop("expert")
            packet["name"] = "历史指派"
    effective = [
        p for p in visible if p["status"] in ("invited", "started", "submitted")
    ]
    received = sum(i["received"] for i in items)
    required = sum(i["required"] for i in items)
    return {
        **{
            k: c[k]
            for k in (
                "id",
                "title",
                "kind",
                "created_at",
                "expires_at",
                "revoked_at",
                "operation",
            )
        },
        "items": items,
        "packets": visible,
        "required": required,
        "received": received,
        "effective": sum(p["count"] for p in effective),
        "effective_packets": len(effective),
        "submitted_packets": sum(p["status"] == "submitted" for p in visible),
        "shortfall": required
        - sum(p["count"] for p in effective)
        - sum(
            i["required"] - i["received"]
            for i in items
            if i["state"] == "superseded" or i.get("displaced")
        ),
        "review_report": _approved_report(db, t, cid, c["kind"], items),
    }


def _approved_report(db, t, cid, kind, items):
    """Only report an anonymous cohort after every item is terminal; no rolling differencing."""
    if kind != "rating" or any(
        i["state"] not in ("accepted", "needs_evidence") for i in items
    ):
        return None
    rows = db.execute(
        """SELECT i.id,i.decision,p.expert,x.answer,x.flipped
        FROM rev_items i JOIN rev_slots x ON x.tenant=i.tenant AND x.item=i.id
        JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
        WHERE i.tenant=? AND i.campaign=? AND i.state='accepted' AND p.status='submitted'""",
        (t, cid),
    ).fetchall()
    if len({r["expert"] for r in rows}) < 3 or len({r["id"] for r in rows}) < 2:
        return None
    answers = {}
    for row in rows:
        if row["decision"]:
            answers[row["id"]] = [load(row["decision"])]
        else:
            answers.setdefault(row["id"], []).append(
                canonical(load(row["answer"]), row["flipped"])
            )
    # First average reviewers within an item, then items, so oversampled cases have equal weight.
    means = [
        [sum(x["scores"][j] for x in group) / len(group) for j in range(6)]
        for group in answers.values()
    ]
    return {
        "sample_count": len(means),
        "scores": [round(sum(column) / len(column), 2) for column in zip(*means)],
    }


@router.get("/campaigns")
def campaigns(u=U, db=DB):
    _only(u, "fde")
    rows = db.execute(
        f"""SELECT c.* FROM rev_campaigns c WHERE c.tenant=:tenant AND c.creator=:creator
        AND {_VISIBLE_CAMPAIGN} ORDER BY c.created_at DESC,c.rowid DESC""",
        {"tenant": u["tenant"], "creator": u["id"]},
    ).fetchall()
    stale = _stale_packets(db, u["tenant"], creator=u["id"])
    changed, awaiting_owner, independence_conflicts = _review_blockers(
        db, u["tenant"], creator=u["id"]
    )
    links = _evidence_links(db, u["tenant"], u["id"], changed)
    displaced = _displaced_items(db, u["tenant"], u["id"])
    items = [
        _detail(
            db,
            row,
            stale,
            changed,
            links,
            displaced,
            awaiting_owner,
            independence_conflicts,
        )
        for row in rows
    ]
    # Only expose a stop signal on the caller's own campaigns. Never return
    # another manager's campaign, roster, count or identity.
    conflicts = {
        r["campaign"]
        for r in db.execute(
            f"""WITH live AS (
            SELECT i.campaign,i.sample,i.revision,c.kind,c.creator FROM rev_items i
            JOIN rev_campaigns c ON c.tenant=i.tenant AND c.id=i.campaign
            WHERE i.tenant=:tenant AND {_LIVE_TARGET})
            SELECT a.campaign FROM live a JOIN live b ON b.sample=a.sample
              AND b.revision=a.revision AND b.kind=a.kind AND b.campaign<>a.campaign
            WHERE a.creator=:creator""",
            {"tenant": u["tenant"], "creator": u["id"], "at": now()},
        )
    }
    for c in items:
        c["delivery_conflict"] = c["id"] in conflicts
    visible = {item["id"]: item for item in items}
    for event in db.execute(
        """SELECT resource,detail FROM events WHERE tenant=? AND actor=?
           AND action='reviews.reissue'""",
        (u["tenant"], u["id"]),
    ):
        old, new = event["resource"], load(event["detail"])["campaign"]
        if old in visible and new in visible:
            visible[old]["reissued_to"] = new
            visible[new]["reissued_from"] = old
    originals = {
        i["id"]: (c, i) for c in items for i in c["items"] if i["state"] == "superseded"
    }
    if originals:
        for event in db.execute(
            """SELECT resource,detail FROM events WHERE tenant=? AND actor=?
            AND action='reviews.reissue_item'""",
            (u["tenant"], u["id"]),
        ):
            new = load(event["detail"])["campaign"]
            if event["resource"] in originals and new in visible:
                old, item = originals[event["resource"]]
                item["reissued_to"] = new
                visible[new]["reissued_from"] = old["id"]
    return {"items": items}


def _slots(db, t, pid):
    return [
        dict(r)
        for r in db.execute(
            """SELECT i.*,x.flipped,x.answer,x.ordinal FROM rev_slots x
        JOIN rev_items i ON x.tenant=i.tenant AND x.item=i.id
        WHERE x.tenant=? AND x.packet=? ORDER BY x.ordinal""",
            (t, pid),
        )
    ]


def _fresh(db, t, items, kind):
    pool = _samples(db, t, (row["sample"] for row in items))
    for item in items:
        s = pool.get(item["sample"])
        check(
            _matches_question(s, item, kind),
            "题面或证据发生变化，需重新核验后分发。",
            409,
        )


@router.post("/campaigns/{cid}/actions")
def actions(cid: str, data: CampaignAction, u=U, db=DB):
    _only(u, "fde")
    t = u["tenant"]
    c = _campaign(db, t, u["id"], cid)
    check(not c["revoked_at"], "活动已撤回。", 409)
    rows = [
        dict(r)
        for r in db.execute(
            "SELECT * FROM rev_packets WHERE tenant=? AND campaign=?", (t, cid)
        )
        if not data.packet or r["id"] == data.packet
    ]
    check(rows, NOT_FOUND, 404)
    moment = now()
    active = [r for r in rows if r["status"] in ("invited", "started")]
    if data.expected is not None:
        # A draft save/claim does not change the assignee. The transition from
        # active to withdrawn/declined does require a fresh confirmation even
        # though reassignment from either state is independently legal.
        def assignment(status):
            return "open" if status in ("invited", "started", "stale") else status

        targets = rows if data.packet else active
        check(
            targets
            and c["expires_at"] > moment
            and {r["id"]: assignment(r["status"]) for r in targets}
            == {key: assignment(value) for key, value in data.expected.items()},
            "指派已变化，请核对最新名单后再确认。",
            409,
        )
    check(
        data.retained_items is None or data.action == "reassign",
        "仅改派可指定保留题目。",
    )
    affected = 0
    if data.action == "remind":
        stale = _stale_packets(db, t, campaign=cid)
        for row in active:
            if row["id"] in stale:
                continue
            if _state(row, c["expires_at"]) != "expired" and (
                not row["reminder_at"] or row["reminder_at"] < _stamp(-24)
            ):
                db.execute(
                    "UPDATE rev_packets SET reminder_at=? WHERE tenant=? AND id=?",
                    (moment, t, row["id"]),
                )
                affected += 1
    elif data.action == "revoke":
        for row in active:
            db.execute(
                "UPDATE rev_packets SET status='revoked',updated_at=? WHERE tenant=? AND id=?",
                (moment, t, row["id"]),
            )
        if not data.packet:
            db.execute(
                "UPDATE rev_campaigns SET revoked_at=? WHERE tenant=? AND id=?",
                (moment, t, cid),
            )
        affected = len(active)
    else:
        check(
            data.packet
            and rows[0]["status"] in ("invited", "started", "declined", "revoked")
            and c["expires_at"] > moment,
            "答卷不可改派。",
            409,
        )
        check(
            data.expert != rows[0]["expert"]
            and data.expert != u["id"]
            and data.expert in {e["id"] for e in _members(db, t, "expert")},
            "请选择其他有效专家。",
        )
        items = _slots(db, t, data.packet)
        retained = _retained(db, t, c["kind"], items)
        if data.retained_items is None:
            _fresh(db, t, items, c["kind"])
            check(
                len(retained) == len(items),
                "答卷含已重新发起的题目，请在新活动中处理，原答卷不能改派。",
                409,
            )
        else:
            check(
                data.expected is not None
                and rows[0]["status"] in ("revoked", "declined")
                and 0 < len(retained) < len(items)
                and [x["id"] for x in retained] == data.retained_items,
                "可改派的题目已变化，请核对最新名单后再确认。",
                409,
            )
            items = retained
        check(
            not any(data.expert in _exposed(db, t, x["family"]) for x in items),
            "这位专家已接触或获派同源题目。",
            409,
        )
        db.execute(
            "UPDATE rev_packets SET status='replaced',updated_at=? WHERE tenant=? AND id=?",
            (moment, t, data.packet),
        )
        _create_packet(db, t, cid, data.expert, [item["id"] for item in items])
        affected = 1
    audit(
        db,
        u,
        "reviews." + data.action,
        cid,
        {
            "packet": data.packet,
            "count": affected,
            **({"retained_items": data.retained_items} if data.retained_items else {}),
        },
    )
    return {"count": affected}


def _packet(db, u, token):
    _only(u, "expert")
    t = u["tenant"]
    p = _one(
        db,
        """SELECT p.*,c.kind,c.expires_at,c.revoked_at,c.creator
        FROM rev_packets p JOIN rev_campaigns c ON c.tenant=p.tenant AND c.id=p.campaign
        WHERE p.tenant=? AND p.expert=? AND p.token=?""",
        (t, u["id"], token),
    )
    check(
        p["creator"] != u["id"]
        and _state(p, p["expires_at"]) in ("invited", "started", "submitted"),
        NOT_FOUND,
        404,
    )
    check(
        _campaign_visible(db, t, p["campaign"]),
        "题面或证据发生变化，需重新核验后分发。",
        409,
    )
    return p


def _visible(slot, kind):
    return project(load(slot["form"]), bool(slot["flipped"]) and kind == "rating")


def _packet_view(db, u, p):
    result = {
        k: p[k]
        for k in (
            "status",
            "revision",
            "position",
            "kind",
            "expires_at",
            "updated_at",
            "receipt",
            "reminder_at",
        )
    }
    if p["status"] == "submitted":
        return result
    slots = _slots(db, u["tenant"], p["id"])
    _fresh(db, u["tenant"], slots, p["kind"])
    result["count"] = len(slots)
    if p["status"] == "started":
        result["questions"] = [
            {**_visible(s, p["kind"]), "id": s["id"], "draft": load(s["answer"], {})}
            for s in slots
        ]
    return result


@router.get("/invite/{token}")
def view_invite(token: str, u=U, db=DB):
    return _packet_view(db, u, _packet(db, u, token))


@router.get("/invite/{token}/status")
def invitation_status(token: str, u=U, db=DB):
    """Verify an open tab without retransmitting the original transcript and draft."""
    p = _packet(db, u, token)
    if p["status"] != "submitted":
        rows = _slots(db, u["tenant"], p["id"])
        _fresh(db, u["tenant"], rows, p["kind"])
    return {k: p[k] for k in ("status", "revision", "receipt", "updated_at")}


@router.post("/invite/{token}/claim")
def claim(token: str, u=U, db=DB):
    p = _packet(db, u, token)
    if p["status"] == "invited":
        t1 = now()
        db.execute(
            "UPDATE rev_packets SET status='started',claimed_at=?,updated_at=? WHERE tenant=? AND id=?",
            (t1, t1, u["tenant"], p["id"]),
        )
        audit(db, u, "reviews.claim", p["id"])
    return _packet_view(db, u, _packet(db, u, token))


@router.post("/invite/{token}/decline")
def decline(token: str, u=U, db=DB):
    p = _packet(db, u, token)
    check(p["status"] != "submitted", "答卷已经封存。", 409)
    db.execute(
        "UPDATE rev_packets SET status='declined',updated_at=? WHERE tenant=? AND id=?",
        (now(), u["tenant"], p["id"]),
    )
    audit(db, u, "reviews.decline", p["id"])
    return {"status": "declined"}


def _answers(db, t, iid, kind):
    rows = db.execute(
        """SELECT x.answer,x.flipped FROM rev_slots x
        JOIN rev_packets p ON p.tenant=x.tenant AND p.id=x.packet
        WHERE x.tenant=? AND x.item=? AND p.status='submitted' ORDER BY p.id""",
        (t, iid),
    )
    return [
        canonical(load(row["answer"]), kind == "rating" and bool(row["flipped"]))
        for row in rows
    ]


def _store(token, data, u, db, final):
    p = _packet(db, u, token)
    t = u["tenant"]
    req_digest = digest(data.model_dump())
    if final:
        check(len(data.operation) >= 8, "请提供有效的提交操作号。")
        if p["status"] == "submitted" and data.operation == p["submit_op"]:
            check(req_digest == p["submit_digest"], "同一次提交不能更换答案。", 409)
            return _packet_view(db, u, p)
    check(p["status"] == "started", "此答卷未开始或已封存。", 409)
    check(
        p["revision"] == data.revision,
        "另一窗口已更新此卷。请先核对服务器上的草稿。",
        409,
    )
    slots = _slots(db, t, p["id"])
    _fresh(db, t, slots, p["kind"])
    allowed = {s["id"] for s in slots}
    check(
        data.position < len(slots) and set(data.answers) <= allowed,
        "题目与答卷不匹配。",
    )
    check(not final or set(data.answers) == allowed, "请完成所有题目再提交。")
    for s in slots:
        if s["id"] not in data.answers:
            continue
        answer = validate_answer(
            data.answers[s["id"]], _visible(s, p["kind"]), p["kind"], final=final
        )
        db.execute(
            "UPDATE rev_slots SET answer=? WHERE tenant=? AND packet=? AND item=?",
            (dump(answer), t, p["id"], s["id"]),
        )
    db.execute(
        """UPDATE rev_packets SET status=?,revision=revision+1,position=?,updated_at=?,receipt=?,
                  submit_op=?,submit_digest=? WHERE tenant=? AND id=?""",
        (
            "submitted" if final else "started",
            data.position,
            now(),
            uid("R-") if final else None,
            data.operation if final else None,
            req_digest if final else None,
            t,
            p["id"],
        ),
    )
    if final:
        for s in slots:
            answers = _answers(db, t, s["id"], p["kind"])
            if len(answers) == s["required"]:
                state = (
                    classify(answers, p["kind"])
                    if load(s["form"]).get("complete")
                    else "needs_evidence"
                )
                db.execute(
                    "UPDATE rev_items SET state=? WHERE tenant=? AND id=?",
                    (state, t, s["id"]),
                )
    audit(
        db,
        u,
        "reviews.submit" if final else "reviews.save",
        p["id"],
        {"revision": p["revision"] + 1},
    )
    refreshed = _packet(db, u, token)
    if final:
        return _packet_view(db, u, refreshed)
    return {k: refreshed[k] for k in ("revision", "position", "updated_at")}


@router.put("/invite/{token}/draft")
def save_draft(token: str, data: AnswerSheet, u=U, db=DB):
    return _store(token, data, u, db, False)


@router.post("/invite/{token}/submit")
def submit(token: str, data: AnswerSheet, u=U, db=DB):
    return _store(token, data, u, db, True)


def _reviewable(db, u):
    _only(u, "arbiter", "owner")
    role, t = u["role"], u["tenant"]
    allowed = (
        ("disputed", "arbitrating") if role == "arbiter" else ("ready", "adjudicated")
    )
    return [
        dict(r)
        for r in db.execute(
            f"""SELECT i.*,c.owner,c.kind,c.creator,c.created_at,
        coalesce((SELECT assignee FROM rev_arbiter_history h WHERE h.tenant=i.tenant
                  AND h.item=i.id ORDER BY seq DESC LIMIT 1),c.arbiter) AS arbiter
        FROM rev_items i JOIN rev_campaigns c ON c.tenant=i.tenant AND c.id=i.campaign
        WHERE i.tenant=:tenant AND i.state IN (:first,:second)
        AND {_VISIBLE_CAMPAIGN} AND {_independent_reviewer(":reviewer")}
        ORDER BY c.created_at""",
            {
                "tenant": t,
                "first": allowed[0],
                "second": allowed[1],
                "reviewer": u["id"],
            },
        )
        if r[role] == u["id"] and r["arbiter"] != r["owner"]
    ]


@router.get("/tasks")
def tasks(u=U, db=DB):
    _only(u, "expert", "arbiter", "owner")
    t = u["tenant"]
    if u["role"] == "expert":
        stale = _stale_packets(db, t, expert=u["id"])
        rows = db.execute(
            f"""SELECT p.token,p.status,p.receipt,p.updated_at,p.reminder_at,c.kind,c.expires_at,
            count(x.item) AS count FROM rev_packets p JOIN rev_campaigns c ON p.tenant=c.tenant AND p.campaign=c.id
            JOIN rev_slots x ON x.tenant=p.tenant AND p.id=x.packet
            WHERE p.tenant=:tenant AND p.expert=:expert AND p.status IN ('invited','started','submitted')
            AND p.id NOT IN (SELECT value FROM json_each(:stale))
            AND c.creator<>:expert AND {_VISIBLE_CAMPAIGN}
            GROUP BY p.id ORDER BY p.status='submitted',p.reminder_at DESC,c.expires_at""",
            {"tenant": t, "expert": u["id"], "stale": dump(sorted(stale))},
        )
        return {
            "items": [{**dict(r), "status": _state(r, r["expires_at"])} for r in rows]
        }
    tasks = _reviewable(db, u)
    pool = _samples(db, t, (r["sample"] for r in tasks))
    return {
        "items": [
            {k: r[k] for k in ("id", "kind", "state", "created_at", "required")}
            for r in tasks
            if _matches_question(pool.get(r["sample"]), r, r["kind"])
        ]
    }


def _read_item(db, u, iid):
    item = next((r for r in _reviewable(db, u) if r["id"] == iid), None)
    check(item, NOT_FOUND, 404)
    _fresh(db, u["tenant"], [item], item["kind"])
    # The same user can get the same question back after a handoff, even
    # while the state remains disputed. Pin the assignment as well as the step.
    sequence, returning = db.execute(
        """SELECT coalesce(max(seq),0),count(*) FILTER (WHERE prior=?)
           FROM rev_arbiter_history WHERE tenant=? AND item=?""",
        (u["id"], u["tenant"], iid),
    ).fetchone()
    item["returning_reviewer"] = bool(returning)
    item["review_version"] = digest(
        [u["tenant"], iid, item["revision"], item["state"], sequence]
    )
    return item


@router.get("/items/{iid}")
def item_view(iid: str, u=U, db=DB):
    item = _read_item(db, u, iid)
    result = {
        "state": item["state"],
        "review_version": item["review_version"],
        "kind": item["kind"],
        "id": iid,
        "question": project(load(item["form"]), False),
    }
    if item["state"] != "disputed":
        result["answers"] = _answers(db, u["tenant"], iid, item["kind"])
    if item["independent"]:
        result["independent"] = load(item["independent"])
    if item["decision"]:
        result["decision"] = load(item["decision"])
        result["decision_reason"] = item["decision_reason"]
    return result


@router.post("/items/{iid}/decision")
def decide(iid: str, data: Decision, u=U, db=DB):
    item = _read_item(db, u, iid)
    t = u["tenant"]
    kind, state = item["kind"], item["state"]
    action = data.action
    # A legacy return cannot distinguish a blind screen from a sealed initial
    # judgment. Require a fresh read whenever the same intent can span steps.
    if (
        data.review_version is not None
        or item["returning_reviewer"]
        or (action == "return" and state == "arbitrating")
    ):
        check(
            data.review_version == item["review_version"],
            "任务阶段或指派已变化，请先核对当前任务。",
            409,
        )
    if action == "return":
        short_text(data.reason, required=True)
        new = "needs_evidence"
        db.execute(
            """UPDATE rev_items SET state=?,return_reason=?,
               decision_reason=CASE WHEN decision IS NULL THEN ? ELSE decision_reason END
               WHERE tenant=? AND id=?""",
            (new, data.reason, data.reason, t, iid),
        )
    elif u["role"] == "arbiter":
        check(
            (state == "disputed" and action == "independent")
            or (state == "arbitrating" and action == "resolve"),
            "请先独立作答，再完成仲裁。",
            409,
        )
        answer = validate_answer(
            data.answer, project(load(item["form"]), False), kind, final=True
        )
        check(
            answer["outcome"] == "answer"
            and answer.get("preference") != "incomparable",
            "证据不足或不可比时，请退回补证。",
        )
        if action == "independent":
            new = "arbitrating"
            db.execute(
                "UPDATE rev_items SET state=?,independent=? WHERE tenant=? AND id=?",
                (new, dump(answer), t, iid),
            )
        else:
            new = "adjudicated"
            short_text(data.reason, required=True)
            db.execute(
                "UPDATE rev_items SET state=?,decision=?,decision_reason=? WHERE tenant=? AND id=?",
                (new, dump(answer), data.reason, t, iid),
            )
    else:
        check(
            action == ("freeze" if kind == "label" else "accept"),
            "评分与事实金标必须分开验收。",
            409,
        )
        check(data.answer is None, "复核不允许替换原始答案。")
        answers = _answers(db, t, iid, kind)
        check(
            len(answers) == item["required"]
            and (state == "adjudicated" or classify(answers, kind) == "ready"),
            "存在未决争议。",
            409,
        )
        gold_id = None
        if kind == "label":
            check(load(item["form"]).get("complete"), "待补证样本不能冻结为金标。", 409)
            accepted = load(item["decision"]) if state == "adjudicated" else answers[0]
            rev = db.execute(
                "SELECT coalesce(max(revision),0)+1 FROM gold WHERE tenant=? AND sample_id=?",
                (t, item["sample"]),
            ).fetchone()[0]
            gold_id = uid("gold")
            evidence = [
                {
                    "source_revision": item["revision"],
                    "snapshot": item["snapshot_hash"],
                    **a,
                }
                for a in accepted["anchors"]
            ]
            db.execute(
                """INSERT INTO gold(id,tenant,sample_id,revision,expectation,evidence,source,created_at)
                       VALUES(?,?,?,?,?,?,?,?)""",
                (
                    gold_id,
                    t,
                    item["sample"],
                    rev,
                    dump(accepted["expected"]),
                    dump(evidence),
                    item["campaign"],
                    now(),
                ),
            )
            new = "frozen"
        else:
            new = "accepted"
        db.execute(
            "UPDATE rev_items SET state=?,gold_id=?,reviewed_at=? WHERE tenant=? AND id=?",
            (new, gold_id, now(), t, iid),
        )
    audit(db, u, "reviews." + action, iid, {"state": new, "campaign": item["campaign"]})
    return {"state": new}


class Locator(StrictBody):
    token: str = Field(pattern="^[a-zA-Z0-9_-]{24,80}$")


@router.post("/locate")
def locate(data: Locator, u=U, db=DB):
    """An opaque invitation can reveal only a live membership of its own assignee."""
    check(not u.get("is_agent"), NOT_FOUND, 404)
    row = _one(
        db,
        """SELECT p.tenant,t.name,p.campaign,p.id FROM rev_packets p
        JOIN memberships m ON m.tenant=p.tenant AND m.user_id=p.expert AND m.role='expert'
        JOIN tenants t ON t.id=p.tenant
        JOIN rev_campaigns c ON c.id=p.campaign AND c.tenant=p.tenant
        WHERE p.expert=? AND p.token=? AND c.creator<>p.expert
        AND (p.status='submitted' OR (p.status IN ('invited','started') AND c.expires_at>? AND c.revoked_at IS NULL))""",
        (u["id"], data.token, now()),
    )
    check(_campaign_visible(db, row["tenant"], row["campaign"]), NOT_FOUND, 404)
    check(
        row["id"]
        not in _stale_packets(
            db, row["tenant"], campaign=row["campaign"], expert=u["id"]
        ),
        NOT_FOUND,
        404,
    )
    return {"tenant": row["tenant"], "name": row["name"]}
