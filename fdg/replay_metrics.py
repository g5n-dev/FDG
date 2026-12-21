"""Per-FDE subscriptions. Business writes enqueue immutable references only."""

import operator
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from . import replay_notify, voice
from . import replay_store as st
from .core import (
    VISIBLE_RESOURCE,
    actor,
    audit,
    dump,
    get_db,
    load,
    membership,
    now,
    uid,
)

router = APIRouter(prefix=st.BASE + "/metrics")
U, DB = Depends(actor), Depends(get_db)
# A leading colon cannot collide with a configured destination.
WORKBENCH = ":workbench"
_INTERRUPTED = "发送结果未知，请先核实接收方。"
_LEGACY_UNCERTAIN = {
    _INTERRUPTED,
    "通知请求超时，尚未确认是否送达。",
    "通知请求失败，尚未确认是否送达。",
}
OPS = {"gt": operator.gt, "gte": operator.ge, "lt": operator.lt, "lte": operator.le}
SYMBOL = {"gt": ">", "gte": "≥", "lt": "<", "lte": "≤"}
SINGLE = {
    "response_ms": ("最慢响应时长", "ms", "gt", "response_limit_ms"),
    "silence_ms": ("最长静默时长", "ms", "gt", "silence_limit_ms"),
    "interruptions": ("坐席抢话次数", "次", "gt", "interruption_limit"),
    "cer": ("转写字错率", "%", "gt", 10),
    "intent_errors": ("意图错判轮数", "轮", "gte", 1),
    "turns": ("客户轮数", "轮", "gte", 5),
}
_SCOPE = "tenant=:tenant AND project=:project AND ver=:ver AND actor=:owner"

# Derive SQL filters from the same policy used by the contract overview.
_IO_BLOCKED = dump(
    [key for key in voice.METRICS if not voice._metric_allowed({"mode": "io"}, key)]
)


class Subscription(st.Strict):
    channel_id: st.Channel
    metric: str = Field(min_length=1, max_length=64)
    threshold: float = Field(ge=0, le=10_000_000)
    op: Literal["gt", "gte", "lt", "lte"]
    confirm_live: bool = False
    confirmation_id: st.Confirmation | None = None


