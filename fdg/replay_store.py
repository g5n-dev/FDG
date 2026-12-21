"""Contract-bound replay snapshots. Frozen references point to immutable call/label versions."""

from datetime import datetime, timedelta, timezone
import hmac
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator

from . import replay_notify, voice, voice_quality
from .core import VISIBLE_RESOURCE, audit, digest, dump, load, membership, now, uid

BASE = "/api/voice/projects/{project_id}/contracts/{version}/replays"
DONE = {"completed", "failed", "cancelled"}
Operation = Annotated[str, Field(pattern=r"^[0-9A-Za-z_-]{8,120}$")]
Channel = Annotated[str, Field(min_length=1, max_length=100)]
Confirmation = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
MISSING = "任务不存在、证据已隔离或无权访问。"


class Strict(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, str_strip_whitespace=True, allow_inf_nan=False
    )


class DestinationConfirmation(Strict):
    confirm_live: bool = False
    # User consent is transient. Never copy it into reports, templates or request hashes.
    confirmation_ids: dict[Channel, Confirmation] = Field(
        default_factory=dict, max_length=12, exclude=True
    )


class Action(DestinationConfirmation):
    operation: Operation


def _default_checks() -> list[Literal["intent", "timing"]]:
    return ["intent", "timing"]


class Start(Action):
    name: str = Field(min_length=1, max_length=80)
    scope: Literal["all", "risk", "labeled", "unlabeled"] = "all"
    checks: list[Literal["intent", "timing"]] = Field(
        default_factory=_default_checks, min_length=1, max_length=2
    )
    intent: str = Field(default="", max_length=80)
    min_accuracy: float = Field(default=90, ge=0, le=100)
    max_risk_rate: float = Field(default=10, ge=0, le=100)
    batch_size: int = Field(default=25, ge=1, le=25)
    min_labeled: int = Field(default=1, ge=1, le=100000)
    channels: list[Channel] = Field(default_factory=list, max_length=12)
    candidate: list[voice_quality.Rule] | None = Field(
        default=None, min_length=1, max_length=40
    )
    auto_optimize: bool = False
    auto_report: bool = True

    @model_validator(mode="after")
    def valid(self):
        if len(set(self.checks)) != len(self.checks) or len(set(self.channels)) != len(
            self.channels
        ):
            raise ValueError("评测项和通知渠道不能重复")
        if (self.auto_optimize or self.candidate) and "intent" not in self.checks:
            raise ValueError("候选对照需要意图评测")
        if self.candidate:
            if self.auto_optimize:
                raise ValueError("不能同时指定手工候选和自动优化")
            voice_quality.Candidate(previous=0, rules=self.candidate)
        if self.channels and not self.auto_report:
            raise ValueError("自动通知需要生成自动报告")
        return self


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS replay_jobs(
      id TEXT PRIMARY KEY,tenant TEXT NOT NULL,project TEXT NOT NULL,ver INTEGER NOT NULL,
      actor TEXT NOT NULL,operation TEXT NOT NULL,request_hash TEXT NOT NULL,
      status TEXT NOT NULL,created TEXT NOT NULL,updated TEXT NOT NULL,
      lease TEXT,until_time TEXT,doc TEXT NOT NULL,inputs TEXT NOT NULL,
      UNIQUE(tenant,actor,operation));
    CREATE INDEX IF NOT EXISTS replay_by_contract ON replay_jobs(tenant,project,ver,created DESC);
    CREATE INDEX IF NOT EXISTS replay_next ON replay_jobs(status,updated);
    CREATE TABLE IF NOT EXISTS replay_members(
      job TEXT NOT NULL REFERENCES replay_jobs(id),pos INTEGER NOT NULL,call_id TEXT NOT NULL,
      revision INTEGER NOT NULL,fingerprint TEXT NOT NULL,selected INTEGER NOT NULL,
      output TEXT,risk INTEGER,wrong INTEGER,unknown_label INTEGER,
      PRIMARY KEY(job,pos)) WITHOUT ROWID;
    CREATE INDEX IF NOT EXISTS replay_selected ON replay_members(job,selected,pos);
    CREATE TABLE IF NOT EXISTS replay_subs(
      id TEXT PRIMARY KEY,tenant TEXT,project TEXT,ver INTEGER,actor TEXT,channel_id TEXT,event TEXT,
      UNIQUE(tenant,project,ver,actor,channel_id));
    CREATE TABLE IF NOT EXISTS replay_outbox(
      id TEXT PRIMARY KEY,job TEXT REFERENCES replay_jobs(id),channel_id TEXT,actor TEXT,
      operation TEXT,sub_id TEXT,created TEXT,updated TEXT,status TEXT,doc TEXT,
      UNIQUE(job,actor,operation,channel_id));
    CREATE INDEX IF NOT EXISTS replay_delivery_queue ON replay_outbox(status,created);
    CREATE INDEX IF NOT EXISTS replay_delivery_history ON replay_outbox(job,actor,created);
    CREATE TABLE IF NOT EXISTS replay_schedules(
      id TEXT PRIMARY KEY,tenant TEXT,project TEXT,ver INTEGER,actor TEXT,template TEXT REFERENCES replay_jobs(id),
      operation TEXT,minutes INTEGER,next_at TEXT,enabled INTEGER,last_job TEXT,error TEXT,created TEXT,
      UNIQUE(tenant,actor,operation));
    CREATE INDEX IF NOT EXISTS replay_due ON replay_schedules(enabled,next_at);
    CREATE TABLE IF NOT EXISTS replay_confirmation_key(
      id INTEGER PRIMARY KEY CHECK(id=1), secret BLOB NOT NULL);
    INSERT OR IGNORE INTO replay_confirmation_key VALUES(1,randomblob(32));
    CREATE TABLE IF NOT EXISTS replay_recipients(
      tenant TEXT NOT NULL,ref TEXT NOT NULL,channel_id TEXT NOT NULL,
      version TEXT NOT NULL,PRIMARY KEY(tenant,ref,channel_id)) WITHOUT ROWID;
    CREATE TRIGGER IF NOT EXISTS replay_remove_recipient AFTER DELETE ON replay_subs
      BEGIN DELETE FROM replay_recipients WHERE tenant=OLD.tenant AND ref=OLD.id; END;
    CREATE TABLE IF NOT EXISTS replay_grants(
      id TEXT PRIMARY KEY REFERENCES delegates(id),tenant TEXT NOT NULL,project TEXT NOT NULL,ver INTEGER NOT NULL,
      template TEXT NOT NULL REFERENCES replay_jobs(id),tools TEXT NOT NULL);
    """)


def future(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def scope(db, u, pid, v):
    voice._authorize(u)
    return voice.get_contract(db, u["tenant"], pid, v)


def _confirmation(db, u, pid, v, purpose):
    # Persist a local random key so concurrent workers and restarts agree.
    # Bind the visible selection without exposing the address or its raw digest.
    secret = db.execute(
        "SELECT secret FROM replay_confirmation_key WHERE id=1"
    ).fetchone()[0]

    def identifier(channel, recipient):
        data = dump(
            [u["tenant"], u["id"], pid, v, purpose, channel, recipient]
        ).encode()
        return hmac.digest(secret, data, "sha256").hex()

    return identifier


def choices(db, u, pid, v, purpose="replay"):
    return replay_notify.channels(
        u["tenant"], confirmation=_confirmation(db, u, pid, v, purpose)
    )


def reviewed_version(db, u, pid, v, key, confirmed, confirmation_id, purpose="replay"):
    version = replay_notify.recipient_version(u["tenant"], key)
    if version == "preview":
        return version
    if not version and not confirmation_id:
        raise HTTPException(422, "通知渠道不可用。")
    if (
        not confirmed
        or not confirmation_id
        or not version
        or not hmac.compare_digest(
            confirmation_id, _confirmation(db, u, pid, v, purpose)(key, version)
        )
    ):
        raise HTTPException(
            409,
            "通知目标已变化或缺少确认。请刷新渠道，向管理员核对收件范围后重新确认。",
        )
    return version


def recipient(db, tenant, ref, key):
    # Historical real destinations have no consent snapshot. Never upgrade
    # them by guessing from the current configuration.
    row = db.execute(
        "SELECT version FROM replay_recipients WHERE tenant=? AND ref=? AND channel_id=?",
        (tenant, ref, key),
    ).fetchone()
    return row[0] if row else ("preview" if key.startswith("preview-") else "")


def bind_recipient(db, tenant, ref, key, version):
    db.execute(
        """INSERT INTO replay_recipients VALUES(?,?,?,?)
        ON CONFLICT(tenant,ref,channel_id) DO UPDATE SET version=excluded.version""",
        (tenant, ref, key, version),
    )


def bind_subscription(db, u, pid, v, key, version):
    tenant = u["tenant"]
    sub = db.execute(
        """SELECT id FROM replay_subs WHERE tenant=? AND project=? AND ver=?
        AND actor=? AND channel_id=?""",
        (tenant, pid, v, u["id"], key),
    ).fetchone()
    if not sub:
        raise HTTPException(409, "请重新核对订阅。")
    bind_recipient(db, tenant, sub[0], key, version)


def bind_schedule(db, u, sid, template, body):
    for key in load(template["doc"])["plan"]["channels"]:
        version = reviewed_version(
            db,
            u,
            template["project"],
            template["ver"],
            key,
            body.confirm_live,
            body.confirmation_ids.get(key),
        )
        bind_recipient(db, u["tenant"], sid, key, version)


def owner(db, row):
    person = membership(db, row["actor"], row["tenant"])
    if not person or person["role"] != "fde":
        raise HTTPException(403, "任务发起人的权限已变更。")
    return dict(person, is_agent=False)


# Contract totals depend on every visible source, including unselected calls.
# Revalidate those sources even for aggregate reads and old shared links.
VISIBLE_JOB = f"""NOT EXISTS(SELECT 1 FROM replay_members m WHERE m.job=j.id AND NOT EXISTS(
    SELECT 1 FROM voice_calls c WHERE c.sequence=m.pos AND c.tenant=j.tenant AND c.project_id=j.project
    AND c.contract_version=j.ver AND c.id=m.call_id AND c.fingerprint=m.fingerprint AND {VISIBLE_RESOURCE}))"""


def get_job(db, t, pid, v, ident):
    row = db.execute(
        f"""SELECT j.* FROM replay_jobs j WHERE j.tenant=:tenant AND j.project=:p
      AND j.ver=:v AND j.id=:id AND {VISIBLE_JOB}""",
        dict(tenant=t, p=pid, v=v, id=ident),
    ).fetchone()
    if not row:
        raise HTTPException(404, MISSING)
    return row


def _present(doc):
    d = load(doc)
    d.pop("delegate_id", None)
    d.pop("cursor", None)
    progress = d.pop("step_count", 0)
    d["step_processed"] = progress if d["stage"] in ("intent", "timing") else 0
    d.pop("share_owner", None)
    if d["share"] and d["share"]["expires_at"] <= now():
        d["share"] = None
    return d


def history(db, tenant, pid, version, *, status="", limit=200, offset=0):
    # Materialize visible calls once for all jobs in this request. Recomputing
    # per request keeps revocations and family holdouts effective immediately.
    rev, _ = voice_quality._rules(db, tenant, pid, version)
    rows = db.execute(
        f"""
        WITH visible AS MATERIALIZED (
            SELECT c.sequence AS pos,c.id,c.fingerprint,i.revision
            FROM voice_calls c LEFT JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
            WHERE c.tenant=:tenant AND c.project_id=:p AND c.contract_version=:v AND {VISIBLE_RESOURCE}
        ), eligible AS MATERIALIZED (
            SELECT j.id,j.created,j.rowid AS ordinal FROM replay_jobs j
            WHERE j.tenant=:tenant AND j.project=:p AND j.ver=:v
            AND (:status='' OR j.status=:status) AND NOT EXISTS (
                SELECT 1 FROM replay_members m LEFT JOIN visible c ON m.pos=c.pos
                WHERE m.job=j.id AND (c.id IS NULL OR c.id<>m.call_id OR c.fingerprint<>m.fingerprint))
        ), page AS (
            SELECT * FROM eligible ORDER BY created DESC,ordinal DESC LIMIT :n OFFSET :off
        )
        SELECT cnt.total,j.doc,
            ((SELECT max(pos) FROM visible)>json_extract(j.inputs,'$.cutoff') OR EXISTS(
             SELECT 1 FROM replay_members m JOIN visible c ON c.pos=m.pos
             WHERE m.job=j.id AND m.selected=1 AND c.revision<>m.revision)) AS stale
        FROM (SELECT count(*) AS total FROM eligible) cnt
        LEFT JOIN page ON 1 LEFT JOIN replay_jobs j ON j.id=page.id
        ORDER BY page.created DESC,page.ordinal DESC""",
        dict(tenant=tenant, p=pid, v=version, status=status, n=limit, off=offset),
    )
    total, items = 0, []
    for row in rows:
        total = row["total"]
        if row["doc"] is not None:
            d = _present(row["doc"])
            d["stale"] = rev != d["rule_version"] or bool(row["stale"])
            items.append(d)
    return items, total


def public(db, row):
    d = _present(row["doc"])
    data = load(row["inputs"])
    rev, _ = voice_quality._rules(db, row["tenant"], row["project"], row["ver"])
    d["stale"] = rev != d["rule_version"] or bool(
        db.execute(
            f"""
        SELECT EXISTS(SELECT 1 FROM voice_calls c WHERE tenant=:tenant AND project_id=:p
              AND contract_version=:v AND sequence>:cut AND {VISIBLE_RESOURCE}) OR EXISTS(
            SELECT 1 FROM replay_members m JOIN voice_index i ON i.tenant=:tenant AND i.call_id=m.call_id
            WHERE m.job=:job AND m.selected=1 AND i.revision<>m.revision)""",
            dict(
                tenant=row["tenant"],
                p=row["project"],
                v=row["ver"],
                cut=data["cutoff"],
                job=row["id"],
            ),
        ).fetchone()[0]
    )
    return d


def persist(db, d, inputs=None):
    db.execute(
        """UPDATE replay_jobs SET status=?,updated=?,doc=?,lease=NULL,until_time=NULL,
      inputs=coalesce(?,inputs) WHERE id=?""",
        (d["status"], now(), dump(d), dump(inputs) if inputs else None, d["id"]),
    )


def create(
    db,
    u,
    pid,
    v,
    request,
    *,
    source="manual",
    parent=None,
    delegate_id=None,
    schedule_id=None,
    baseline=None,
):
    t = u["tenant"]
    contract = scope(db, u, pid, v)
    plan = request.model_dump(exclude={"name", "operation", "confirm_live"})

    def fingerprint(settings):
        return digest(
            dump(
                [pid, v, request.name, settings, source, parent, delegate_id]
                + ([baseline] if baseline else [])
            )
        )

    fp = fingerprint(plan)
    explicit_batch = "batch_size" in request.model_fields_set
    prior = db.execute(
        """SELECT id,request_hash,json_type(inputs,'$.batch_size_explicit') batch_marker
        FROM replay_jobs WHERE tenant=? AND actor=? AND operation=?""",
        (t, u["id"], request.operation),
    ).fetchone()
    if prior:
        # Before the 20 -> 25 change only the effective batch size was stored.
        # Permit a read-only retry of that exact legacy plan, never a new job.
        if prior["request_hash"] != fp and not (
            prior["batch_marker"] is None
            and not explicit_batch
            and source == "manual"
            and parent is None
            and delegate_id is None
            and prior["request_hash"] == fingerprint({**plan, "batch_size": 20})
        ):
            raise HTTPException(409, "该操作号已绑定其他任务或配置。")
        return public(db, get_job(db, t, pid, v, prior["id"]))
    versions = {}
    for key in plan["channels"]:
        if source == "schedule":
            version = replay_notify.recipient_version(t, key)
            if (
                not version
                or not schedule_id
                or version != recipient(db, t, schedule_id, key)
            ):
                raise HTTPException(409, "通知目标已变更，请复核后恢复计划。")
        else:
            version = reviewed_version(
                db,
                u,
                pid,
                v,
                key,
                request.confirm_live,
                request.confirmation_ids.get(key),
            )
        versions[key] = version
    rev, rules = voice_quality._rules(db, t, pid, v)
    if baseline:
        rules = baseline
    if plan["candidate"] == rules:
        raise HTTPException(422, "候选与当前规则相同，请先调整候选。")
    ident = uid("rp_")
    at = now()
    predicate = {
        "all": "1",
        "risk": "i.risks>0",
        "labeled": "i.revision>0",
        "unlabeled": "i.revision=0",
    }[plan["scope"]]
    params = dict(tenant=t, p=pid, v=v, intent=plan["intent"], job=ident)
    db.execute(
        """INSERT INTO replay_jobs(id,tenant,project,ver,actor,operation,request_hash,status,created,updated,doc,inputs)
        VALUES(?,?,?,?,?,?,?,'queued',?,?,'{}','{}')""",
        (ident, t, pid, v, u["id"], request.operation, fp, at, at),
    )
    db.execute(
        f"""INSERT INTO replay_members(job,pos,call_id,revision,fingerprint,selected)
      SELECT :job,c.sequence,c.id,i.revision,c.fingerprint,
           ({predicate}) AND (:intent='' OR EXISTS(SELECT 1 FROM json_each(i.intents) WHERE value=:intent))
      FROM voice_calls c JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
      WHERE c.tenant=:tenant AND c.project_id=:p AND c.contract_version=:v AND {VISIBLE_RESOURCE}""",
        params,
    )
    total, cut, n = db.execute(
        "SELECT sum(selected),max(pos),count(*) FROM replay_members WHERE job=?",
        (ident,),
    ).fetchone()
    if not total:
        raise HTTPException(422, "当前筛选没有可回放的通话，请调整范围或先导入样本。")
    report, _ = voice._measure(db, t, contract, include_quality=True)
    if report["total"] != n:
        raise HTTPException(409, "通话索引不完整，请重新核对后运行。")
    limits = {
        k: contract[k]
        for k in ("response_limit_ms", "silence_limit_ms", "interruption_limit")
    }
    frozen = dict(
        cutoff=cut,
        batch_size_explicit=explicit_batch,
        rules=rules,
        limits=limits,
        north_star=report["north_star"],
        contract_verdict=report["verdict"],
        candidate=plan["candidate"],
    )
    phases = (
        (["optimize"] if plan["auto_optimize"] else [])
        + plan["checks"]
        + ["score"]
        + (["report"] if plan["auto_report"] else [])
    )
    doc = dict(
        id=ident,
        name=request.name,
        project_id=pid,
        contract_version=v,
        actor=u["id"],
        rule_version=rev,
        baseline_source="parent_candidate" if baseline else "active",
        created_at=at,
        started_at=None,
        finished_at=None,
        stage=phases[0],
        status="queued",
        plan=plan,
        total=total,
        processed=0,
        summary=None,
        verdict=None,
        share=None,
        error="",
        optimization="",
        report="",
        source=source,
        parent_id=parent,
        delegate_id=delegate_id,
        steps=[dict(key="freeze", status="completed", at=at)]
        + [dict(key=k, status="pending", at=None) for k in phases],
    )
    persist(db, doc, frozen)
    for key, version in versions.items():
        bind_recipient(db, t, ident, key, version)
    audit(
        db,
        u,
        "voice.replay.create",
        ident,
        dict(project=pid, version=v, total=total, source=source, delegate=delegate_id),
    )
    return public(db, get_job(db, t, pid, v, ident))


def restart(
    db,
    u,
    row,
    action,
    *,
    source="manual",
    optimize=None,
    delegate_id=None,
    schedule_id=None,
    baseline=None,
):
    d = load(row["doc"])
    plan = d["plan"].copy()
    if d["status"] not in DONE:
        raise HTTPException(409, "等待任务结束后再运行。")
    if source in ("agent", "assistant"):
        plan["channels"] = []
    if optimize is False:
        plan["auto_optimize"] = False
    if optimize is True:
        plan.update(auto_optimize=True, candidate=None)
        if "intent" not in plan["checks"]:
            plan["checks"].append("intent")
    return create(
        db,
        u,
        row["project"],
        row["ver"],
        Start(
            name=d["name"],
            confirmation_ids=action.confirmation_ids,
            **action.model_dump(),
            **plan,
        ),
        source=source,
        parent=d["id"],
        delegate_id=delegate_id,
        schedule_id=schedule_id,
        baseline=baseline,
    )


def cancel(db, u, row):
    d = load(row["doc"])
    if row["actor"] != u["id"]:
        raise HTTPException(403, "只能取消本人发起的任务。")
    if d["status"] == "cancelled":
        return d
    if d["status"] in DONE:
        raise HTTPException(409, "任务已经结束。")
    d.update(status="cancelled", finished_at=now())
    for s in d["steps"]:
        if s["status"] in ("pending", "running"):
            s.update(status="cancelled", at=now())
    persist(db, d)
    audit(db, u, "voice.replay.cancel", d["id"], {})
    return d


def subscriptions(db, t, p, v, who):
    return [
        dict(x)
        for x in db.execute(
            """SELECT id,channel_id,event,actor FROM replay_subs
        WHERE tenant=? AND project=? AND ver=? AND actor=? ORDER BY channel_id""",
            (t, p, v, who),
        )
    ]
