"""Tenant-only business meanings over the existing saved, authorized structure."""

from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import Field, model_validator

from . import site_model, site_scan
from .core import dump, load, now, uid
from .delivery_store import (
    DB,
    Command,
    Key,
    Strict,
    Text,
    U,
    Version,
    events,
    human,
    once,
    receive,
    record,
    stamp,
)

router = APIRouter()
Outcome = Literal["success", "failure", "pending"]


class Example(Strict):
    id: Key
    code: Key
    elapsed_hours: int = Field(ge=0, le=10**6)
    expected: Outcome


class Mapping(Command):
    target: Key
    binding: Key
    draft: Version
    id: Key | None = None
    previous: int = Field(ge=0, lt=2**31, default=0)
    name: Key
    primary: Key
    result: Key
    time: Key
    time_format: Literal["date", "iso8601", "unix_s", "unix_ms"] = "date"
    dependencies: list[Key] = Field(default_factory=list, max_length=40)
    meanings: dict[Key, Outcome] = Field(min_length=1, max_length=100)
    window_hours: int = Field(ge=1, le=10**6)
    examples: list[Example] = Field(min_length=2, max_length=200)
    reference: Text

    @model_validator(mode="after")
    def check(self):
        if (
            len({x.id for x in self.examples}) != len(self.examples)
            or len({self.primary, self.result, self.time}) != 3
            or len(set(self.dependencies)) != len(self.dependencies)
            or "success" not in self.meanings.values()
            or not {"success"} <= {x.expected for x in self.examples}
            or all(x.expected == "success" for x in self.examples)
        ):
            raise ValueError("请明确不同的主键、结果与事件时间，提供正反两类唯一用例")
        return self