def init(db):
    # A worker can miss a complete full → io → full transition between polls.
    # Fence unclaimed alerts in the same write as the downgrade and on upgrade
    # from a database that predates this trigger. Never rewrite sent receipts.
    cancel = f"""
        UPDATE replay_metric_events SET status='cancelled',value=NULL,
          detail='接入范围已变更，已取消业务指标提醒。',updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
        WHERE status IN ('pending','queued')
          AND metric IN (SELECT value FROM json_each('{_IO_BLOCKED}'))"""
    # A membership may disappear and return while the worker is offline.
    # Cancel before commit. Only queued rows have a confirmed threshold hit;
    # a pending value is an input, not a triggered alert. In-flight requests
    # keep their own receipt, including late acknowledgements.
    revoke = """
        UPDATE replay_metric_events SET status='cancelled',
          value=CASE WHEN status='queued' THEN value END,
          detail='订阅人授权已变更，提醒已取消，未发送。',
          updated=strftime('%Y-%m-%dT%H:%M:%f+00:00','now')
        WHERE status IN ('pending','queued')"""
    db.executescript(f"""
    CREATE TABLE IF NOT EXISTS replay_metric_subs(
      id TEXT PRIMARY KEY, tenant TEXT NOT NULL, project TEXT NOT NULL, ver INTEGER NOT NULL,
      actor TEXT NOT NULL, channel_id TEXT NOT NULL, metric TEXT NOT NULL,
      scope TEXT NOT NULL, op TEXT NOT NULL, threshold REAL NOT NULL, created_at TEXT NOT NULL,
      UNIQUE(tenant,project,ver,actor,channel_id,metric));
    CREATE INDEX IF NOT EXISTS replay_metric_watch ON replay_metric_subs(tenant,project,ver,scope);
    CREATE TABLE IF NOT EXISTS replay_metric_events(
      id TEXT PRIMARY KEY, sub TEXT NOT NULL, tenant TEXT NOT NULL, project TEXT NOT NULL, ver INTEGER NOT NULL,
      actor TEXT NOT NULL, channel_id TEXT NOT NULL, metric TEXT NOT NULL, scope TEXT NOT NULL, op TEXT NOT NULL,
      threshold REAL NOT NULL, pos INTEGER NOT NULL, call_id TEXT NOT NULL, revision INTEGER NOT NULL,
      value REAL, status TEXT NOT NULL, detail TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
      updated TEXT NOT NULL, excluded TEXT NOT NULL DEFAULT '[]', UNIQUE(sub,call_id,revision));
    CREATE TABLE IF NOT EXISTS replay_metric_receipts(
      event TEXT PRIMARY KEY REFERENCES replay_metric_events(id) ON DELETE CASCADE,
      recipient TEXT NOT NULL, uncertain INTEGER) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS replay_metric_ready ON replay_metric_events(status,updated);
    CREATE INDEX IF NOT EXISTS replay_metric_source ON replay_metric_events(pos,revision,status);
    CREATE INDEX IF NOT EXISTS replay_metric_history ON replay_metric_events(tenant,project,ver,actor,created_at DESC);
    CREATE TRIGGER IF NOT EXISTS replay_metric_scope_reduced
    AFTER UPDATE OF mode ON tenants WHEN OLD.mode<>NEW.mode AND NEW.mode='io'
    BEGIN
        {cancel} AND tenant=NEW.id;
    END;
    CREATE TRIGGER IF NOT EXISTS replay_metric_member_changed
    AFTER UPDATE OF role,tenant,user_id ON memberships
    WHEN OLD.role='fde' AND (NEW.role<>'fde' OR NEW.tenant<>OLD.tenant OR NEW.user_id<>OLD.user_id)
    BEGIN
        {revoke} AND tenant=OLD.tenant AND actor=OLD.user_id;
    END;
    CREATE TRIGGER IF NOT EXISTS replay_metric_member_removed
    AFTER DELETE ON memberships WHEN OLD.role='fde'
    BEGIN
        {revoke} AND tenant=OLD.tenant AND actor=OLD.user_id;
    END;
    CREATE TRIGGER IF NOT EXISTS replay_metric_owner_deactivated
    AFTER UPDATE OF active ON users WHEN OLD.active=1 AND NEW.active IS NOT 1
    BEGIN
        {revoke} AND actor=OLD.id;
    END;
    {revoke} AND NOT EXISTS (
        SELECT 1 FROM memberships m JOIN users u ON u.id=m.user_id
        WHERE m.tenant=replay_metric_events.tenant AND m.user_id=replay_metric_events.actor
          AND m.role='fde' AND u.active=1);
    -- A legacy queue may outlive both a revocation and the next grant.
    -- Compare audit sequence numbers, not clocks. Import and each label
    -- revision write their own audit entry in the enqueue transaction.
    -- After a grant change a missing source cannot prove current access.
    {revoke} AND EXISTS (
        SELECT 1 FROM events g
        WHERE g.tenant=replay_metric_events.tenant AND g.resource=replay_metric_events.actor
          AND g.action IN ('member.revoke','member.fde_scope','member.assign')
          AND g.id > coalesce((
            SELECT min(src.id) FROM events src
            WHERE src.tenant=replay_metric_events.tenant AND src.resource=replay_metric_events.call_id
              AND ((replay_metric_events.revision=0 AND src.action='voice.call.import')
                OR (replay_metric_events.revision>0 AND src.action='voice.labels.save'
                    AND CASE WHEN json_valid(src.detail) THEN json_extract(src.detail,'$.revision') END
                        =replay_metric_events.revision))
          ),0));
    {cancel} AND tenant IN (SELECT id FROM tenants WHERE mode='io');
    """)


def _params(u, p, v):
    return {"tenant": u["tenant"], "project": p, "ver": v, "owner": u["id"]}


def _catalog(contract):
    result = {
        key: {
            "key": key,
            "label": name,
            "unit": unit,
            "op": op,
            "scope": "call",
            "value": None,
            "threshold": contract[default] if isinstance(default, str) else default,
        }
        for key, (name, unit, op, default) in SINGLE.items()
    }
    for goal in [contract["north_star"], *contract["guards"]]:
        name, unit, op, _ = voice.METRICS[goal["key"]]
        result[goal["key"]] = dict(
            **goal,
            label=name,
            unit=unit,
            scope="contract",
            value=None,
            op="lt" if op == "gte" else "gt",
        )
    return result


