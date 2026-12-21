"""Version-bound local work records. No outbound actions or updates to call evidence."""

from unicodedata import normalize

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field

from . import voice_orders
from .assistant_api import once
from .cap_alignment import redact
from .core import VISIBLE_RESOURCE, actor, audit, dump, get_db, load, now
from .voice_calls import MISSING, _require_fde
from .voice_evidence import reference, valid_reference
from .voice_flows import PATH, active_flow
from .voice_progress import _turn_numbers
from .voice_quality import _rules
from .voice_steps import evaluate
from .workbench import Body

router = APIRouter(prefix="/api/voice")
U, DB = Depends(actor), Depends(get_db)
CONFLICT = "历史回执对应多个订单。请核对原话、保存新标注后，按新版本重新登记独立凭证。"
STALE = "流程、规则、标注或当前步骤已变化，请刷新待办。"


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_work(
            tenant TEXT NOT NULL, project_id TEXT NOT NULL, contract_version INTEGER NOT NULL,
            intent TEXT NOT NULL, active_version INTEGER NOT NULL, rule_version INTEGER NOT NULL,
            call_id TEXT NOT NULL, revision INTEGER NOT NULL,
            step TEXT NOT NULL, field TEXT NOT NULL, value TEXT NOT NULL,
            actor TEXT NOT NULL, created_at TEXT NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,intent,active_version,rule_version,call_id,revision,step),
            UNIQUE(tenant,project_id,contract_version,intent,active_version,rule_version,call_id,revision,field),
            FOREIGN KEY(tenant,call_id) REFERENCES voice_calls(tenant,id)
        ) WITHOUT ROWID;
    """)
    voice_orders.init(db)


class Fact(Body):
    order_index: int | None = Field(default=None, strict=True, ge=1)
    intent: str = Field(min_length=1, max_length=80)
    active_version: int = Field(strict=True, ge=1, le=2**31 - 1)
    rule_version: int = Field(strict=True, ge=0, le=2**31 - 1)
    revision: int = Field(strict=True, ge=0, le=2**31 - 1)
    step: str = Field(pattern=r"^[a-zA-Z][a-zA-Z0-9_-]{0,39}$")
    value: str = Field(min_length=1, max_length=500)
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")


SOURCE = f"""FROM voice_calls c JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
    WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version
      AND {VISIBLE_RESOURCE}"""
# Test eligibility before paging. A human label supersedes the machine only on
# that particular customer turn, and an eligible call counts at most once.
MATCH = """AND i.rule_version=:rule AND (
    EXISTS(SELECT 1 FROM json_each(i.labels) h WHERE h.value=:intent)
    OR (:predicted AND EXISTS(
        SELECT 1 FROM json_each(i.machine) m WHERE m.value=:intent
        AND json_extract(i.labels,'$[' || m.key || ']')=''
    ))
    OR (:predicted AND EXISTS(
        SELECT 1 FROM json_each(i.followups) f WHERE json_extract(f.value,'$[1]')=:intent
    )))"""


def _scope(db, u, project_id, version, intent):
    _require_fde(u)
    if not intent:
        raise HTTPException(422, "请选择流程对应的意图。")
    active, definition = active_flow(db, u, project_id, version, intent)
    rules, _ = _rules(db, u["tenant"], project_id, version)
    return definition, {
        "tenant": u["tenant"],
        "project": project_id,
        "version": version,
        "intent": intent,
        "active": active,
        "rule": rules,
        "predicted": definition.trigger == "predicted",
    }


def _select(u):
    # No audio join or bulk transcript loading. Only a page of matched calls
    # needs the customer turn map, including edited multi-segment turns.
    outcome = (
        "c.receipt,c.resolved"
        if u["mode"] == "full"
        else "NULL AS receipt,NULL AS resolved"
    )
    return f"""SELECT c.id,c.sample_id,c.title,c.external_id,c.transferred,{outcome},
        i.risks,i.machine,i.labels,i.followups,i.revision,i.rule_version,
        CASE WHEN i.revision=0 THEN c.segments END AS original,
        CASE WHEN i.revision=0 THEN json_extract(c.segments,'$[0].speaker') END AS first_speaker,
        (SELECT l.segments FROM voice_labels l WHERE l.tenant=c.tenant
           AND l.call_id=c.id AND l.revision=i.revision) AS edited,
        (SELECT json_group_object(w.field,w.value) FROM voice_work w
            WHERE w.tenant=c.tenant AND w.project_id=c.project_id AND w.contract_version=c.contract_version
              AND w.intent=:intent AND w.active_version=:active AND w.rule_version=:rule
              AND w.call_id=c.id AND w.revision=i.revision) AS facts
        {SOURCE}"""


def _turns(row, params):
    machine, human = load(row["machine"]), load(row["labels"])
    numbers = _turn_numbers(row, len(machine))
    matched = {
        number
        for number, predicted, confirmed in zip(numbers, machine, human, strict=True)
        if (confirmed or (predicted if params["predicted"] else "")) == params["intent"]
    }
    if params["predicted"]:
        matched.update(
            n for n, name in load(row["followups"]) if name == params["intent"]
        )
    return sorted(matched)


def _custom(row, definition, u, scoped=None):
    facts = load(row["facts"], {}) if scoped is None else dict(scoped)
    for step in definition.steps:
        if step.kind == "receipt" and (
            u["mode"] != "full" or not valid_reference(facts.get(step.field))
        ):
            facts.pop(step.field, None)
    return facts


def _evaluate(db, params, definition, row, custom, *, multiple=False):
    # Never send the underlying identity, receipt, or resolution back in
    # the list of locally registered facts. Missing facts remain absent.
    facts = {
        **custom,
        "call.external_id": row["external_id"],
        "call.risks": str(row["risks"]),
    }
    names = {
        label or predicted
        for predicted, label in zip(
            load(row["machine"]), load(row["labels"]), strict=True
        )
        if label or predicted
    }
    names.update(name for _, name in load(row["followups"]))
    reason = ""
    if multiple:
        reason = "同一通话涉及多笔订单，整通回执和解决状态不能逐单核验。请配置独立回执字段并逐笔登记。"
    elif voice_orders.corrected(row):
        reason = "客户已更正订单号，整通回执不能核验更正后的订单。请核对原话，配置独立回执字段后登记。"
    elif len(names) > 1:
        reason = (
            "通话包含多项诉求，无法将整通回执归给本项。请核实该诉求并配置独立回执字段。"
        )
    elif valid_reference(row["receipt"]) and voice_orders.source_conflict(
        db, params, row
    ):
        reason = "不同订单或无法确认同单的通话使用了同一回执。请核对订单号并为每笔订单登记独立凭证。"
    valid = not reason and valid_reference(row["receipt"])
    for key in ("resolved", "transferred"):
        if key == "resolved" and not valid:
            continue
        if row[key] is not None:
            facts["call." + key] = "true" if row[key] else "false"
    if valid:
        facts["call.receipt"] = row["receipt"]
    result = evaluate(definition, facts)
    if reason and result["status"] == "waiting":
        step = next(s for s in definition.steps if s.id == result["at"])
        if step.field in {"call.receipt", "call.resolved"}:
            result["reason"] = reason
    return result


def _item(db, u, params, definition, row):
    turns = _turns(row, params)
    item = {
        "id": row["id"],
        "sample_id": row["sample_id"],
        "cases": [],
        "title": redact(row["title"]),
        "turns": turns,
        "revision": row["revision"],
    }
    groups, review = voice_orders.groups(row, turns, params["intent"])
    facts = voice_orders.facts(db, params, row) if groups else {}
    rows = facts if groups else {None: load(row["facts"], {})}
    conflict = voice_orders.conflicting(db, params, definition, rows, row=row)
    if review or conflict:
        step = definition.steps[0]
        return {
            **item,
            "facts": {},
            "review_turns": sorted(review) or turns,
            "result": {
                "status": "waiting",
                "at": step.id,
                "trace": [],
                "reason": review[min(review)] if review else CONFLICT,
            },
        }
    if not groups:
        custom = _custom(row, definition, u)
        return {
            **item,
            "facts": custom,
            "result": _evaluate(db, params, definition, row, custom),
        }
    orders = []
    for index, (key, numbers) in enumerate(groups, 1):
        custom = _custom(row, definition, u, facts.get(key, {}))
        orders.append(
            {
                "order_index": index,
                "turns": numbers,
                "facts": custom,
                "result": _evaluate(db, params, definition, row, custom, multiple=True),
            }
        )
    # One list entry per call. Never let a completed sibling close unfinished work.
    result = next(
        (x["result"] for x in orders if x["result"]["status"] != "verified"),
        orders[0]["result"],
    )
    return {**item, "facts": {}, "orders": orders, "result": result}


@router.get(PATH + "/work")
def work(
    project_id: str,
    version: int,
    intent: str = Query(min_length=1, max_length=80),
    offset: int = Query(0, ge=0, le=2**31 - 1),
    limit: int = Query(20, ge=1, le=100),
    u=U,
    db=DB,
):
    definition, params = _scope(db, u, project_id, version, intent.strip())
    total = db.execute(f"SELECT count(*) {SOURCE} {MATCH}", params).fetchone()[0]
    items = []
    if total > offset:
        query = (
            f"{_select(u)} {MATCH} ORDER BY c.sequence DESC LIMIT :limit OFFSET :offset"
        )
        for row in db.execute(query, {**params, "limit": limit, "offset": offset}):
            items.append(_item(db, u, params, definition, row))
        # A sample identifies one visible call, not a particular intent or order.
        # Read only this page's case references, after evaluating all evidence.
        by_sample = {item["sample_id"]: item["cases"] for item in items}
        for case in db.execute(
            """SELECT sample_id,id,state,version FROM cases
               WHERE tenant=? AND sample_id IN (SELECT value FROM json_each(?))
               ORDER BY sample_id,updated_at DESC,id""",
            (params["tenant"], dump(list(by_sample))),
        ):
            by_sample[case["sample_id"]].append(
                {key: case[key] for key in ("id", "state", "version")}
            )
    return {
        "intent": params["intent"],
        "definition": definition.model_dump(),
        "active_version": params["active"],
        "rule_version": params["rule"],
        "total": total,
        "items": items,
    }


@router.post(PATH + "/work/{call_id}")
def record(project_id: str, version: int, call_id: str, body: Fact, u=U, db=DB):
    definition, params = _scope(db, u, project_id, version, body.intent)
    # Re-authorize and check all frozen evidence even on a receipt replay.
    row = db.execute(
        _select(u) + " AND c.id=:call", {**params, "call": call_id}
    ).fetchone()
    if row is None:
        raise HTTPException(404, MISSING)
    if (
        body.active_version != params["active"]
        or body.rule_version != params["rule"]
        or body.rule_version != row["rule_version"]
        or body.revision != row["revision"]
        or not _turns(row, params)
    ):
        raise HTTPException(409, STALE)

    # A retry can return from the operation cache before append() runs.
    # Recheck the current ability to register a receipt on every request.
    if u["mode"] != "full" and any(
        step.id == body.step and step.kind == "receipt" for step in definition.steps
    ):
        raise HTTPException(403, "仅会话工作区不能手工登记业务回执。")
    groups, review = voice_orders.groups(row, _turns(row, params), params["intent"])
    if review:
        raise HTTPException(409, review[min(review)])
    if groups and (body.order_index is None or body.order_index > len(groups)):
        raise HTTPException(409, "通话涉及多笔订单，请刷新后选择正在核验的订单。")
    if not groups and body.order_index is not None:
        raise HTTPException(409, STALE)
    order = groups[body.order_index - 1][0] if body.order_index is not None else None

    scoped = voice_orders.facts(db, params, row) if order else {}
    rows = scoped if order else {None: load(row["facts"], {})}
    if voice_orders.conflicting(db, params, definition, rows, row=row):
        raise HTTPException(409, CONFLICT)

    def append():
        custom = _custom(row, definition, u, scoped.get(order, {}) if order else None)
        state = _evaluate(db, params, definition, row, custom, multiple=bool(order))
        if state["status"] != "waiting" or state["at"] != body.step:
            raise HTTPException(409, STALE)
        step = next(s for s in definition.steps if s.id == body.step)
        field = step.field
        if (
            not field
            or field.casefold().startswith("call.")
            or field in custom
            or (
                step.kind != "receipt"
                and any(
                    s.kind == "receipt" and s.field == field for s in definition.steps
                )
            )
        ):
            raise HTTPException(409, "该步骤须核对原始证据，不能用本地登记替代或覆盖。")
        if step.kind == "receipt":
            value = reference(body.value)
            voice_orders.bind(db, params["tenant"], project_id, row, order, value)
            proof_fields = {s.field for s in definition.steps if s.kind == "receipt"}
            if any(
                k != order
                and name in proof_fields
                and voice_orders.same_reference(stored, value)
                for k, fields in scoped.items()
                for name, stored in fields.items()
            ):
                raise HTTPException(409, "该回执已登记到其他订单，请核对原始证据。")
        else:
            normalized = normalize("NFKC", body.value)
            clean = redact(normalized)
            value = clean if normalized != clean else body.value
        sql = (
            """INSERT INTO voice_order_work(tenant,project_id,contract_version,intent,active_version,
                rule_version,call_id,revision,step,field,value,actor,created_at,order_key)
               VALUES(:tenant,:project,:version,:intent,:active,:rule,:call,:revision,
                      :step,:field,:value,:actor,:stamp,:order_key)"""
            if order
            else """INSERT INTO voice_work(tenant,project_id,contract_version,intent,active_version,
                rule_version,call_id,revision,step,field,value,actor,created_at)
               VALUES(:tenant,:project,:version,:intent,:active,:rule,:call,:revision,
                      :step,:field,:value,:actor,:stamp)"""
        )
        db.execute(
            sql,
            {
                **params,
                "order_key": order,
                "call": call_id,
                "revision": body.revision,
                "step": body.step,
                "field": field,
                "value": value,
                "actor": u["id"],
                "stamp": now(),
            },
        )
        result = _evaluate(
            db, params, definition, row, {**custom, field: value}, multiple=bool(order)
        )
        receipt_source = None
        if result["status"] == "verified":
            proof = next(s for s in definition.steps if s.id == result["at"])
            receipt_source = (
                "call.receipt" if proof.field == "call.receipt" else "manual"
            )
        audit(
            db,
            u,
            "voice.work.record",
            call_id,
            {
                "version": version,
                "active_version": body.active_version,
                "rule_version": body.rule_version,
                "revision": body.revision,
                "step": body.step,
                "source": "manual_receipt" if step.kind == "receipt" else "local",
                "receipt_source": receipt_source,
                "status": result["status"],
                **(
                    {"order_index": body.order_index, "orders": len(groups)}
                    if order
                    else {}
                ),
            },
        )
        return {"saved": True}

    return once(
        db,
        {**u, "delegate_id": "voice-work:" + u["id"]},
        body.operation,
        [project_id, version, call_id, body.model_dump(exclude_none=True)],
        append,
    )