def init(db):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS delivery_mappings(
          tenant TEXT,owner TEXT,target TEXT,binding TEXT,id TEXT,version INTEGER,
          draft INTEGER,payload TEXT,basis TEXT,report TEXT,state TEXT,created_at TEXT,
          PRIMARY KEY(tenant,id,version));
      CREATE INDEX IF NOT EXISTS delivery_mapping_scope ON delivery_mappings(tenant,owner,target,binding,id,version);
    """)


def _catalog(report):
    return {
        k: dict(
            key=k,
            label=title,
            kind="field" if field else "page" if typ == "page" else "schema",
            type=typ if field or typ == "page" else "schema",
            shape=typ,
        )
        for k, title, typ, field in site_model._features(
            report["pages"], report.get("contracts")
        )
    }


def _basis(spec, features):
    keys = {spec["primary"], spec["result"], spec["time"], *spec["dependencies"]}
    return {k: features.get(k, {}).get("shape") for k in sorted(keys)}


def _saved(db, u, target, binding):
    grant = next(
        (
            g
            for g in site_scan._grants(db, u)
            if g.site.target == target and g.binding == binding
        ),
        None,
    )
    data = site_scan._saved(db, grant) if grant else None
    if not data:
        raise HTTPException(404, "没有当前授权下的已保存结构。")
    return grant, data


def _current(db, scope):
    return db.execute(
        """SELECT * FROM delivery_mappings m WHERE tenant=? AND owner=? AND target=? AND binding=?
          AND version=(SELECT max(version) FROM delivery_mappings v WHERE v.tenant=m.tenant AND v.id=m.id)
          ORDER BY created_at DESC""",
        scope,
    ).fetchall()


def mapping(db, u, ident):
    row = db.execute(
        """SELECT * FROM delivery_mappings WHERE tenant=? AND owner=? AND id=? ORDER BY version DESC LIMIT 1""",
        (u["tenant"], u["id"], ident),
    ).fetchone()
    if not row:
        raise HTTPException(404, "映射不可见。")
    _, saved = _saved(db, u, row["target"], row["binding"])
    return row, saved


def _live_catalog(grant, report):
    # Check the approved sidecar again. Private examples and business values
    # never enter project_contracts. Only referenced shapes affect the rule.
    live = site_model.project_contracts(grant.site, report["pages"])
    return _catalog(dict(report, contracts=live)), live != report.get("contracts")


def verified(db, user, ident):
    row, saved = mapping(db, user, ident)
    grant, _ = _saved(db, user, row["target"], row["binding"])
    features, _ = _live_catalog(grant, saved["report"])
    if row["state"] != "verified" or _basis(load(row["payload"]), features) != load(
        row["basis"]
    ):
        raise HTTPException(409, "业务口径或依赖已变化，请重新核对映射和受影响用例。")
    return stamp([ident, row["version"], row["basis"], row["report"]])


def _item(row):
    return {
        **{
            k: row[k]
            for k in (
                "id",
                "target",
                "binding",
                "version",
                "draft",
                "state",
                "created_at",
            )
        },
        "rule": load(row["payload"]),
        "report": load(row["report"]),
    }


def _signal(db, row, revision, reason, passed=False):
    receive(
        db,
        row["tenant"],
        source="mapping",
        kind="mapping",
        ref=row["id"],
        owner=row["owner"],
        scope=[row["owner"], row["binding"], row["id"]],
        reason=reason,
        passed=passed,
        access="private",
        event=[revision, row["version"], reason],
        payload={
            "version": row["version"],
            "draft": revision,
            "cases": [x["id"] for x in load(row["payload"])["examples"]],
            "target": row["target"],
        },
    )


def on_save(db, u, grant, revision, report):
    """Only referenced fields, schemas and declarations can invalidate this rule."""
    features = _catalog(report)
    for row in _current(db, grant.scope):
        basis = load(row["basis"])
        current = _basis(load(row["payload"]), features)
        if current == basis or row["state"] == "stale":
            continue
        db.execute(
            "UPDATE delivery_mappings SET state='stale' WHERE tenant=? AND id=? AND version=?",
            (u["tenant"], row["id"], row["version"]),
        )
        changed = [k for k in basis if current[k] != basis[k]]
        record(
            db,
            u,
            "mapping",
            row["id"],
            row["version"],
            "structure",
            dict(draft=revision, changed=changed),
        )
        _signal(db, row, revision, "引用字段或接口换版，确认映射后复跑相关用例")


@router.get("/mappings")
def catalog(u=U, db=DB):
    human(u, "fde")
    result = []
    for grant in site_scan._grants(db, u):
        saved = site_scan._saved(db, grant)
        if not saved:
            continue
        report = saved["report"]
        contracts = report.get("contracts") or {}
        features = _catalog(report)
        live, changed = _live_catalog(grant, report)
        items = []
        for row in _current(db, grant.scope):
            item = _item(row)
            if _basis(item["rule"], live) != load(row["basis"]):
                item["state"] = "stale"
            items.append(item)
        approved = [x for x in items if x["state"] == "verified"]
        confirmed = set()
        for x in approved:
            confirmed.update(_basis(x["rule"], features))
        fields = {k for k, f in features.items() if f["kind"] == "field"}
        result.append(
            dict(
                target=grant.site.target,
                binding=grant.binding,
                product=report["product"],
                fingerprint=report["fingerprint"],
                draft=saved["revision"],
                needs_refresh=changed,
                features=[
                    {k: v for k, v in f.items() if k != "shape"}
                    for f in features.values()
                    if f["kind"] != "page"
                ],
                mappings=items,
                coverage=dict(
                    pages=len(report["pages"]),
                    allowed=len(grant.site.pages),
                    declared=None
                    if changed or contracts.get("gaps")
                    else contracts.get("declared"),
                    modeled=None
                    if changed or contracts.get("gaps")
                    else contracts.get("modeled"),
                    confirmed=len(confirmed & fields),
                    fields=len(fields),
                    passed=sum(x["report"]["passed"] for x in approved),
                    examples=sum(x["report"]["total"] for x in items),
                ),
            )
        )
    return {"sites": result}


def _save(db, u, body):
    grant, saved = _saved(db, u, body.target, body.binding)
    report = saved["report"]
    if saved["revision"] != body.draft or site_model.project_contracts(
        grant.site, report["pages"]
    ) != report.get("contracts"):
        raise HTTPException(409, "授权的草稿或接口清单已变化，请核对最新版本。")
    features = _catalog(report)
    ident = body.id or uid("map_")
    previous = next((r for r in _current(db, grant.scope) if r["id"] == ident), None)
    if (body.id and not previous) or (
        previous["version"] if previous else 0
    ) != body.previous:
        raise HTTPException(409, "当前租户的映射版本不符。")
    spec = body.model_dump(
        exclude={"target", "draft", "binding", "operation", "id", "previous"}
    )
    basis = _basis(spec, features)
    if any(v in (None, "unknown", "page") for v in basis.values()) or any(
        features[k]["kind"] != "field" for k in (body.primary, body.result, body.time)
    ):
        raise HTTPException(422, "请从本版已识别的字段和结构中选择依赖。")
    clock = {"date": "date", "iso8601": "text", "unix_s": "number", "unix_ms": "number"}
    if (
        features[body.primary]["type"] not in ("text", "number")
        or features[body.result]["type"] not in ("text", "number", "boolean", "enum")
        or features[body.time]["type"] != clock[body.time_format]
    ):
        raise HTTPException(
            422,
            "主键须为文本或数值，结果须为可分辨的状态，事件时间类型须匹配所选格式。",
        )
    checks = []
    for example in body.examples:
        actual = body.meanings.get(example.code, "unknown")
        if actual == "success" and example.elapsed_hours > body.window_hours:
            actual = "failure"
        checks.append(
            dict(
                id=example.id,
                expected=example.expected,
                actual=actual,
                passed=actual == example.expected,
            )
        )
    passed = sum(c["passed"] for c in checks)
    tested = {x.code for x in body.examples}
    missing = sorted(set(body.meanings) - tested)
    state = "verified" if passed == len(checks) and not missing else "failed"
    version = body.previous + 1
    result = dict(total=len(checks), passed=passed, checks=checks, untested=missing)
    db.execute(
        "INSERT INTO delivery_mappings VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            *grant.scope,
            ident,
            version,
            body.draft,
            dump(spec),
            dump(basis),
            dump(result),
            state,
            now(),
        ),
    )
    row, _ = mapping(db, u, ident)
    record(
        db,
        u,
        "mapping",
        ident,
        version,
        "confirm",
        dict(draft=body.draft, state=state, report=result),
    )
    _signal(
        db,
        row,
        body.draft,
        "已完成针对性复验"
        if state == "verified"
        else "状态字典与用例不符或缺少状态覆盖，请复核",
        state == "verified",
    )
    return dict(id=ident, version=version)


@router.post("/mappings")
def confirm(body: Mapping, u=U, db=DB):
    human(u, "fde")
    receipt = once(db, u, body, "mapping", lambda: _save(db, u, body))
    row, _ = mapping(db, u, receipt["id"])
    return dict(_item(row), receipt=receipt)


@router.get("/mappings/{ident}")
def history(ident: str, u=U, db=DB):
    human(u, "fde")
    row, _ = mapping(db, u, ident)
    versions = [
        _item(r)
        for r in db.execute(
            "SELECT * FROM delivery_mappings WHERE tenant=? AND owner=? AND id=? ORDER BY version DESC",
            (u["tenant"], u["id"], row["id"]),
        )
    ]
    return dict(versions=versions, events=events(db, u["tenant"], "mapping", ident))