def _aggregate(db, t, contract, viewer, cutoff=None):
    report, _ = voice._measure(
        db, t, contract, through_rowid=cutoff, include_quality=True, viewer=viewer
    )
    return {m["key"]: m["value"] for m in [report["north_star"], *report["guards"]]}


# A previous aggregate is safe only if none of its contributors became hidden.
# Calls are immutable and append-only. Save the excluded positions at evaluation,
# then check the current hidden set once per history query, not once per event.
_HIDDEN = f"""WITH hidden(n) AS MATERIALIZED (
 SELECT c.sequence FROM voice_calls c WHERE c.tenant=:tenant AND c.project_id=:project
 AND c.contract_version=:ver AND NOT {VISIBLE_RESOURCE})"""
_VISIBLE = f"""EXISTS(SELECT 1 FROM voice_calls c WHERE c.sequence=e.pos AND c.id=e.call_id
 AND c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:ver AND {VISIBLE_RESOURCE})
 AND (e.revision=0 OR EXISTS(SELECT 1 FROM voice_labels l WHERE l.tenant=:tenant
     AND l.call_id=e.call_id AND l.revision=e.revision))
 AND (e.scope='call' OR NOT EXISTS(SELECT 1 FROM hidden WHERE n<=e.pos
 AND n NOT IN (SELECT value FROM json_each(e.excluded))))"""


