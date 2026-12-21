"""Contract-local, independently versioned intent procedures with editable drafts."""

import re
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from .cap_alignment import redact
from .core import actor, audit, digest, dump, get_db, load, now
from .voice_quality import WHERE, _scope
from .voice_steps import Definition, Strict, evaluate, validate

router = APIRouter(prefix="/api/voice", tags=["意图处理流程"])
PATH = "/projects/{project_id}/contracts/{version}/flows"
U, DB = Depends(actor), Depends(get_db)


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS voice_flows(
        tenant TEXT,project_id TEXT,contract_version INTEGER,intent TEXT,
        revision INTEGER NOT NULL,active_version INTEGER,draft TEXT,
        PRIMARY KEY(tenant,project_id,contract_version,intent)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS voice_flow_versions(
        tenant TEXT,project_id TEXT,contract_version INTEGER,intent TEXT,
        version INTEGER,definition TEXT NOT NULL,created_at TEXT NOT NULL,actor TEXT NOT NULL,
        PRIMARY KEY(tenant,project_id,contract_version,intent,version)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS voice_flow_operations(
        tenant TEXT,actor TEXT,operation TEXT,checksum TEXT NOT NULL,response TEXT NOT NULL,
        PRIMARY KEY(tenant,actor,operation)
    ) WITHOUT ROWID;
    """)


class Named(Strict):
    intent: str = Field(min_length=1, max_length=80)


class Command(Named):
    previous: int = Field(ge=0, le=2**31 - 1)
    operation: str = Field(pattern=r"^[A-Za-z0-9_-]{8,120}$")


class Edit(Command):
    definition: Definition


class Preview(Named):
    definition: Definition
    facts: dict[
        Annotated[str, Field(min_length=1, max_length=80)],
        Annotated[str, Field(max_length=500)],
    ] = Field(default_factory=dict, max_length=24)


def active_flow(db, u, project_id, version, intent):
    _scope(db, u, project_id, version)
    row = db.execute(
        """SELECT v.version,v.definition FROM voice_flows f JOIN voice_flow_versions v
        ON v.tenant=f.tenant AND v.project_id=f.project_id AND v.contract_version=f.contract_version
        AND v.intent=f.intent AND v.version=f.active_version
        WHERE f.tenant=? AND f.project_id=? AND f.contract_version=? AND f.intent=?""",
        (u["tenant"], project_id, version, intent),
    ).fetchone()
    if not row:
        raise HTTPException(409, "该意图未启用处理流程，请先核对配置。")
    definition = Definition.model_validate_json(row["definition"])
    if validate(definition, u["mode"]):
        raise HTTPException(409, "当前权限或流程条件已变化，请重新配置。")
    return row["version"], definition


@router.get(PATH)
def catalog(project_id: str, version: int, u=U, db=DB):
    _, _, rules = _scope(db, u, project_id, version)
    args = (u["tenant"], project_id, version)
    names = dict.fromkeys(r["intent"] for r in rules)
    params = dict(tenant=u["tenant"], project=project_id, version=version)
    for row in db.execute(
        f"""SELECT DISTINCT j.value FROM (SELECT i.labels {WHERE} AND i.revision>0) a
            JOIN json_each(a.labels) j WHERE j.value<>'' ORDER BY j.value""",
        params,
    ):
        names[row[0]] = None
    records: dict[str, dict] = {}
    for row in db.execute(
        """SELECT intent,revision,active_version,draft FROM voice_flows
        WHERE tenant=? AND project_id=? AND contract_version=? ORDER BY intent""",
        args,
    ):
        name = row["intent"]
        names[name] = None
        records[name] = dict(
            dict(row), draft=load(row["draft"]), active=None, history=[]
        )
    # Keep historical definitions immutable. The catalog presents the most recent twenty per intent.
    for row in db.execute(
        """SELECT intent,version,definition,created_at FROM voice_flow_versions v
        WHERE tenant=? AND project_id=? AND contract_version=? AND version>(
          SELECT max(x.version)-20 FROM voice_flow_versions x WHERE x.tenant=v.tenant
          AND x.project_id=v.project_id AND x.contract_version=v.contract_version AND x.intent=v.intent)
        ORDER BY intent,version DESC""",
        args,
    ):
        record = records[row["intent"]]
        doc = load(row["definition"])
        record["history"].append(
            dict(version=row["version"], definition=doc, created_at=row["created_at"])
        )
        if record["active_version"] == row["version"]:
            record["active"] = doc
    return {"intents": list(names), "items": list(records.values())}


@router.post(PATH + "/preview")
def preview(project_id: str, version: int, body: Preview, u=U, db=DB):
    _scope(db, u, project_id, version)
    issues = validate(body.definition, u["mode"])
    return {
        "issues": issues,
        "result": None if issues else evaluate(body.definition, body.facts),
    }


def _commit(db, u, project, version, body, action):
    _scope(db, u, project, version)
    tenant = u["tenant"]
    key = (tenant, project, version, body.intent)
    operation = body.operation
    # A random UUIDv4 can contain an eleven-digit run. In that case store only
    # a fingerprint in a namespace no submitted operation key can occupy.
    if redact(operation) != operation and re.fullmatch(
        r"[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}",
        operation,
        re.I,
    ):
        operation = "uuid:" + digest(operation)
    opkey = (tenant, u["id"], operation)
    text = dump(body.model_dump())
    checksum = digest(dump([action, project, version, text]))
    previous = db.execute(
        "SELECT checksum,response FROM voice_flow_operations WHERE tenant=? AND actor=? AND operation=?",
        opkey,
    ).fetchone()
    if previous:
        if previous["checksum"] != checksum:
            raise HTTPException(409, "操作号已用于其他流程变更。")
        return load(previous["response"])
    configuration = dump(body.model_dump(exclude={"operation"}))
    if redact(configuration) != configuration or (
        operation == body.operation and redact(operation) != operation
    ):
        raise HTTPException(422, "请移除配置中的个人联系方式或证件号。")
    current = db.execute(
        "SELECT revision,active_version,draft FROM voice_flows WHERE tenant=? AND project_id=? AND contract_version=? AND intent=?",
        key,
    ).fetchone()
    if body.previous != (current["revision"] if current else 0):
        raise HTTPException(
            409, "流程配置已变化。请保留本地修改，核对最新版本后再提交。"
        )
    revision = body.previous + 1
    active = current["active_version"] if current else None
    draft = current["draft"] if current else None
    issues = []
    if action == "pause":
        if not active:
            raise HTTPException(409, "尚未启用流程。")
        active = None
    else:
        issues = validate(body.definition, u["mode"])
        draft = dump(body.definition.model_dump())
        if action == "publish":
            if issues:
                raise HTTPException(422, " ".join(issues))
            active = db.execute(
                "SELECT coalesce(max(version),0)+1 FROM voice_flow_versions WHERE tenant=? AND project_id=? AND contract_version=? AND intent=?",
                key,
            ).fetchone()[0]
            db.execute(
                "INSERT INTO voice_flow_versions VALUES(?,?,?,?,?,?,?,?)",
                (*key, active, draft, now(), u["id"]),
            )
            draft = None
    db.execute(
        """INSERT INTO voice_flows VALUES(?,?,?,?,?,?,?)
        ON CONFLICT(tenant,project_id,contract_version,intent) DO UPDATE SET
        revision=excluded.revision,active_version=excluded.active_version,draft=excluded.draft""",
        (*key, revision, active, draft),
    )
    result = dict(revision=revision, active_version=active, issues=issues)
    db.execute(
        "INSERT INTO voice_flow_operations VALUES(?,?,?,?,?)",
        (*opkey, checksum, dump(result)),
    )
    audit(
        db,
        u,
        "voice.flow." + action,
        project,
        {
            "version": version,
            "intent": body.intent,
            "revision": revision,
            "active_version": active,
        },
    )
    return result


@router.post(PATH + "/draft")
def draft(project_id: str, version: int, body: Edit, u=U, db=DB):
    return _commit(db, u, project_id, version, body, "draft")


@router.post(PATH + "/publish")
def publish(project_id: str, version: int, body: Edit, u=U, db=DB):
    return _commit(db, u, project_id, version, body, "publish")


@router.post(PATH + "/pause")
def pause(project_id: str, version: int, body: Command, u=U, db=DB):
    return _commit(db, u, project_id, version, body, "pause")