@router.get("")
def listing(
    project_id: str,
    version: int,
    call_id: str = "",
    include_cer: bool | Literal["subscribed"] = True,
    before: str = "",
    unknown_for: str = "",
    u=U,
    db=DB,
):
    contract = st.scope(db, u, project_id, version)
    params = _params(u, project_id, version)
    definitions = _catalog(contract)
    catalog = {
        key: option
        for key, option in definitions.items()
        if voice._metric_allowed(u, key)
    }
    # Match the actual list rendered to the operator, even if the channel file
    # is replaced later in this request. Never return the raw address binding.
    confirmation = st._confirmation(db, u, project_id, version, "metric")
    channels = replay_notify.channels(u["tenant"], confirmation=confirmation)
    destinations = {c["id"]: c.get("confirmation_id") for c in channels}

    def changed(channel, reviewed):
        if channel == WORKBENCH or channel.startswith("preview-"):
            return False
        return not reviewed or destinations.get(channel) != confirmation(
            channel, reviewed
        )

    items = [
        dict(s, last_status="", events=0, unconfirmed=0)
        for s in db.execute(
            f"""SELECT id,channel_id,metric,threshold,op,scope,created_at,
        (SELECT r.version FROM replay_recipients r WHERE r.tenant=s.tenant AND r.ref=s.id
         AND r.channel_id=s.channel_id) AS reviewed FROM replay_metric_subs s
        WHERE {_SCOPE} ORDER BY created_at DESC,id""",
            params,
        )
    ]
    for item in items:
        channel = item["channel_id"]
        item["recipient_changed"] = changed(channel, item.pop("reviewed"))
        key = item["metric"]
        if not isinstance(key, str) or key not in definitions:
            # An obsolete local schema must not break the owner's cancel path.
            item.update(metric="", label="历史指标已不可用")
        elif key not in catalog:
            item.update(restricted=True, label=definitions[key]["label"])
    revision = 0
    if call_id:
        row = db.execute(
            f"""SELECT c.sequence AS pos,i.revision,i.machine,i.labels
        FROM voice_calls c JOIN voice_index i ON c.tenant=i.tenant AND c.id=i.call_id
        WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:ver
        AND c.id=:call AND {VISIBLE_RESOURCE}""",
            dict(params, call=call_id),
        ).fetchone()
        if row is None:
            raise HTTPException(404, "未找到本合同中的可见通话。")
        revision = row["revision"]
        keys = set(SINGLE)
        if not include_cer or (
            include_cer == "subscribed"
            and not any(item["metric"] == "cer" for item in items)
        ):
            keys.discard("cer")
        values = _single(db, row, contract, keys)
        machine = load(row["machine"])
        expected = load(row["labels"])
        values["turns"] = len(machine)
        values["intent_errors"] = (
            sum(
                bool(gold) and guess != gold
                for guess, gold in zip(machine, expected, strict=True)
            )
            if any(expected)
            else None
        )
        for key, value in values.items():
            catalog[key]["value"] = value
    for key, value in _aggregate(db, u["tenant"], contract, u).items():
        if key in catalog:
            catalog[key]["value"] = value
    summaries = {item["id"]: item for item in items}
    if unknown_for and (
        unknown_for not in summaries or summaries[unknown_for]["metric"] not in catalog
    ):
        raise HTTPException(409, "原订阅已不可用，请返回最新事件。")
    # Rank only visible rows. A cursor is an event in this exact view, never
    # an offset or permission to read a previously visible receipt.
    recent = []
    cursor_found = not before
    for row in db.execute(
        f"""{_HIDDEN}, visible AS (
        SELECT e.id,e.sub,e.metric,e.channel_id,e.value,e.threshold,e.op,e.created_at,e.status,
          e.detail,e.call_id,e.revision,e.rowid AS seq,r.recipient,
          (e.status='failed' AND coalesce(r.uncertain,
           e.detail IN (SELECT value FROM json_each(:legacy)))) AS uncertain
        FROM replay_metric_events e LEFT JOIN replay_metric_receipts r ON r.event=e.id
        WHERE {_SCOPE} AND status<>'pending' AND value IS NOT NULL
          AND e.metric IN (SELECT value FROM json_each(:allowed)) AND {_VISIBLE}),
        ranked AS (
        SELECT *, COUNT(*) OVER (PARTITION BY sub) AS events,
          SUM(uncertain) OVER (PARTITION BY sub) AS unconfirmed,
          row_number() OVER (PARTITION BY sub ORDER BY created_at DESC,seq DESC) AS latest,
          row_number() OVER (ORDER BY created_at DESC,seq DESC) AS pos_rank
        FROM visible),
        eligible AS (
          SELECT id,pos_rank FROM ranked WHERE :unknown_for='' OR (sub=:unknown_for AND uncertain)),
        page AS (
          SELECT id FROM eligible WHERE :before='' OR pos_rank>(
            SELECT pos_rank FROM eligible WHERE id=:before)
          ORDER BY pos_rank LIMIT 31)
        SELECT ranked.*, page.id IS NOT NULL AS on_page
        FROM ranked LEFT JOIN page USING(id)
        WHERE latest=1 OR page.id IS NOT NULL OR ranked.id=:before ORDER BY pos_rank""",
        dict(
            params,
            allowed=dump(list(catalog)),
            legacy=dump(sorted(_LEGACY_UNCERTAIN)),
            before=before,
            unknown_for=unknown_for,
        ),
    ):
        uncertain = bool(row["uncertain"])
        if before == row["id"] and (
            not unknown_for or (row["sub"] == unknown_for and uncertain)
        ):
            cursor_found = True
        subscription = summaries.get(row["sub"])
        replaced = (
            subscription["recipient_changed"]
            if row["status"] == "queued" and subscription
            else changed(row["channel_id"], row["recipient"])
        )
        if row["latest"] == 1 and subscription:
            subscription.update(
                events=row["events"],
                unconfirmed=row["unconfirmed"],
                last_status=row["status"],
                last_uncertain=uncertain,
                last_recipient_changed=replaced,
            )
        if row["on_page"]:
            event = {
                k: v
                for k, v in dict(row).items()
                if k
                not in (
                    "events",
                    "unconfirmed",
                    "latest",
                    "pos_rank",
                    "on_page",
                    "sub",
                    "recipient",
                    "seq",
                )
            }
            event.update(uncertain=uncertain, recipient_changed=replaced)
            recent.append(event)
    if not cursor_found:
        raise HTTPException(409, "原事件已不在当前范围内，请返回最新事件。")
    return {
        "before": before,
        "unknown_for": unknown_for,
        "next_before": recent[29]["id"] if len(recent) > 30 else "",
        "call_id": call_id,
        "revision": revision,
        "channels": [
            {
                "id": WORKBENCH,
                "name": "仅在标注工作台提醒",
                "kind": "workbench",
                "mode": "local",
            },
            *channels,
        ],
        "metrics": list(catalog.values()),
        "items": items,
        "recent": recent[:30],
    }


def _cancel(db, sub):
    db.execute(
        "DELETE FROM replay_metric_events WHERE sub=? AND status='pending'", (sub,)
    )
    db.execute(
        """UPDATE replay_metric_events SET status='cancelled',detail='订阅已取消或调整，未发送。',updated=?
        WHERE sub=? AND status='queued'""",
        (now(), sub),
    )


@router.post("")
def subscribe(project_id: str, version: int, body: Subscription, u=U, db=DB):
    contract = st.scope(db, u, project_id, version)
    option = _catalog(contract).get(body.metric)
    if not option:
        raise HTTPException(422, "请选择本合同的目标、护栏或单通标注指标。")
    if not voice._metric_allowed(u, body.metric):
        raise HTTPException(403, "仅会话接入不能订阅业务解决率或自主解决率。")
    limit = (
        10_000_000
        if body.metric == "cer"
        else {"ms": 7_200_000, "%": 100, "轮": 1000, "次": 1000}[option["unit"]]
    )
    if body.threshold > limit:
        raise HTTPException(422, "阈值超出该指标的取值范围。")
    recipient = (
        "local"
        if body.channel_id == WORKBENCH
        else st.reviewed_version(
            db,
            u,
            project_id,
            version,
            body.channel_id,
            body.confirm_live,
            body.confirmation_id,
            "metric",
        )
    )
    params = dict(
        _params(u, project_id, version), channel=body.channel_id, metric=body.metric
    )
    prior = db.execute(
        f"SELECT * FROM replay_metric_subs WHERE {_SCOPE} AND channel_id=:channel AND metric=:metric",
        params,
    ).fetchone()
    if prior:
        key = prior["id"]
        if (
            prior["op"] == body.op
            and prior["threshold"] == body.threshold
            and st.recipient(db, u["tenant"], key, body.channel_id) == recipient
        ):
            return {"id": key}
        _cancel(db, key)
        db.execute(
            "UPDATE replay_metric_subs SET op=?,threshold=? WHERE id=?",
            (body.op, body.threshold, key),
        )
    else:
        key = uid("metric_")
        db.execute(
            """INSERT INTO replay_metric_subs VALUES(
            :id,:tenant,:project,:ver,:owner,:channel,:metric,:scope,:op,:threshold,:at)""",
            dict(
                params,
                id=key,
                scope=option["scope"],
                op=body.op,
                threshold=body.threshold,
                at=now(),
            ),
        )
    st.bind_recipient(db, u["tenant"], key, body.channel_id, recipient)
    audit(
        db,
        u,
        "voice.metric.subscribe",
        key,
        {"metric": body.metric, "op": body.op, "threshold": body.threshold},
    )
    return {"id": key}


@router.post("/{ident}/delete")
def unsubscribe(project_id: str, version: int, ident: str, u=U, db=DB):
    st.scope(db, u, project_id, version)
    if not db.execute(
        f"DELETE FROM replay_metric_subs WHERE {_SCOPE} AND id=:id",
        dict(_params(u, project_id, version), id=ident),
    ).rowcount:
        raise HTTPException(404, "找不到此订阅。")
    _cancel(db, ident)
    db.execute(
        "DELETE FROM replay_recipients WHERE tenant=? AND ref=?", (u["tenant"], ident)
    )
    audit(db, u, "voice.metric.unsubscribe", ident)
    return {"ok": True}


def enqueue(db, tenant, call_id, revision=0):
    """One indexed statement in the import/label transaction, no external I/O.

    Capture the score from the just-written index: later rule publications
    must not rewrite the intent evidence of a queued annotation.
    """
    db.execute(
        """INSERT INTO replay_metric_events(
      id,sub,tenant,project,ver,actor,channel_id,metric,scope,op,threshold,pos,call_id,
      revision,value,status,created_at,updated)
      SELECT 'event_'||lower(hex(randomblob(16))),s.id,s.tenant,s.project,s.ver,s.actor,
         s.channel_id,s.metric,s.scope,s.op,s.threshold,c.sequence,c.id,:revision,
         CASE s.metric WHEN 'turns' THEN json_array_length(i.machine)
              WHEN 'intent_errors' THEN (SELECT sum(j.value<>json_extract(i.machine,'$['||j.key||']'))
                   FROM json_each(i.labels) j WHERE j.value<>'') END,
         'pending',:at,:at
      FROM voice_calls c JOIN replay_metric_subs s
        ON s.tenant=c.tenant AND s.project=c.project_id AND s.ver=c.contract_version AND s.scope=:scope
      JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
      JOIN tenants t ON t.id=c.tenant
      JOIN memberships m ON m.tenant=s.tenant AND m.user_id=s.actor AND m.role='fde'
      JOIN users u ON u.id=m.user_id AND u.active=1
      WHERE c.tenant=:tenant AND c.id=:call
        AND (t.mode<>'io' OR s.metric NOT IN (SELECT value FROM json_each(:blocked)))
      ON CONFLICT(sub,call_id,revision) DO NOTHING""",
        {
            "tenant": tenant,
            "call": call_id,
            "blocked": _IO_BLOCKED,
            "revision": revision,
            "scope": "call" if revision else "contract",
            "at": now(),
        },
    )


def _single(db, event, contract, keys):
    from .voice_evaluation import compare
    from .voice_quality import _original, timing

    if not keys - {"turns", "intent_errors"}:
        return {}
    row = db.execute(
        """SELECT c.segments,l.segments,c.duration_ms FROM voice_calls c
        LEFT JOIN voice_labels l ON l.tenant=c.tenant AND l.call_id=c.id AND l.revision=?
        WHERE c.sequence=?""",
        (event["revision"], event["pos"]),
    ).fetchone()
    if row is None or (event["revision"] and not row[1]):
        raise HTTPException(404, "找不到标注版本。")
    labels = (
        load(row[1])
        if event["revision"]
        else _original({"segments": load(row[0])})["segments"]
    )
    values = {}
    if keys & {"response_ms", "silence_ms", "interruptions"}:
        report = timing(labels, row[2], contract, [])
        values.update(
            response_ms=max(
                (
                    t["response_ms"]
                    for t in report["turns"]
                    if t["response_ms"] is not None
                ),
                default=None,
            ),
            interruptions=len(report["overlaps"]),
            silence_ms=report["longest_ms"],
        )
    if "cer" in keys and event["revision"]:
        values["cer"] = compare(load(row[0]), labels)["cer"]
    return values


def _context(event):
    return {"tenant": event["tenant"], "project": event["project"], "ver": event["ver"]}


def _evaluate(db, event, batch):
    context = _context(event)
    contract = voice.get_contract(db, event["tenant"], event["project"], event["ver"])
    pos = event["pos"]
    if not db.execute(
        f"""SELECT 1 FROM voice_calls WHERE sequence=:pos AND tenant=:tenant AND
        project_id=:project AND contract_version=:ver AND {VISIBLE_RESOURCE}""",
        dict(context, pos=pos),
    ).fetchone():
        return {}
    previous = {}
    excluded = "[]"
    if event["scope"] == "call":
        values = _single(db, event, contract, {r["metric"] for r in batch})
    else:
        viewer = db.execute(
            "SELECT mode FROM tenants WHERE id=?", (event["tenant"],)
        ).fetchone()
        if not viewer:
            return {}
        previous = _aggregate(db, event["tenant"], contract, viewer, pos - 1)
        values = _aggregate(db, event["tenant"], contract, viewer, pos)
        excluded = dump(
            [
                r[0]
                for r in db.execute(
                    f"{_HIDDEN} SELECT n FROM hidden WHERE n<=:pos",
                    dict(context, pos=pos),
                )
            ]
        )
    matches = {}
    for row in batch:
        key = row["metric"]
        value = values.get(key, row["value"])
        before = previous.get(key)
        compare = OPS[row["op"]]
        limit = row["threshold"]
        if (
            value is not None
            and compare(value, limit)
            and (before is None or not compare(before, limit))
        ):
            matches[row["id"]] = (value, excluded)
    return matches


def _process(connect, event):
    # Read all subscriptions for this source in one snapshot outside the writer.
    with connect() as db:
        batch = db.execute(
            """SELECT id,metric,op,threshold,value FROM replay_metric_events
            WHERE pos=? AND revision=? AND status='pending'""",
            (event["pos"], event["revision"]),
        ).fetchall()
        if not batch:
            return False
        try:
            matches = _evaluate(db, event, batch)
        except (HTTPException, ValueError, KeyError, TypeError, IndexError):
            # A missing or malformed immutable source cannot be retried. Do not
            # block unrelated subscriptions, invent a value or leak raw evidence.
            matches = None
    with connect(write=True) as db:
        for row in batch:
            key = row["id"]
            if matches is None:
                db.execute(
                    """UPDATE replay_metric_events SET status='failed',value=NULL,
                    detail='指标证据不可用，未发送。',updated=? WHERE id=? AND status='pending'""",
                    (now(), key),
                )
            elif key in matches:
                db.execute(
                    """UPDATE replay_metric_events SET status='queued',value=?,excluded=?,updated=?
                   WHERE id=? AND status='pending'""",
                    (*matches[key], now(), key),
                )
            else:
                db.execute(
                    "DELETE FROM replay_metric_events WHERE id=? AND status='pending'",
                    (key,),
                )
    return matches is not None and event["id"] in matches


def _deliver(connect, key):
    with connect(write=True) as db:
        event = db.execute(
            "SELECT * FROM replay_metric_events WHERE id=? AND status='queued'", (key,)
        ).fetchone()
        if not event:
            return
        # The subscription owns the confirmed recipient. Reconfirmation first
        # cancels pending/queued events; a claimed send keeps its original hash.
        recipient = st.recipient(db, event["tenant"], event["sub"], event["channel_id"])
        person = membership(db, event["actor"], event["tenant"])
        allowed = (
            person
            and person["role"] == "fde"
            and (event["metric"] in SINGLE or event["metric"] in voice.METRICS)
            and voice._metric_allowed(person, event["metric"])
            and db.execute(
                f"""{_HIDDEN} SELECT 1 FROM replay_metric_events e JOIN replay_metric_subs s ON s.id=e.sub
            WHERE e.id=:id AND s.tenant=:tenant AND s.project=:project AND s.ver=:ver
              AND s.actor=e.actor AND s.channel_id=e.channel_id
              AND s.metric=e.metric AND s.scope=e.scope AND {_VISIBLE}""",
                dict(_context(event), id=key),
            ).fetchone()
        )
        if not allowed:
            db.execute(
                "UPDATE replay_metric_events SET status='cancelled',detail='授权、订阅或证据范围已变化。',updated=? WHERE id=?",
                (now(), key),
            )
            return
        if event["channel_id"] == WORKBENCH:
            db.execute(
                "UPDATE replay_metric_events SET status='recorded',detail='已记录到标注工作台。',updated=? WHERE id=?",
                (now(), key),
            )
            return
        # The recipient belongs to this attempt. Reconfirming a subscription
        # later cannot move an old receipt to the newly configured group.
        db.execute(
            "INSERT INTO replay_metric_receipts(event,recipient) VALUES(?,?)",
            (key, recipient),
        )
        db.execute(
            "UPDATE replay_metric_events SET status='sending',updated=? WHERE id=?",
            (now(), key),
        )
    metric = event["metric"]
    label, unit = (SINGLE[metric] if metric in SINGLE else voice.METRICS[metric])[:2]
    message = {
        "title": "语音指标订阅提醒",
        "text": f"{label}为 {event['value']:.8g}{unit}，触发条件为 {SYMBOL[event['op']]} {event['threshold']:.8g}{unit}。请在工作台核对。",
    }
    result = replay_notify.deliver(
        event["tenant"], event["channel_id"], message, key, expected_version=recipient
    )
    with connect(write=True) as db:
        # A second worker may have expired the lease while the original
        # request was still in flight. Only its first reply can settle it.
        if db.execute(
            """UPDATE replay_metric_receipts SET uncertain=?
                WHERE event=? AND uncertain IS NULL""",
            (int(bool(result.get("uncertain"))), key),
        ).rowcount:
            db.execute(
                """UPDATE replay_metric_events SET status=?,detail=?,updated=?
                   WHERE id=? AND (status='sending' OR (status='failed' AND detail=?))""",
                (result["status"], result["detail"], now(), key, _INTERRUPTED),
            )


def deliver_once(connect):
    with connect() as db:
        event = db.execute(
            """SELECT * FROM replay_metric_events WHERE status IN ('queued','pending')
            OR (status='sending' AND updated<?) ORDER BY updated,id LIMIT 1""",
            (st.future(-300),),
        ).fetchone()
    if not event:
        return False
    if event["status"] == "sending":
        with connect(write=True) as db:
            db.execute(
                """UPDATE replay_metric_events SET status='failed',detail=?,updated=?
               WHERE id=? AND status='sending' AND updated=?""",
                (_INTERRUPTED, now(), event["id"], event["updated"]),
            )
    elif event["status"] != "pending" or _process(connect, event):
        _deliver(connect, event["id"])
    return True
