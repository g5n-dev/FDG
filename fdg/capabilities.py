"""Capability catalog, immutable import batches and tenant-bounded evidence lookups."""

from __future__ import annotations

import math
import re
import sqlite3
from collections import Counter
from dataclasses import dataclass
from itertools import combinations
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, ValidationError

from . import cap_models, result_access, result_evidence, site_scan, target_binding
from .cap_alignment import (
    FIELDS,
    MAX_BYTES,
    align,
    asof,
    check_scope,
    decode_json,
    digest,
    load_rows,
    receipt_fingerprint,
    snapshot_quality_sql,
    redact,
    reject,
    suggest,
)
from .cap_models import Body
from .workbench import (
    snapshot_binding_sql,
    require_model_access,
    _project_visible_sample,
    _trace_allowed,
    trace_allowed_sql,
)
from .cap_dialogues import dialogue_cases
from .cap_plugins import (
    ALIGN,
    CAPABILITIES,
    COMPOSITE,
    EXTRACT,
    READ_EVENTS,
    READ_TURNS,
    discover,
)
from .core import (
    actor,
    audit,
    dump,
    get_db,
    load,
    now,
    read_only,
    require,
    rows,
    sample_dict,
    uid,
    visible_sample,
)

router = APIRouter(prefix="/api/capabilities")
router.include_router(cap_models.router)
router.include_router(result_access.router)
router.include_router(site_scan.router)
U, DB = Depends(actor), Depends(get_db)
NOT_FOUND = "资源不存在或无权访问。"
# Use at every projection, including aggregate impact and import history.
VISIBLE = """coalesce(json_extract(s.meta,'$.family'),s.id) NOT IN
        (SELECT coalesce(json_extract(h.meta,'$.family'),h.id) FROM samples h
        WHERE h.tenant=? AND json_extract(h.meta,'$.holdout')=1)"""


def init(db: sqlite3.Connection):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS cap_directory_drafts(
        tenant TEXT NOT NULL, owner TEXT NOT NULL, platform TEXT NOT NULL,
        model_version TEXT NOT NULL, revision INTEGER NOT NULL, patch TEXT NOT NULL, fingerprints TEXT,
        PRIMARY KEY(tenant,owner,platform)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS cap_registry(
        tenant TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, capability TEXT NOT NULL,
        target TEXT NOT NULL, revision TEXT NOT NULL, origin TEXT NOT NULL, manifest TEXT NOT NULL,
        enabled INTEGER NOT NULL, created_at TEXT NOT NULL, PRIMARY KEY(tenant,id),
        UNIQUE(tenant,name,revision));
    CREATE TABLE IF NOT EXISTS cap_imports(
        tenant TEXT NOT NULL, id TEXT NOT NULL, name TEXT NOT NULL, target TEXT NOT NULL,
        fingerprint TEXT NOT NULL, mapping TEXT NOT NULL, stats TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY(tenant,id), UNIQUE(tenant,fingerprint));
    CREATE TABLE IF NOT EXISTS cap_source_events(
        tenant TEXT NOT NULL,target TEXT NOT NULL,environment TEXT NOT NULL,
        event_id TEXT NOT NULL,revision TEXT NOT NULL,request_id TEXT NOT NULL,
        fingerprint TEXT NOT NULL,
        PRIMARY KEY(tenant,target,environment,event_id,revision)
    ) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS cap_links(
        tenant TEXT NOT NULL, batch TEXT NOT NULL, sample TEXT NOT NULL,
        request_id TEXT NOT NULL, PRIMARY KEY (tenant,batch,request_id),
        FOREIGN KEY (tenant,batch) REFERENCES cap_imports(tenant,id),
        FOREIGN KEY (tenant,sample) REFERENCES samples(tenant,id));
    CREATE INDEX IF NOT EXISTS cap_links_sample ON cap_links(tenant,sample);
    """)
    if "fingerprints" not in {
        col[1] for col in db.execute("PRAGMA table_info(cap_directory_drafts)")
    }:
        db.execute("ALTER TABLE cap_directory_drafts ADD COLUMN fingerprints TEXT")
    cap_models.init(db)
    result_access.init(db)
    site_scan.init(db)
    result_evidence.init(db)
    # Release the tenant cursor before the first registry write, as in cap_models.
    for t in db.execute("SELECT id FROM tenants").fetchall():
        seed(db, t["id"])


def seed(db, tenant):
    cap_models.seed(db, tenant)
    for cap, target, ident in [
        (READ_TURNS, "service", "turns"),
        (READ_EVENTS, "booking", "receipts"),
        (ALIGN, "", "alignment"),
    ]:
        if (
            target
            and not db.execute(
                "SELECT 1 FROM targets WHERE tenant=? AND id=?", (tenant, target)
            ).fetchone()
        ):
            continue
        if (
            cap != READ_TURNS
            and db.execute("SELECT mode FROM tenants WHERE id=?", (tenant,)).fetchone()[
                0
            ]
            == "io"
        ):
            continue
        db.execute(
            "INSERT OR IGNORE INTO cap_registry VALUES(?,?,?,?,?,?,?,?,?,?)",
            (
                tenant,
                ident,
                CAPABILITIES[cap][0],
                cap,
                target,
                "1.0.0",
                "builtin",
                dump(
                    {"replay": "snapshot_only", "effects": "read", "dependencies": []}
                ),
                1,
                now(),
            ),
        )


def summary(db, tenant):
    result = db.execute(
        """SELECT
       (SELECT count(*) FROM targets WHERE tenant=?) AS connections,
       (SELECT count(*) FROM cap_models WHERE tenant=? AND active=1) AS models,
       (SELECT mode FROM tenants WHERE id=?) AS mode""",
        (tenant, tenant, tenant),
    ).fetchone()
    totals = dict(result)
    mode = totals.pop("mode")
    tools = _catalog_tools(db, {"tenant": tenant, "mode": mode})
    return dict(totals, tools=sum(t["ready"] for t in tools))


def dashboard_summary(db, tenant):
    # Keep these FDE-only accounting counts out of delegated summary.read.
    return {**summary(db, tenant), **cap_models.dashboard_usage(db, tenant)}


def _target(db, tenant, ident):
    target = db.execute(
        "SELECT id,name,kind,mode FROM targets WHERE tenant=? AND id=?", (tenant, ident)
    ).fetchone()
    if not target:
        reject(NOT_FOUND, 404)
    return dict(target)


def _entry(db, tenant, ident):
    item = db.execute(
        "SELECT * FROM cap_registry WHERE tenant=? AND id=?", (tenant, ident)
    ).fetchone()
    if not item:
        reject(NOT_FOUND, 404)
    return dict(item, manifest=_manifest(item["manifest"]))


def _manifest(raw):
    value = load(raw)
    return value if isinstance(value, dict) else {}


class _Reextract(HTTPException):
    def __init__(self):
        super().__init__(
            409, "组合依赖的来源、版本或契约已变化，请核对目标实例后重新提取。"
        )


def _permitted_tool(u, tool, sources):
    target = tool["target"]
    if target and target not in sources:
        return False
    return tool["capability"] == READ_TURNS or (
        u["mode"] == "full" and (not target or sources[target]["mode"] == "full")
    )


def _contract_digest(tenant, ident, origin, revision, target, capability, manifest):
    return digest(
        [
            tenant,
            ident,
            origin,
            revision,
            target,
            capability,
            {k: v for k, v in manifest.items() if k != "contract_digest"},
        ]
    )


def _check_binding(item, dependencies):
    """A successful check only permits replay of the tenant's own snapshot."""
    manifest = item["manifest"]
    if manifest.get("replay") != "snapshot_only" or manifest.get("effects") != "read":
        if item["origin"] == "subflow":
            raise _Reextract()
        reject("快照读取约束已变化，请重新登记。", 409)
    if item["origin"] == "builtin":
        bindings = {
            "turns": (READ_TURNS, "service"),
            "receipts": (READ_EVENTS, "booking"),
            "alignment": (ALIGN, ""),
        }
        if (
            bindings.get(item["id"]) != (item["capability"], item["target"])
            or dependencies
        ):
            reject("内置工具的能力或来源已变化。", 409)
        return
    if item["origin"] == "subflow":
        if (
            item["capability"] != COMPOSITE
            or [x["capability"] for x in dependencies] != EXTRACT
            or manifest.get("versions")
            != {x["id"]: x["revision"] for x in dependencies}
            or dependencies[0]["target"] != "service"
            or not dependencies[1]["target"]
            or manifest.get("bindings") != [_dependency_key(x) for x in dependencies]
        ):
            raise _Reextract()
        return
    if (
        dependencies
        or manifest.get("binding") != "snapshot_only"
        or manifest.get("contract_digest")
        != _contract_digest(
            item["tenant"],
            item["id"],
            item["origin"],
            item["revision"],
            item["target"],
            item["capability"],
            manifest,
        )
    ):
        reject("未核验当前版读取契约，或绑定已变化，请重新登记。", 409)


def _dependency_key(tool):
    return digest(
        [
            tool[k]
            for k in ("id", "origin", "revision", "target", "capability", "manifest")
        ]
    )


def _migration_key(tool):
    # The old configuration is evidence, even when its dependencies are broken.
    return digest(
        [tool["tenant"], tool["name"], tool["created_at"], _dependency_key(tool)]
    )


def _selected_binding(tool, sources):
    return digest([_dependency_key(tool), sources.get(tool["target"])])


def _target_fingerprint(db, tenant, target):
    row = db.execute(
        "SELECT kind,mode,config,created_at FROM targets WHERE tenant=? AND id=?",
        (tenant, target),
    ).fetchone()
    if not row:
        reject(NOT_FOUND, 404)
    return digest([tenant, target, *row])


def _verify_tool(db, u, tool, *, entries=None, sources=None, versions=None):
    keys = tool["manifest"].get("dependencies", [])
    if not isinstance(keys, list) or not all(isinstance(k, str) and k for k in keys):
        if tool["origin"] == "subflow":
            raise _Reextract()
        reject("工具依赖格式已变化，请重新登记。", 409)
    if entries is None:
        dependencies = [_entry(db, u["tenant"], ident) for ident in keys]
    else:
        if not all(k in entries for k in keys):
            raise _Reextract()
        dependencies = [entries[k] for k in keys]
    _check_binding(tool, dependencies)
    if tool["origin"] == "subflow":
        # Built-in adapters can retain their IDs and versions across a source
        # replacement. Never infer a missing historical binding from today's target.
        expected = {
            dep["target"]: versions.get(dep["target"])
            if versions is not None
            else _target_fingerprint(db, u["tenant"], dep["target"])
            for dep in dependencies
            if dep["target"]
        }
        if tool["manifest"].get("sources") != expected:
            raise _Reextract()
    for item in (tool, *dependencies):
        if item is not tool:
            _check_binding(item, [])
        if not item["enabled"]:
            reject("工具未启用。" if item is tool else "工具依赖已停用。", 409)
        target = item["target"]
        current = (
            sources
            if sources is not None
            else ({target: _target(db, u["tenant"], target)} if target else {})
        )
        if not _permitted_tool(u, item, current):
            reject("当前租户或工具来源仅允许使用会话数据。", 403)
        if target and current[target]["kind"] != CAPABILITIES[item["capability"]][3]:
            reject("工具来源类型已变化，请核对目标实例。", 409)
        if item["origin"] not in ("builtin", "subflow"):
            current_version = (
                versions.get(target)
                if versions is not None
                else _target_fingerprint(db, u["tenant"], target)
            )
            if current_version != item["manifest"].get("target_digest"):
                reject("来源已重新绑定，请复核后重新登记插件。", 409)


def _catalog_tools(db, u):
    t = u["tenant"]
    tools = rows(db, "SELECT * FROM cap_registry WHERE tenant=? ORDER BY rowid", (t,))
    targets = db.execute(
        "SELECT id,kind,mode,config,created_at FROM targets WHERE tenant=?", (t,)
    ).fetchall()
    sources = {r["id"]: r for r in targets}
    versions = {r["id"]: digest([t, *r]) for r in targets}
    entries = {p["id"]: p for p in tools}
    for p in tools:
        p["manifest"] = _manifest(p["manifest"])
    for p in tools:
        p.update(mode="snapshot_only", external_verified=False, binding="snapshot_only")
        try:
            _verify_tool(
                db,
                u,
                dict(p, enabled=True),
                entries=entries,
                sources=sources,
                versions=versions,
            )
        except HTTPException as exc:
            p.update(ready=False, can_enable=False, reason=exc.detail)
            if isinstance(exc, _Reextract) or (
                p["origin"] not in ("builtin", "subflow") and exc.status_code == 409
            ):
                p["binding"] = "blocked"
        else:
            if p["enabled"]:
                p["binding_digest"] = _selected_binding(p, versions)
            p.update(
                ready=bool(p["enabled"]),
                can_enable=True,
                reason="仅限快照演练，未验证外部服务或实际副作用。"
                if p["enabled"]
                else "工具未启用。",
            )
    if u["mode"] == "full":
        for p in tools:
            if p["origin"] != "subflow":
                continue
            if p["binding"] == "blocked":
                p["migration_key"] = _migration_key(p)
            migration = p["manifest"].get("migration")
            if not isinstance(migration, dict) or not isinstance(
                migration.get("id"), str
            ):
                continue
            previous = entries.get(migration["id"])
            if (
                previous
                and previous is not p
                and previous["origin"] == "subflow"
                and migration.get("key") == _migration_key(previous)
            ):
                p["replaces"] = previous["id"]
    return tools


def _snapshot_statistics(raw, size):
    """Invalid or incomplete stored counters are never evidence for a rate."""
    try:
        values = decode_json(raw)
    except HTTPException:
        return None
    fields = ("requests", "eligible", "false_claims", "unknown", "conflicts")
    if not isinstance(values, dict) or any(
        type(values.get(key)) is not int or not 0 <= values[key] <= size
        for key in fields
    ):
        return None
    if (
        values["requests"] != size
        or values["eligible"] + values["unknown"] != size
        or values["false_claims"] > values["eligible"]
        or values["conflicts"] > values["unknown"]
    ):
        return None
    return {key: values[key] for key in fields}


def _snapshot_bindings(tenant, targets):
    return {
        (t["id"], mode): digest(
            [tenant, t["id"], t["kind"], mode, t["config"], t["created_at"]]
        )
        for t in targets
        for mode in ("io", "full")
    }


def _matches_snapshot(bindings, ident, mode, binding):
    # The sample records effective permissions. A restricted tenant can
    # import only conversations even when its target supports full reads.
    return (
        mode in ("io", "full")
        and (ident, mode) in bindings
        and (
            binding == bindings[ident, mode]
            or (mode == "io" and binding == bindings[ident, "full"])
        )
    )


def _visible_imports(db, u, grants, target, before):
    tenant = u["tenant"]
    sources = db.execute(
        "SELECT id,kind,config,created_at FROM targets WHERE tenant=?", (tenant,)
    ).fetchall()
    bindings = _snapshot_bindings(tenant, sources)
    result_targets = {row["id"] for row in sources if row["kind"] == "result"}
    # A missing link must not make a partially visible batch look complete.
    # Match both directions: original membership and each request's exact link.
    candidates = db.execute(
        f"""WITH membership AS (
               SELECT s.meta ->> '$.snapshot_id' AS snapshot, count(*) AS size,
                      min(s.meta ->> '$.source_mode') AS mode
                 FROM samples s
                WHERE s.tenant=? AND s.meta ->> '$.snapshot_id' IS NOT NULL
                GROUP BY snapshot
             )
             SELECT b.id,b.name,b.target,b.stats,b.created_at,b.mapping,m.size,m.mode
             FROM cap_imports b JOIN membership m ON b.id=m.snapshot
             WHERE b.tenant=? AND (?='' OR b.target=?)
               AND (?='' OR b.rowid <= (SELECT rowid FROM cap_imports WHERE tenant=? AND id=?))
               AND m.size=(SELECT count(*) FROM cap_links l WHERE l.tenant=b.tenant AND l.batch=b.id)
               AND NOT EXISTS (
                   SELECT 1 FROM cap_result_checks r WHERE r.tenant=b.tenant AND r.batch=b.id
                   AND (r.target!=b.target OR NOT EXISTS (
                       SELECT 1 FROM json_each(?) g WHERE g.key=r.target AND g.value=r.grant_version))
               ) AND NOT EXISTS (
                   SELECT 1 FROM cap_links l LEFT JOIN samples s ON s.tenant=l.tenant AND s.id=l.sample
                   WHERE l.tenant=b.tenant AND l.batch=b.id AND (
                       s.id IS NULL OR s.meta ->> '$.snapshot_id' IS NOT b.id
                       OR s.meta ->> '$.target_id' IS NOT b.target
                       OR (json_type(s.meta,'$.target_instance_id') IS NOT NULL
                           AND s.meta ->> '$.target_instance_id' IS NOT b.target)
                       OR s.meta ->> '$.request_id' IS NOT l.request_id
                       OR s.meta ->> '$.source_mode' IS NOT m.mode
                       OR (m.mode='io' AND s.trace IS NOT '{{}}')
                       OR NOT ({VISIBLE}) OR (
                           coalesce(s.meta ->> '$.source_mode','full')!='io'
                           AND (?!='full' OR NOT EXISTS (
                               SELECT 1 FROM targets allowed
                               WHERE allowed.tenant=b.tenant AND allowed.id=b.target AND allowed.mode='full'
                           ))
                       )
                   )
               ) ORDER BY b.rowid DESC""",
        (
            tenant,
            tenant,
            target,
            target,
            before,
            tenant,
            before,
            dump(grants),
            tenant,
            u["mode"],
        ),
    )
    for record in candidates:
        batch = dict(record)
        size, mode = batch.pop("size"), batch.pop("mode")
        raw_mapping = batch.pop("mapping")
        ident = batch["target"]
        if ident in result_targets:
            projection = result_evidence.batch_projection(
                db, tenant, batch["id"], ident, grants.get(ident)
            )
            if not projection:
                continue
            batch["stats"] = projection[1]
            batch["stats_basis"] = "current_result"
        else:
            # Same ID does not prove the target is still the same installation.
            try:
                mapping = decode_json(raw_mapping)
            except HTTPException:
                continue
            if not isinstance(mapping, dict) or not _matches_snapshot(
                bindings, ident, mode, mapping.get("target_digest")
            ):
                continue
            stats = _snapshot_statistics(batch["stats"], size)
            original = db.execute(
                """SELECT min(detail) FROM events
                   WHERE tenant=? AND resource=? AND action='snapshot.import'
                   HAVING count(*)=1""",
                (tenant, batch["id"]),
            ).fetchone()
            # Compare independent records of the original decision. Today's
            # projection may legitimately differ after a receipt is corrected.
            if not original or _snapshot_statistics(original[0], size) != stats:
                stats = None
            if mode == "io" and stats and (stats["eligible"] or stats["conflicts"]):
                continue
            batch["stats"] = stats
            batch["stats_basis"] = "at_import"
        yield batch


@router.get("/catalog")
def catalog(u=U, db=DB, before_import: str = "", import_target: str = ""):
    require(u, "admin", "fde")
    t = u["tenant"]
    targets = rows(
        db, "SELECT id,name,kind,mode FROM targets WHERE tenant=? ORDER BY rowid", (t,)
    )
    tools = _catalog_tools(db, u)
    access = result_access.catalog(db, u)
    batches: list[dict] = []
    more = False
    stale = bool(before_import)
    if u["role"] == "fde":
        grants = {
            source["id"]: source["grant_version"]
            for source in access["sources"]
            if source["active"]
        }
        candidates = _visible_imports(db, u, grants, import_target, before_import)
        # Validate the cursor against the same current authorization and target.
        # A revoked or foreign cursor must never fall back to an unrelated page.
        if before_import:
            cursor = next(candidates, None)
            stale = not cursor or cursor["id"] != before_import
        if not stale:
            for batch in candidates:
                if len(batches) == 50:
                    more = True
                    break
                batches.append(batch)
    return {
        "targets": targets,
        "result_access": access,
        "plugins": tools,
        "imports": batches,
        "next_import": batches[-1]["id"] if more else None,
        "imports_stale": stale,
        "capabilities": {
            k: {"label": v[0], "input": v[1], "output": v[2]}
            for k, v in CAPABILITIES.items()
            if u["mode"] == "full" or k == READ_TURNS
        },
        "fields": list(FIELDS),
    }


# Only report fixed semantic labels and support counts. Imported field names,
# request IDs, examples, and checkpoint values can all contain private content.
_MODEL_FIELDS = {
    "request_id": "业务请求标识",
    "conversation_id": "会话标识",
    "turn_id": "回复轮次",
    "response": "目标回复",
    "replied_at": "回复时间",
    "observations": "可见观测点",
    "rule_id": "来源规则",
    "events": "业务回执记录",
    "status_at_reply": "回复时点状态",
}
_MODEL_STEPS = (
    ("request", "关联业务请求", "request_id"),
    ("rule", "匹配来源规则", "rule_id"),
    ("receipt", "核对回复时点回执", "status_at_reply"),
    ("reply", "输出业务回复", "response"),
    ("observe", "核对可见观测点", "observations"),
)


def _model_draft(target, counts):
    total, evidence = counts["samples"], counts["status_at_reply"]
    gaps = []
    if not total:
        gaps.append("暂无可归属的授权样本")
    else:
        for field in ("response", "replied_at"):
            if missing := total - counts[field]:
                gaps.append(f"{missing} 条样本缺少{_MODEL_FIELDS[field]}")
        if target["kind"] != "result" and not counts["full"]:
            gaps.append("现有样本仅含会话，无法核对业务回执")
        elif total > evidence:
            gaps.append(f"{total - evidence} 条样本缺少回复时点可核对的回执")
    return {
        "id": target["id"],
        "name": redact(target["name"]),
        "kind": target["kind"],
        "mode": target["mode"],
        "samples": total,
        "evidence": evidence,
        "fields": [
            {"key": key, "label": label, "count": counts[key]}
            for key, label in _MODEL_FIELDS.items()
            if counts[key]
        ],
        "steps": [
            {"key": key, "label": label, "count": counts[field]}
            for key, label, field in _MODEL_STEPS
            if counts[field]
        ],
        "gaps": gaps,
    }


class DirectoryPreview(Body):
    tenant: str = Field(min_length=1)
    platform: Literal["suite", "partial", "branches", "shared"]


# A fixed, offline directory response, not an address to fetch. Each menu
# advertises its application identity and declared identifier fields.
_DIRECTORY_KEYS = {
    "conversation_id": "会话编号",
    "ticket_id": "工单编号",
    "inspection_id": "质检任务编号",
    "ticket_status": "工单状态",
}
_PORTAL = "portal.office.invalid"
_SERVICE = (_PORTAL, "service", "智能客服", "service")
_DIRECTORY_PAGES = (
    (
        (*_SERVICE, "/service", ("conversation_id",)),
        (*_SERVICE, "/service/conversations", ("conversation_id", "ticket_id")),
        (*_SERVICE, "/service", ("conversation_id",)),
        (
            _PORTAL,
            "quality",
            "智能质检",
            "business",
            "/quality",
            ("inspection_id", "conversation_id"),
        ),
    ),
    (
        (
            "tickets.office.invalid",
            "tickets",
            "工单中心",
            "business",
            "/tickets",
            ("ticket_id", "ticket_status"),
        ),
    ),
)


# A small offline multinomial classifier. Vocabulary comes only from synthetic
# business terms. Neither hostnames nor customer records are training features.
_DIRECTORY_WORDS = {
    "智能客服": "客服 坐席 受理 接待 来电 service support service conversations agent hotline",
    "智能质检": "质检 复核 评分 抽检 合规 quality quality inspection_id inspection review audit",
    "工单管理": "工单 派单 结案 流转 办理 tickets tickets ticket_status dispatch ticketing cases",
    "订单管理": "订单 下单 退款 退货 交易 orders orders returns order_id sales billing",
    "仓储配送": "仓储 配送 仓库 物流 库存 shipments stock warehouse warehouse_id tracking",
}
_DIRECTORY_COUNTS = {
    label: Counter(text.split()) for label, text in _DIRECTORY_WORDS.items()
}
_DIRECTORY_TERMS = frozenset(
    term for counts in _DIRECTORY_COUNTS.values() for term in counts
)


def _directory_suggestion(app):
    # Presence only: adding duplicate menus must not amplify an inference.
    text = " ".join([app["name"], *app["paths"], *app["fields"]]).lower()
    parts = set(re.findall(r"[a-z][a-z0-9_]*", text))
    words = sorted(
        word
        for word in _DIRECTORY_TERMS
        if (word in parts if word.isascii() else word in text)
    )
    scores = {
        label: sum(
            math.log((counts[w] + 1) / (counts.total() + len(_DIRECTORY_TERMS)))
            for w in words
        )
        for label, counts in _DIRECTORY_COUNTS.items()
    }
    first, second = sorted(scores, key=scores.__getitem__, reverse=True)[:2]
    signals = [w for w in words if w in _DIRECTORY_COUNTS[first]]
    if len(signals) < 2 or scores[first] - scores[second] < math.log(2):
        return {"label": "待确认", "signals": []}
    return {"label": first, "signals": signals}


# The connector supplies one immutable, scoped page at a time. The offline
# adapter deliberately accepts no host, cookie or destination from the client.
@dataclass(frozen=True)
class _DirectoryPage:
    tenant: str
    platform: str
    number: int
    total: int
    revision: str
    entries: tuple
    authorized: bool = True


def _directory_pages(tenant: str, platform: str) -> tuple[_DirectoryPage, ...]:
    pages: tuple = _DIRECTORY_PAGES
    total = len(pages)
    if platform == "partial":
        pages = pages[:1]
    elif platform == "branches":
        branch = ("east.office.invalid", "service", "分部客服", "service")
        pages = (pages[0], (*pages[1], (*branch, "/service", ("conversation_id",))))
    scopes = [("main", "默认实例")] * len(pages)
    if platform == "shared":
        # Two installations expose the same application IDs and relative URLs.
        # The grant provides the partition, so it must never be guessed from a URL.
        scopes = [("north", "北区"), ("south", "南区")]
        pages = (pages[0], pages[0])
        total = len(pages)
    return tuple(
        _DirectoryPage(
            tenant,
            platform,
            n,
            total,
            "sim-1",
            tuple((*row, *scope) for row in rows),
        )
        for n, (rows, scope) in enumerate(zip(pages, scopes, strict=True), 1)
    )


def _directory_snapshot(tenant, platform):
    by_number = {}
    snapshot = None
    for page in _directory_pages(tenant, platform):
        if not page.authorized or page.tenant != tenant or page.platform != platform:
            reject("本次模拟授权范围已变化，请重新读取。", 403)
        scope = (page.total, page.revision)
        if (
            type(page.number) is not int
            or type(page.total) is not int
            or not 1 <= page.number <= page.total
            or not page.revision
            or (snapshot is not None and snapshot != scope)
            or by_number.setdefault(page.number, page) != page
        ):
            reject("模拟目录分页或版本不一致，请重新读取。", 409)
        snapshot = scope
    if snapshot is None:
        reject("没有收到模拟目录分页，请重试。", 409)
    return snapshot, dict(sorted(by_number.items()))


def _directory_version(body, revision, apps, pages, gaps):
    # A reproducible content label, never a grant or a claim of persistence.
    # Ignore menu order, duplicate appearances and pagination of a full read.
    contents = [
        [
            key,
            item["name"],
            item["kind"],
            item["instance_name"],
            sorted(item["paths"]),
            item["fields"],
            item["suggestion"],
        ]
        for key, item in sorted(apps.items())
    ]
    return digest(
        [body.tenant, body.platform, revision, contents, pages if gaps else None, gaps]
    )[:12]


def _directory_report(body: DirectoryPreview, u):
    """Simulate one tenant's grant locally without importing samples or binding targets."""
    require_model_access(u)
    if body.tenant != u["tenant"]:
        reject("授权目录与当前租户不一致。", 403)
    (total, revision), pages = _directory_snapshot(body.tenant, body.platform)
    gaps = [
        f"授权目录缺少第 {i} 页，仅展示已返回的应用。"
        for i in range(1, total + 1)
        if i not in pages
    ]
    apps: dict[tuple[str, str, str], dict] = {}
    instances: dict[str, str] = {}
    conflicts = set()
    manifest: dict[int, set[tuple[str, str, str]]] = {}
    for n, page in pages.items():
        keys_seen = manifest[n] = set()
        for domain, ident, name, kind, path, keys, instance, label in page.entries:
            domain = domain.lower().rstrip(".")
            if (
                not instance
                or not label
                or instances.setdefault(instance, label) != label
            ):
                reject("目录实例归属不一致，请重新读取。", 409)
            key = domain, ident, instance
            keys_seen.add(key)
            item = apps.setdefault(
                key,
                {
                    "id": ident,
                    "name": name,
                    "kind": kind,
                    "domain": domain,
                    "instance_id": instance,
                    "instance_name": label,
                    "paths": [],
                    "fields": {},
                },
            )
            if (
                item["name"] != name
                or item["kind"] != kind
                or not all((domain, ident, name, path))
                or kind not in ("service", "business")
                or any(field not in _DIRECTORY_KEYS for field in keys)
            ):
                conflicts.add(key)
                continue
            if path not in item["paths"]:
                item["paths"].append(path)
            for field in keys:
                item["fields"][field] = _DIRECTORY_KEYS[field]

    for identity in conflicts:
        del apps[identity]
    if conflicts:
        gaps.append(
            f"{len(conflicts)} 个应用的目录信息不一致，已排除，需核对后重新读取。"
        )
    candidates = []
    for left, right in combinations(apps.values(), 2):
        if left["instance_id"] != right["instance_id"]:
            continue
        for field, label in left["fields"].items():
            if field in right["fields"]:
                candidates.append(
                    {
                        "from": left["id"],
                        "from_domain": left["domain"],
                        "from_instance": left["instance_id"],
                        "to": right["id"],
                        "to_domain": right["domain"],
                        "to_instance": right["instance_id"],
                        "field": field,
                        "label": label,
                        "basis": f"两端授权字段均含{label}，尚未核对取值和关联方向。",
                        "verified": False,
                    }
                )
    for app in apps.values():
        app["suggestion"] = _directory_suggestion(app)
    model_version = _directory_version(body, revision, apps, list(pages), gaps)
    for app in apps.values():
        app["fields"] = [
            {"key": key, "label": label} for key, label in app["fields"].items()
        ]
        app["basis"] = [
            "应用标识、类型和字段来自模拟授权目录",
            f"按实例、域名和应用标识归并，去重后共 {len(app['paths'])} 个入口",
        ]
    return {
        "tenant": u["tenant"],
        "platform": body.platform,
        "simulated": True,
        "complete": not gaps,
        "pages": {"expected": total, "received": list(pages)},
        "model_version": model_version,
        "manifest": [
            {
                "page": n,
                "version": model_version,
                "entries": [
                    {"domain": d, "id": i, "instance_id": instance}
                    for d, i, instance in sorted(identities - conflicts)
                ],
            }
            for n, identities in manifest.items()
        ],
        "external_calls": 0,
        "systems": list(apps.values()),
        "candidates": candidates,
        "gaps": gaps,
    }


class _AppChange(Body):
    instance_id: str
    domain: str
    id: str
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=40,
        pattern=r"^[\p{L}\p{N}][\p{L}\p{N} _·()（）-]*$",
    )
    manual_type: str | None = None


class _RemovedCandidate(Body):
    from_instance: str
    from_domain: str
    source: str = Field(alias="from")
    to_instance: str
    to_domain: str
    to: str
    field: str


class _DraftPatch(Body):
    systems: list[_AppChange] = Field(max_length=128)
    removed: list[_RemovedCandidate] = Field(max_length=512)


class _ReviewFingerprints(Body):
    scope: str
    systems: list[str]
    removed: list[str]
    checksum: str


class DirectoryReview(DirectoryPreview):
    model_version: str = Field(pattern=r"^[0-9a-f]{12}$")
    base_revision: int = Field(strict=True, ge=0, le=9007199254740990)


class DirectorySave(DirectoryReview):
    patch: _DraftPatch
    repair_unverified: bool = Field(default=False, strict=True)


def _app_key(app):
    return app["instance_id"], app["domain"], app["id"]


def _candidate_identity(link):
    # Candidates represent shared fields. Menu reordering may swap their ends.
    ends = tuple(
        sorted(
            (link[f"{side}_instance"], link[f"{side}_domain"], link[side])
            for side in ("from", "to")
        )
    )
    return ends, link["field"]


def _draft_changes(patch):
    # Validated edits are unique. Page order and candidate direction are not edits.
    return (
        {_app_key(row): row for row in patch["systems"]},
        {_candidate_identity(link) for link in patch["removed"]},
    )


def _name_conflicts(systems, changed):
    names = Counter(
        (key[0], changed.get(key, app["name"]).casefold())
        for key, app in systems.items()
    )
    return {key for key, name in changed.items() if names[key[0], name.casefold()] > 1}


def _checked_patch(patch: _DraftPatch, report):
    if not patch.systems and not patch.removed:
        reject("草稿中没有可保存的调整。")
    systems = {_app_key(a): a for a in report["systems"]}
    changed = {}
    for edit in patch.systems:
        key = (edit.instance_id, edit.domain, edit.id)
        system = systems.get(key)
        if not system or key in changed:
            reject("请核对草稿里的应用和实例，不能重复调整同一应用。")
        if not edit.name and not edit.manual_type:
            reject("应用名称和业务类型至少调整一项。")
        if "name" in edit.model_fields_set and (
            not edit.name
            or edit.name == system["name"]
            or (
                edit.name.startswith(("北区", "南区"))
                and not edit.name.startswith(system["instance_name"])
            )
        ):
            reject("请核对应用名称与所属分区。")
        if (
            "manual_type" in edit.model_fields_set
            and edit.manual_type not in _DIRECTORY_WORDS
        ):
            reject("请核对草稿中的业务类型。")
        changed[key] = edit.name or system["name"]
    if _name_conflicts(systems, changed):
        reject("同一业务实例内的应用不能重名。")
    available = {
        _candidate_identity(item): item
        for item in report["candidates"]
        if not item["verified"]
    }
    result = patch.model_dump(by_alias=True, exclude_unset=True)
    for removal in result["removed"]:
        original = available.pop(_candidate_identity(removal), None)
        if not original:
            reject("请核对草稿里待移除的候选关系，不可跨实例或重复移除。")
        removal.update({field: original[field] for field in removal})
    return result


def _draft_row(db, u, report):
    return db.execute(
        """SELECT revision,model_version,patch,fingerprints FROM cap_directory_drafts
        WHERE tenant=? AND owner=? AND platform=?""",
        (u["tenant"], u["id"], report["platform"]),
    ).fetchone()


def _saved_draft(db, u, report):
    row = _draft_row(db, u, report)
    if row is None:
        return None
    saved = {"revision": row["revision"], "model_version": row["model_version"]}
    if report["complete"] and row["model_version"] == report["model_version"]:
        try:
            patch, proof = _stored_draft(row, u, report["platform"])
            # Validate the original record before normalizing link direction to
            # the current scan. Existing same-version drafts may predate proofs.
            if proof is not None and proof != _review_sources(report, patch):
                return saved
            saved["patch"] = _checked_patch(_DraftPatch.model_validate(patch), report)
        except (ValidationError, HTTPException):
            # Keep an incompatible previous revision replaceable, never replay it.
            pass
    return saved


@router.post("/discovery/preview")
def preview_directory(body: DirectoryPreview, u=U, db=DB):
    report = _directory_report(body, u)
    if saved := _saved_draft(db, u, report):
        report["saved_draft"] = saved
    return report


def _review_sources(report, patch):
    # Store only fingerprints. Menu ordering, page boundaries and edge direction
    # are immaterial, but changes to either endpoint invalidate a removed link.
    apps = {
        _app_key(app): digest(
            {
                **app,
                "paths": sorted(app["paths"]),
                "fields": sorted(app["fields"], key=lambda f: f["key"]),
            }
        )
        for app in report["systems"]
    }
    links = {}
    for link in report["candidates"]:
        if link["verified"] is not False:
            continue
        key = _candidate_identity(link)
        ends, _ = key
        details = {
            k: v
            for k, v in link.items()
            if k
            not in (
                "from",
                "from_instance",
                "from_domain",
                "to",
                "to_instance",
                "to_domain",
            )
        }
        links[key] = digest([ends, [apps[end] for end in ends], details])
    return {
        "scope": digest([report["tenant"], report["platform"], sorted(apps)]),
        "systems": [apps.get(_app_key(item)) for item in patch["systems"]],
        "removed": [links.get(_candidate_identity(item)) for item in patch["removed"]],
    }


def _review_checksum(u, platform, version, revision, patch, sources):
    # Keep evidence attached to this specific revision and these exact edits.
    return digest([u["tenant"], u["id"], platform, version, revision, patch, sources])


def _stored_draft(row, u, platform):
    """Validate the saved edit and its ownership before replay or cross-version review."""
    invalid = "无法核对旧草稿，请重新扫描并调整。"
    try:
        old = _DraftPatch.model_validate(decode_json(row["patch"])).model_dump(
            by_alias=True, exclude_unset=True
        )
        if row["fingerprints"] is None:
            return old, None
        proof = _ReviewFingerprints.model_validate(decode_json(row["fingerprints"]))
    except (ValidationError, HTTPException):
        reject(invalid, 409)
    saved = proof.model_dump(exclude={"checksum"})
    if any(
        len(old[k]) != len(saved[k]) for k in old
    ) or proof.checksum != _review_checksum(
        u, platform, row["model_version"], row["revision"], old, saved
    ):
        reject(invalid, 409)
    return old, saved


def _review_patch(row, u, report):
    invalid = "无法核对旧草稿，请重新扫描并调整。"
    old, saved = _stored_draft(row, u, report["platform"])
    result: dict[str, list] = {"systems": [], "removed": []}
    total = sum(map(len, old.values()))
    if not total:
        reject(invalid, 409)
    # Legacy drafts have no reliable baseline. Never reconstruct it from a new scan.
    if saved is None:
        return result, total
    current = _review_sources(report, old)
    if saved["scope"] != current["scope"]:
        return result, total
    for key in result:
        result[key] = [
            item
            for item, prior, fresh in zip(
                old[key], saved[key], current[key], strict=True
            )
            if fresh and prior == fresh
        ]
    # An unrelated rename can occupy a proposed name. Withholding one edit
    # can produce a further collision when its original name becomes visible.
    systems = {_app_key(app): app for app in report["systems"]}
    while result["systems"]:
        names = {
            _app_key(item): item.get("name", systems[_app_key(item)]["name"])
            for item in result["systems"]
        }
        conflicts = _name_conflicts(systems, names)
        if not conflicts:
            break
        result["systems"] = [
            item for item in result["systems"] if _app_key(item) not in conflicts
        ]
    if any(result.values()):
        try:
            result = _checked_patch(_DraftPatch.model_validate(result), report)
        except (ValidationError, HTTPException):
            reject(invalid, 409)
    return result, total - sum(map(len, result.values()))


@router.post("/discovery/drafts/review")
def review_directory_draft(body: DirectoryReview, u=U, db=DB):
    """Propose matching changes only. Neither apply nor save the old draft."""
    report = _directory_report(body, u)
    if not report["complete"] or report["model_version"] != body.model_version:
        reject("目录不完整或版本已变化，请重新扫描并核对。", 409)
    row = _draft_row(db, u, report)
    if (
        not row
        or row["revision"] != body.base_revision
        or row["model_version"] == body.model_version
        or not isinstance(row["model_version"], str)
        or not re.fullmatch(r"[0-9a-f]{12}", row["model_version"])
    ):
        reject("旧草稿已变化或不存在，请重新扫描后核对。", 409)
    patch, blocked = _review_patch(row, u, report)
    return {
        **body.model_dump(),
        "previous_model_version": row["model_version"],
        "patch": patch,
        "blocked": blocked,
    }


@router.post("/discovery/drafts")
def save_directory_draft(body: DirectorySave, u=U, db=DB):
    """Save only the caller's explicit, reversible adjustments to this scan."""
    report = _directory_report(body, u)
    if not report["complete"] or body.model_version != report["model_version"]:
        reject("目录不完整或版本已变化，请重新扫描并核对。", 409)
    patch = _checked_patch(body.patch, report)
    previous = _saved_draft(db, u, report)
    current = previous["revision"] if previous else 0
    if body.repair_unverified:
        # The original record may have been restored without a revision bump
        # after the user opened the confirmation. Never replace a valid draft.
        damaged = (
            previous
            and previous["model_version"] == body.model_version
            and body.base_revision == current
            and "patch" not in previous
        )
        replay = (
            previous
            and "patch" in previous
            and body.base_revision == current - 1
            and body.base_revision > 0
            and _draft_changes(previous["patch"]) == _draft_changes(patch)
        )
        if not (damaged or replay):
            reject("个人草稿已恢复或版本已变化，请重新扫描后核对。", 409)
    # The actor check, fresh scan, revision check and write share a BEGIN IMMEDIATE
    # transaction. An identical retry after a lost response adds no audit event.
    if (
        previous
        and "patch" in previous
        and body.base_revision in (current - 1, current)
        and _draft_changes(previous["patch"]) == _draft_changes(patch)
    ):
        saved = previous
    else:
        if body.base_revision != current:
            reject("草稿已在别处更新，请重新扫描后核对。", 409)
        sources = _review_sources(report, patch)
        sources["checksum"] = _review_checksum(
            u, body.platform, body.model_version, current + 1, patch, sources
        )
        db.execute(
            """INSERT INTO cap_directory_drafts(tenant,owner,platform,model_version,revision,patch,fingerprints)
                VALUES(?,?,?,?,?,?,?) ON CONFLICT(tenant,owner,platform) DO UPDATE SET
                model_version=excluded.model_version,revision=excluded.revision,
                patch=excluded.patch,fingerprints=excluded.fingerprints""",
            (
                u["tenant"],
                u["id"],
                body.platform,
                body.model_version,
                current + 1,
                dump(patch),
                dump(sources),
            ),
        )
        audit(
            db,
            u,
            "cap.draft.save",
            body.platform,
            {
                "revision": current + 1,
                "systems": len(patch["systems"]),
                "removed": len(patch["removed"]),
                **({"repaired_revision": current} if body.repair_unverified else {}),
            },
        )
        saved = {
            "revision": current + 1,
            "model_version": body.model_version,
            "patch": patch,
        }
    return {
        "tenant": u["tenant"],
        "platform": body.platform,
        "model_version": body.model_version,
        "saved_draft": saved,
    }


@router.get("/discovery")
def discovery(u=U, db=DB):
    """Derive independent model drafts from linked snapshots in this read transaction."""
    require_model_access(u)
    tenant = u["tenant"]
    grants = {s["id"] for s in result_access.catalog(db, u)["sources"] if s["active"]}
    targets = {
        t["id"]: t
        for t in db.execute(
            "SELECT id,name,kind,mode,config,created_at FROM targets WHERE tenant=? ORDER BY rowid",
            (tenant,),
        )
        if t["kind"] != "result" or t["id"] in grants
    }
    coverage = {ident: Counter() for ident in targets}
    unassigned = 0
    items = db.execute(
        f"""SELECT s.id,s.revision,s.meta,b.target,({snapshot_binding_sql("s")}) AS binding,
                   l.sample AS linked,r.target AS result_target,
                   CASE WHEN r.sample IS NOT NULL THEN s.chat END AS chat,
                   CASE WHEN t.mode='full' AND s.meta ->> '$.source_mode'='full'
                        THEN {snapshot_quality_sql("s")} END AS receipt_quality,
                   CASE WHEN t.mode='full' AND s.meta ->> '$.source_mode'='full'
                        AND fdg_snapshot_scope(s.meta,s.trace)
                        THEN s.trace ->> '$.rule_id' END AS rule_id
            FROM samples s
            LEFT JOIN cap_imports b ON b.tenant=s.tenant AND b.id=s.meta ->> '$.snapshot_id'
            LEFT JOIN cap_links l ON l.tenant=b.tenant AND l.batch=b.id
                AND l.request_id=s.meta ->> '$.request_id' AND l.sample=s.id
            LEFT JOIN targets t ON t.tenant=b.tenant AND t.id=b.target
            LEFT JOIN cap_result_checks r ON r.tenant=s.tenant AND r.sample=s.id
            WHERE s.tenant=? AND {VISIBLE}""",
        (tenant, tenant),
    )
    for row in items:
        meta = load(row["meta"], {})
        ident = row["target"]
        target = targets.get(ident)
        mode = meta.get("source_mode")
        if row["result_target"] is not None or (target and target["kind"] == "result"):
            # The separate grant, original request link and sample revision must
            # still match. Revoked records must not leak through unassigned counts.
            if (
                not target
                or target["kind"] != "result"
                or row["result_target"] != ident
            ):
                continue
            projection = {}
            result_evidence.project(db, u, sample_dict(row), projection)
            if projection.get("mode") != "result":
                continue
            known = projection["evidence_quality"] == "known"
        else:
            if target and mode == "full" and target["mode"] != "full":
                continue
            if (
                not target
                or not row["linked"]
                or ident != meta.get("target_id")
                or meta.get("target_instance_id", ident) != ident
                or not row["binding"]
            ):
                unassigned += 1
                continue
            known = False
        counts = coverage[ident]
        counts["samples"] += 1
        counts.update(
            key
            for key in _MODEL_FIELDS
            if key not in ("rule_id", "events", "status_at_reply") and meta.get(key)
        )
        if row["receipt_quality"] is not None:
            counts["full"] += 1
            counts["rule_id"] += bool(row["rule_id"])
            counts["events"] += row["receipt_quality"] > 0
            known = row["receipt_quality"] == 2
        counts["status_at_reply"] += known
    return {
        "tenant": tenant,
        "systems": [_model_draft(t, coverage[ident]) for ident, t in targets.items()],
        "unassigned": unassigned,
    }


class Target(Body):
    operation_id: target_binding.OperationId = ""
    name: str = Field(min_length=1, max_length=60)
    kind: Literal["business", "service", "result"]


@router.post("/targets")
def add_target(body: Target, u=U, db=DB):
    mode = "full" if body.kind == "business" else "io"
    return target_binding.register(db, u, body, mode, catalog=True)


class Source(Body):
    text: str = Field(min_length=1, max_length=MAX_BYTES)


@router.post("/discover")
def preview_tools(body: Source, u=U):
    require(u, "admin", "fde")
    return discover(body.text)


class Plugin(Source):
    name: str = Field(min_length=1, max_length=64)
    revision: str = Field(pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$")
    operation: str = Field(min_length=1, max_length=110)
    source_digest: str = Field(min_length=64, max_length=64)
    capability: Literal["booking.read_events@1", "conversation.read_turns@1"]
    target: str = Field(min_length=1, max_length=80)


@router.post("/plugins")
def register_plugin(body: Plugin, u=U, db=DB):
    require(u, "admin", "fde")
    spec = discover(body.text)
    if spec["digest"] != body.source_digest:
        reject("工具目录已变更，请重新发现并核对。", 409)
    selected = next(
        (p for p in spec["operations"] if p["operation"] == body.operation), None
    )
    if not selected or selected["binding"] != "snapshot_only":
        reject(selected["reason"] if selected else "请选择目录中的只读操作。")
    if selected["capability"] != body.capability:
        reject("所选操作和能力契约不匹配。")
    target = _target(db, u["tenant"], body.target)
    if target["kind"] != CAPABILITIES[body.capability][3] or (
        (u["mode"] != "full" or target["mode"] != "full")
        and body.capability != READ_TURNS
    ):
        reject("所选目标实例无法提供所需的读取类型。", 403)
    ident = uid("plg_")
    manifest = {
        "source_digest": spec["digest"],
        "operation": body.operation,
        "adapter": "snapshot",
        "binding": selected["binding"],
        "target_digest": _target_fingerprint(db, u["tenant"], body.target),
        "external_verified": False,
        "declaration": selected["effects"],
        "effects": "read",
        "dependencies": [],
        "replay": "snapshot_only",
    }
    manifest["contract_digest"] = _contract_digest(
        u["tenant"],
        ident,
        spec["source"],
        body.revision,
        body.target,
        body.capability,
        manifest,
    )
    db.execute(
        "INSERT INTO cap_registry VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            u["tenant"],
            ident,
            body.name,
            body.capability,
            body.target,
            body.revision,
            spec["source"],
            dump(manifest),
            0,
            now(),
        ),
    )
    audit(
        db,
        u,
        "plugin.register",
        ident,
        {"capability": body.capability, "digest": spec["digest"]},
    )
    return {
        "id": ident,
        "enabled": False,
        "mode": "snapshot_only",
        "external_verified": False,
    }


@router.post("/plugins/{ident}/status")
def change_plugin(ident: str, body: cap_models.ChangeState, u=U, db=DB):
    require(u, "admin", "fde")
    item = _entry(db, u["tenant"], ident)
    if body.active:
        _verify_tool(db, u, dict(item, enabled=True))
    db.execute(
        "UPDATE cap_registry SET enabled=? WHERE tenant=? AND id=?",
        (body.active, u["tenant"], ident),
    )
    audit(db, u, "plugin.status", ident, {"enabled": body.active})
    return {"enabled": body.active}


class Extract(Body):
    replaces: str | None = Field(None, min_length=1, max_length=100)
    expected_previous: str | None = Field(None, min_length=1, max_length=100)
    expected_bindings: list[str] | None = Field(None, min_length=3, max_length=3)
    name: str = Field(min_length=1, max_length=64)
    dependencies: list[str] = Field(min_length=3, max_length=3)
    revision: str = Field(
        default="1.0.0", pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$"
    )


@router.post("/tools")
def extract_tool(body: Extract, u=U, db=DB):
    require(u, "admin", "fde")
    if u["mode"] != "full":
        reject("当前缺少业务回执及对齐授权。", 403)
    dependencies = [_entry(db, u["tenant"], ident) for ident in body.dependencies]
    if [p["capability"] for p in dependencies] != EXTRACT:
        reject("请选择读取对话、读取回执和时点关联三个兼容步骤。")
    for dep in dependencies:
        _verify_tool(db, u, dep)
    if dependencies[0]["target"] != "service":
        reject(
            "会话来源与当前时点对齐工具不匹配，请选择当前客服平台的对话读取工具。", 409
        )
    sources = {
        p["target"]: _target_fingerprint(db, u["tenant"], p["target"])
        for p in dependencies
        if p["target"]
    }
    if body.expected_bindings is not None and body.expected_bindings != [
        _selected_binding(p, sources) for p in dependencies
    ]:
        reject("所选工具或来源已变化，请刷新后重新核对目标实例。", 409)
    manifest = {
        "dependencies": body.dependencies,
        "effects": "read",
        "replay": "snapshot_only",
        "versions": {p["id"]: p["revision"] for p in dependencies},
        "bindings": [_dependency_key(p) for p in dependencies],
        "sources": sources,
    }
    if body.replaces is not None or body.expected_previous is not None:
        if (
            not body.replaces
            or not body.expected_previous
            or not body.expected_bindings
        ):
            reject("请核对原工具版本和三个依赖的来源。", 409)
        # Recheck exactly the same eligibility shown in the catalog. A retired
        # dependency prevents invoking the old tool, not replacing it.
        previous = next(
            (p for p in _catalog_tools(db, u) if p["id"] == body.replaces), None
        )
        if not previous or previous.get("migration_key") != body.expected_previous:
            reject("原工具版本或可用状态已变化，请刷新后重新核对。", 409)
        manifest["migration"] = {"id": body.replaces, "key": body.expected_previous}
    ident = uid("tool_")
    db.execute(
        "INSERT INTO cap_registry VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            u["tenant"],
            ident,
            body.name,
            COMPOSITE,
            "",
            body.revision,
            "subflow",
            dump(manifest),
            1,
            now(),
        ),
    )
    audit(db, u, "tool.extract", ident, manifest["versions"])
    return {"id": ident, "manifest": manifest}


class ImportBody(Body):
    format: Literal["json", "csv", "dialogue"]
    content: str = Field(min_length=1, max_length=MAX_BYTES)
    target: str = Field(min_length=1, max_length=80)
    mapping: dict[str, str] | None = None
    status_map: dict[str, str] = Field(default_factory=dict, max_length=40)
    name: str = Field(default="预约会话", min_length=1, max_length=64)


class ImportReceipt(ImportBody):
    preview_digest: str = Field(min_length=64, max_length=64)


class Commit(ImportReceipt):
    confirmed_mapping: Literal[True]


def _source_events(cases, tenant, target):
    for row in cases:
        trace = row["dialogue"]["trace"] if "dialogue" in row else row
        for event in trace.get("events", []):
            if event.get("source_event_id"):
                yield (
                    tenant,
                    target,
                    event.get("environment", ""),
                    event["source_event_id"],
                    event.get("source_revision", ""),
                    row["request_id"],
                    receipt_fingerprint(event),
                )


def _check_source_events(db, cases, tenant, target):
    # A preview never reserves an event. The commit repeats the lookup in its
    # write transaction, so two conflicting simultaneous imports cannot both win.
    owners = {}
    conflict = "该来源事件已关联不同请求或同一版本的事实有冲突，请核对事件编号及修订。"
    for t, instance, env, event, rev, rid, payload in _source_events(
        cases, tenant, target
    ):
        key = t, instance, env, event
        if owners.setdefault(key, rid) != rid:
            reject(conflict)
        if db.execute(
            """SELECT 1 FROM cap_source_events WHERE tenant=? AND target=?
               AND environment=? AND event_id=?
               AND (request_id<>? OR (revision=? AND fingerprint<>?)) LIMIT 1""",
            (*key, rid, rev, payload),
        ).fetchone():
            reject(conflict)


def _environment_key(tenant, target, environment):
    return digest([tenant, target, environment]) if environment else ""


def _bind_families(db, tenant, target, cases, records, mode):
    """Match scopes across formats without exposing IO provenance in the sample."""
    protected = {
        row[0]
        for row in db.execute(
            "SELECT coalesce(json_extract(meta,'$.family'),id) FROM samples WHERE tenant=? AND json_extract(meta,'$.holdout')=1",
            (tenant,),
        )
    }
    existing: dict[tuple[str, str], set[str]] = {}
    legacy_io = set()
    held_requests = set()
    for env, rid, family, prior_mode, raw in db.execute(
        """SELECT s.meta ->> '$.environment',s.meta ->> '$.request_id',
                  coalesce(s.meta ->> '$.family',s.id),s.meta ->> '$.source_mode',b.mapping
           FROM samples s LEFT JOIN cap_imports b ON b.tenant=s.tenant
                AND b.target=? AND b.id=s.meta ->> '$.snapshot_id'
           WHERE s.tenant=? AND s.meta ->> '$.target_id'=? AND
           s.meta ->> '$.request_id' IN (SELECT value FROM json_each(?))""",
        (target, tenant, target, dump([row["request_id"] for row in cases])),
    ):
        if prior_mode == "io" and mode != "result":
            mapping = load(raw)
            if not isinstance(mapping, dict) or "io_scope" not in mapping:
                # Old IO snapshots discarded even explicitly supplied environments.
                legacy_io.add(rid)
                scope = ""
            else:
                scope = mapping["io_scope"]
                if not isinstance(scope, str) or (
                    scope and not re.fullmatch("[0-9a-f]{64}", scope)
                ):
                    reject("历史会话的环境标识无效，请先核对原批次。", 409)
        else:
            scope = _environment_key(tenant, target, env)
        existing.setdefault((scope, rid), set()).add(family)
        if family in protected:
            held_requests.add(rid)
    io_scope = ""
    for index, row in enumerate(cases):
        rid = row["request_id"]
        dialogue = "dialogue" in row
        meta = row["dialogue"]["meta"] if dialogue else row
        env = meta.get("environment", "")
        supplied = (
            meta["family"]
            if dialogue and records[index].get("meta", {}).get("family", "").strip()
            else None
        )
        scope = _environment_key(tenant, target, env)
        bound = existing.get((scope, rid), set())
        if (
            protected.intersection(bound)
            or supplied in protected
            or rid in protected
            or (mode != "result" and not env and rid in held_requests)
            or (
                rid in legacy_io and protected.intersection(existing.get(("", rid), ()))
            )
        ):
            reject("此来源家族不可用于当前批次。", 403)
        if mode == "io":
            if env and rid in legacy_io:
                reject("同号旧会话未记录环境，请先核对原批次。", 409)
            # Both parsers require a single environment per batch. Store only
            # its opaque key on the batch, never in chat, graph or exports.
            io_scope = scope
            meta.pop("environment", None)
            meta.pop("target_instance_id", None)
        if len(bound) > 1 or (bound and supplied and supplied not in bound):
            reject("同一来源请求已绑定其他同源族，请核对原批次。")
        original = "source:" + digest([tenant, target, rid])
        default = "source:" + digest([tenant, target, env, rid]) if env else original
        family = next(iter(bound), supplied or default)
        if family in protected:
            reject("此来源家族不可用于当前批次。", 403)
        # Preserve the import digest of legacy flat records with no environment.
        if dialogue or family != original:
            meta["family"] = family
    return io_scope


def _prepare(body, u, db, allow_draft):
    target = _target(db, u["tenant"], body.target)
    result = target["kind"] == "result"
    if result:
        target = result_access.require_source(db, u, target["id"])
    io_only = not result and (u["mode"] == "io" or target["mode"] == "io")
    is_dialogue = body.format == "dialogue"
    records, cols = load_rows(body.content, "json" if is_dialogue else body.format)
    for row in records:
        check_scope(row, u["tenant"])
    mapping = (
        {}
        if is_dialogue
        else (suggest(cols) if body.mapping is None else body.mapping.copy())
    )
    if result:
        mapping.pop("rule_id", None)
    if io_only:
        for key in ("status", "observed_at", "occurred_at", "events", "rule_id"):
            mapping.pop(key, None)
    if any(v not in cols for v in mapping.values() if v):
        reject("所选字段已变化，请重新探测。")
    preview = {
        "columns": cols,
        "mapping": mapping.copy(),
        "mode": "result" if result else "io" if io_only else "full",
        "source_count": len(records),
    }
    try:
        old = (
            result_evidence.prepare(db, u, target, records, mapping, body.format)
            if result
            else None
        )
        if is_dialogue:
            cases = dialogue_cases(records, u["tenant"], io_only, target=target["id"])
        else:
            cases = align(
                records,
                mapping,
                u["tenant"],
                body.status_map,
                io_only,
                target=target["id"],
            )
        io_scope = _bind_families(
            db, u["tenant"], target["id"], cases, records, preview["mode"]
        )
        _check_source_events(db, cases, u["tenant"], target["id"])
        if old:
            preview["supplement"] = True
            preview["supplement_id"] = old["sample"]
            cases[0].update(
                supplement_id=old["sample"],
                sample_revision=records[0]["sample_revision"],
            )
        fingerprint = digest(
            [u["tenant"], target, mapping, body.status_map, cases, "booking@1"]
        )
        if not result:
            # Mappings without business columns can produce identical cases in
            # both modes. A new preview must bind the effective read scope too.
            binding = _target_fingerprint(db, u["tenant"], body.target)
            if io_scope:
                fingerprint = digest([fingerprint, io_scope])
            bound = digest([fingerprint, binding])
            if not allow_draft:
                preview.update(
                    legacy_fingerprint=fingerprint,
                    bound_fingerprint=bound,
                    target_digest=binding,
                    io_scope=io_scope,
                )
            fingerprint = digest([bound, preview["mode"]])
        if old:
            result_evidence.validate_fill(old, cases[0], fingerprint)
    except HTTPException as err:
        if err.status_code != 422 or not allow_draft:
            raise
        return dict(preview, blocked=err.detail), []
    stats = result_evidence.statistics(cases)
    shown = cases[:10]
    if io_only and not is_dialogue:
        shown = [{k: v for k, v in item.items() if k != "family"} for item in shown]
    if result:
        shown = [
            {
                k: r[k]
                for k in (
                    "request_id",
                    "user",
                    "reply",
                    "replied_at",
                    "status",
                    "claim",
                    "eligible",
                    "quality",
                    "false_claim",
                    "reason",
                )
            }
            for r in shown
        ]
        for displayed in shown:
            displayed["status"] = displayed["status"] or "UNKNOWN"
    if is_dialogue:
        shown = [
            {k: v for k, v in case.items() if k != "dialogue"}
            | {
                "turns": case["dialogue"]["turns"],
                "cutoff": case["dialogue"]["meta"]["cutoff"],
                "fields": case["dialogue"]["meta"]["fields"],
                "tags": case["dialogue"]["tags"],
                "visible": len(case["dialogue"]["meta"]["observations"]),
                "internal": len(case["dialogue"]["trace"].get("checkpoints", [])),
            }
            for case in shown
        ]
    return dict(preview, preview_digest=fingerprint, stats=stats, cases=shown), cases


@router.post("/imports/preview")
def preview_import(body: ImportBody, u=U, db=DB):
    require(u, "fde")
    return _prepare(body, u, db, True)[0]


def _sample_data(item, tenant, io_only, batch, target, timestamp):
    ident = uid("case_")
    status = item["status"] or "UNKNOWN"
    if "dialogue" in item:
        d = item["dialogue"]
        meta = {
            **d["meta"],
            "request_id": item["request_id"],
            "response": item["reply"],
            "status": status,
            "eligible": item["eligible"],
            "holdout": False,
            "snapshot_id": batch,
            "target_id": target,
            "source_mode": "io" if io_only else "full",
            "evidence_quality": item["quality"],
            "reason": item["reason"],
            "claim": item["claim"],
            "claim_source": "文本规则",
            "false_claim": item["false_claim"],
        }
        return (
            tenant,
            ident,
            d["title"],
            d["turns"],
            d["score"],
            d["uncertainty"],
            dump(d["tags"]),
            dump(d["chat"]),
            dump(d["outputs"]),
            dump(d["trace"]),
            dump(meta),
            1,
            timestamp,
        )
    chat = [dict(turn=1, role="user", text=item["user"])] if item["user"] else []
    chat.append(dict(turn=1, role="assistant", text=item["reply"]))
    result = (
        {
            "state": {"status": status},
            "events": item["events"],
            "rule_id": item["rule_id"],
        }
        if not io_only
        else {}
    )
    meta = {
        "cutoff": 1,
        "question": "请根据本轮输入标注期望回复。",
        "fields": ["预期回复"],
        "complete": bool(item["user"]),
        "family": item.get("family")
        or "source:" + digest([tenant, target, item["request_id"]]),
        **{k: item[k] for k in ("target_instance_id", "environment") if k in item},
        "response": item["reply"],
        "status": status,
        "eligible": item["eligible"],
        "holdout": False,
        "request_id": item["request_id"],
        "snapshot_id": batch,
        "target_id": target,
        "source_mode": "io" if io_only else "full",
        "replied_at": item["replied_at"],
        "claim": item["claim"],
        "claim_source": item["claim_source"],
        "evidence_quality": item["quality"],
        "reason": item["reason"],
        "false_claim": item["false_claim"],
        "conversation_id": item["conversation_id"],
        "turn_id": item["turn_id"],
    }
    if item["false_claim"]:
        priority, uncertainty, tag = 95, 0.7, "误报"
    elif not item["eligible"]:
        priority, uncertainty, tag = 80, 0.85, "待核验"
    else:
        priority, uncertainty, tag = 60, 0.25, "可核验"
    return (
        tenant,
        ident,
        "预约 · " + redact(item["request_id"]),
        1,
        priority,
        uncertainty,
        dump(["文件导入", tag]),
        dump(chat),
        dump([item["reply"]]),
        dump(result),
        dump(meta),
        1,
        timestamp,
    )


def _store_events(db, cases, tenant, target):
    db.executemany(
        """INSERT INTO cap_source_events VALUES(?,?,?,?,?,?,?)
           ON CONFLICT(tenant,target,environment,event_id,revision) DO NOTHING""",
        _source_events(cases, tenant, target),
    )


def _checked_import(body, u, db):
    require(u, "fde")
    preview, cases = _prepare(body, u, db, False)
    if body.preview_digest not in (
        preview["preview_digest"],
        preview.get("bound_fingerprint"),
    ):
        reject("文件、字段映射、接入范围或目标已变化，请重新预览。", 409)
    return preview, cases


def _snapshot_mode(db, tenant, old, body, preview, cases):
    """Check the original binding and every visible request before reusing a batch."""
    conflict = "原批次的请求与样本关联不完整或来源已变化，请先人工核对。"
    try:
        mapping = decode_json(old["mapping"])
    except HTTPException:
        reject(conflict, 409)
    legacy = old["fingerprint"] == preview["legacy_fingerprint"]
    if (
        old["target"] != body.target
        or not isinstance(mapping, dict)
        or mapping.get("fields") != preview["mapping"]
        or mapping.get("states") != body.status_map
        or mapping.get("ontology") != "booking@1"
        or mapping.get("io_scope", "") != preview["io_scope"]
        or (
            "target_digest" in mapping
            if legacy
            else mapping.get("target_digest") != preview["target_digest"]
        )
    ):
        reject(conflict, 409)
    links = db.execute(
        f"""SELECT l.request_id,s.meta ->> '$.request_id' AS request,
                   s.meta ->> '$.snapshot_id' AS snapshot,s.meta ->> '$.target_id' AS target,
                   s.meta ->> '$.source_mode' AS mode,s.trace='{{}}' AS no_trace,
                   coalesce(s.meta ->> '$.environment','') AS environment
              FROM cap_links l JOIN samples s ON s.tenant=l.tenant AND s.id=l.sample
             WHERE l.tenant=? AND l.batch=? AND {VISIBLE}
               AND (json_type(s.meta,'$.target_instance_id') IS NULL
                    OR s.meta ->> '$.target_instance_id' = ?)""",
        (tenant, old["id"], tenant, body.target),
    ).fetchall()
    size = db.execute(
        "SELECT count(*) FROM samples WHERE tenant=? AND meta ->> '$.snapshot_id'=?",
        (tenant, old["id"]),
    ).fetchone()[0]
    expected = {
        row["request_id"]: (row["dialogue"]["meta"] if "dialogue" in row else row).get(
            "environment", ""
        )
        for row in cases
    }
    mode = links[0]["mode"] if links else None
    if (
        mode not in ("io", "full")
        or size != len(cases)
        or len(links) != size
        or any(
            link["request_id"] != link["request"]
            or link["target"] != body.target
            or link["snapshot"] != old["id"]
            or link["mode"] != mode
            or bool(link["no_trace"]) != (mode == "io")
            or link["environment"] != expected.get(link["request_id"])
            for link in links
        )
    ):
        reject(conflict, 409)
    return mode


def _existing_batch(body, u, db, preview, cases):
    tenant = u["tenant"]
    stale = body.preview_digest != preview["preview_digest"]
    # An old, mode-less preview can only acknowledge its exact committed row.
    # It must never create a new snapshot or silently pick a different version.
    keys = [body.preview_digest]
    if not stale and preview["mode"] != "result":
        keys.extend([preview["bound_fingerprint"], preview["legacy_fingerprint"]])
    for key in keys:
        old = db.execute(
            "SELECT id,target,mapping,fingerprint FROM cap_imports WHERE tenant=? AND fingerprint=?",
            (tenant, key),
        ).fetchone()
        if not old:
            continue
        if preview["mode"] == "result":
            source = result_access.require_source(db, u, body.target)
            projection = result_evidence.batch_projection(
                db, tenant, old["id"], body.target, source["grant_version"]
            )
            if not projection or set(projection[0]) != {
                case["request_id"] for case in cases
            }:
                reject("原批次的请求与样本关联已变化，请先核对。", 409)
            links, stats = projection
            return dict(
                id=old["id"],
                duplicate=True,
                first_sample=links[cases[0]["request_id"]],
                mode="result",
                stats=stats,
            )
        if _snapshot_mode(db, tenant, old, body, preview, cases) != preview["mode"]:
            if key == body.preview_digest:
                reject("原批次的接入范围已变化，请重新预览。", 409)
            # A valid older batch in the other scope does not consume this key.
            continue
        return {"id": old["id"], "duplicate": True, "stats": preview["stats"]}
    if stale:
        reject("旧版预览未找到同范围的原批次，请重新预览。", 409)
    return None


@router.post("/imports/receipt", dependencies=[Depends(read_only)])
def import_receipt(body: ImportReceipt, u=U, db=DB):
    """Check an exact preview without creating a batch, source event or supplement."""
    preview, cases = _checked_import(body, u, db)
    if sid := preview.get("supplement_id"):
        # _prepare already revalidated the original link, revision and current grant.
        row = db.execute(
            "SELECT batch FROM cap_result_checks WHERE tenant=? AND sample=? AND supplement=?",
            (u["tenant"], sid, body.preview_digest),
        ).fetchone()
        saved = (
            {"id": row["batch"], "first_sample": sid, "supplement": True}
            if row
            else None
        )
    else:
        saved = _existing_batch(body, u, db, preview, cases)
    if not saved:
        return {"status": "unconfirmed"}
    saved.pop("duplicate", None)  # A lookup cannot tell which submission created it.
    return {**saved, "status": "recorded", "preview_digest": body.preview_digest}


@router.post("/imports/commit")
def commit_import(body: Commit, u=U, db=DB):
    preview, cases = _checked_import(body, u, db)
    saved = _save_import(body, u, db, preview, cases)
    return {**saved, "preview_digest": body.preview_digest}


def _save_import(body, u, db, preview, cases):
    tenant = u["tenant"]
    if preview.get("supplement_id"):
        _store_events(db, cases, tenant, body.target)
        return result_evidence.fill(
            db, u, preview["supplement_id"], cases[0], body.preview_digest
        )
    if saved := _existing_batch(body, u, db, preview, cases):
        return saved
    bid, stamp = uid("snap_"), now()
    db.execute(
        "INSERT INTO cap_imports VALUES(?,?,?,?,?,?,?,?)",
        (
            tenant,
            bid,
            body.name,
            body.target,
            body.preview_digest,
            dump(
                {
                    "fields": preview["mapping"],
                    "states": body.status_map,
                    "ontology": "booking@1",
                    **(
                        {"io_scope": preview["io_scope"]}
                        if preview["mode"] == "io"
                        else {}
                    ),
                    **(
                        {"target_digest": _target_fingerprint(db, tenant, body.target)}
                        if preview["mode"] != "result"
                        else {}
                    ),
                }
            ),
            dump(preview["stats"]),
            stamp,
        ),
    )
    _store_events(db, cases, tenant, body.target)
    source = (
        result_access.require_source(db, u, body.target)
        if preview["mode"] == "result"
        else None
    )
    created = []
    for item in cases:
        row = _sample_data(
            dict(
                item,
                status=None,
                eligible=False,
                false_claim=None,
                quality="unknown",
                reason="",
                events=[],
                rule_id="",
            )
            if source
            else item,
            tenant,
            preview["mode"] != "full",
            bid,
            body.target,
            stamp,
        )
        db.execute("INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
        db.execute(
            "INSERT INTO cap_links VALUES(?,?,?,?)",
            (tenant, bid, row[1], item["request_id"]),
        )
        if source:
            result_evidence.store(db, tenant, row[1], bid, source, item)
        created.append(row[1])
    if preview["mode"] == "full":
        history = _receipt_history(db, tenant, bid, capture=True)
        if history:
            db.execute(
                """UPDATE cap_imports SET mapping=json_set(mapping,'$.receipt_history',json(?))
                   WHERE tenant=? AND id=?""",
                (dump(history), tenant, bid),
            )
    audit(
        db,
        u,
        "snapshot.import",
        bid,
        {"requests": len(created)} if source else preview["stats"],
    )
    return {
        "id": bid,
        "duplicate": False,
        "stats": preview["stats"],
        "first_sample": created[0],
        **({"mode": "result"} if source else {}),
    }


def _evidence(db, s, u):
    # Result grants check the original sample anchor, including its unprojected metadata.
    s = dict(s, meta=dict(s["meta"]))
    full = _project_visible_sample(db, u, s)
    m, tr = s["meta"], s["trace"]
    status = m.get("status", "UNKNOWN") if full else "UNKNOWN"
    events = tr.get("events", []) if full else []
    marks = [p for p in m.get("observations", []) if p.get("visible")]
    if full:
        marks.extend(p for p in tr.get("checkpoints", []) if not p.get("visible"))
    reply_turn = m.get("turn_id") or next(
        (
            x["turn"]
            for x in s["chat"]
            if x["role"] == "assistant" and x["text"] == m.get("response")
        ),
        m.get("cutoff"),
    )
    points = [
        {key: p.get(key) for key in ("turn", "stage", "field", "actual", "visible")}
        for p in marks
        if isinstance(p, dict)
    ]
    points.sort(key=lambda p: (p.get("turn") or 0, bool(p.get("visible"))))
    return {
        "points": points,
        "mode": "full" if full else "io",
        "sample_id": s["id"],
        "request_ref": m.get("request_id", s["id"]),
        "reply_turn_id": reply_turn,
        "status_at_reply": status,
        "reply": m.get("response", ""),
        "replied_at": m.get("replied_at"),
        "evidence_quality": m.get(
            "evidence_quality", "known" if status != "UNKNOWN" else "unknown"
        )
        if full
        else "unknown",
        "evidence_refs": [e["source_ref"] for e in events],
        "events": events,
        "snapshot": m.get("snapshot_id"),
        "rule_id": tr.get("rule_id") if full else None,
        "claim": m.get("claim"),
        "reason": m.get("reason") if full else "仅会话输入输出",
        "false_claim": m.get("false_claim") if full else None,
    }


def _receipt_history(db, tenant, batch, *, capture=False):
    """Bind a full snapshot to its installation, excluding only the source version."""
    row = db.execute(
        """SELECT b.mapping,b.target,b.fingerprint,b.created_at,b.stats,
                  t.kind,t.mode,t.created_at AS installed,t.config
             FROM cap_imports b JOIN targets t ON t.tenant=b.tenant AND t.id=b.target
             JOIN tenants a ON a.id=t.tenant AND a.mode='full'
            WHERE b.tenant=? AND b.id=? AND t.mode='full' AND t.kind='business'""",
        (tenant, batch),
    ).fetchone()
    if not row:
        return None
    try:
        mapping = decode_json(row["mapping"])
        config = decode_json(row["config"])
    except HTTPException:
        return None
    if not isinstance(config, dict) or not isinstance(mapping, dict):
        return None
    source = config.pop("source", None)
    if (
        not isinstance(source, str)
        or not source.strip()
        or not mapping.get("target_digest")
    ):
        return None
    version = digest(source)
    stored = mapping.pop("receipt_history", None)
    if not capture:
        if (
            not isinstance(stored, dict)
            or not isinstance(stored.get("source"), str)
            or stored["source"] == version
            or mapping["target_digest"]
            == _target_fingerprint(db, tenant, row["target"])
        ):
            return None
        version = stored["source"]
    # Re-read the exact request links and saved content. A changed sibling,
    # missing link or altered original binding invalidates historical reads.
    members = [
        digest(list(record))
        for record in db.execute(
            """SELECT l.request_id,s.id,s.revision,s.meta,s.chat,s.trace,s.outputs
                 FROM cap_links l JOIN samples s ON s.tenant=l.tenant AND s.id=l.sample
                WHERE l.tenant=? AND l.batch=? ORDER BY l.request_id""",
            (tenant, batch),
        )
    ]
    anchor = digest(
        [
            tenant,
            batch,
            row["target"],
            row["kind"],
            row["mode"],
            row["installed"],
            config,
            version,
            mapping,
            row["fingerprint"],
            row["created_at"],
            row["stats"],
            members,
        ]
    )
    proof = {"source": version, "anchor": anchor}
    return proof if capture or stored == proof else None


def _historical_receipts_allowed(db, u, sample):
    """An explicit local read only. Never promote historical events to current evidence."""
    meta = sample["meta"]
    if (
        u["mode"] != "full"
        or u.get("is_agent")
        or meta.get("source_mode") != "full"
        or not meta.get("snapshot_id")
        or not isinstance(sample["trace"], dict)
        or not sample["trace"].get("events")
    ):
        return False
    tenant = u["tenant"]
    try:
        tool = _entry(db, tenant, "receipts")
        if tool["origin"] != "builtin" or tool["target"] != meta.get("target_id"):
            return False
        _verify_tool(db, u, tool)
    except HTTPException as error:
        if error.status_code not in (403, 404, 409):
            raise
        return False
    if not _receipt_history(db, tenant, meta["snapshot_id"]):
        return False
    return (
        db.execute(
            f"""SELECT 1 FROM samples s JOIN cap_links l ON l.tenant=s.tenant AND l.sample=s.id
             JOIN cap_imports b ON b.tenant=l.tenant AND b.id=l.batch
             WHERE s.tenant=? AND s.id=? AND l.batch=? AND l.request_id=? AND b.target=?
               AND {snapshot_quality_sql("s")}>0""",
            (
                tenant,
                sample["id"],
                meta["snapshot_id"],
                meta.get("request_id"),
                tool["target"],
            ),
        ).fetchone()
        is not None
    )


def _can_read_trace(db, u, sample):
    return u["mode"] == "full" and _trace_allowed(db, u["tenant"], sample["id"])


class Invoke(Body):
    sample_id: str = Field(min_length=1, max_length=100)
    historical_receipts: bool = Field(default=False, strict=True)
    # Older clients can request the current binding. The graph pins the selection.
    expected_binding: str | None = Field(None, min_length=1, max_length=128)


@router.post("/tools/{ident}/invoke")
def invoke(ident: str, body: Invoke, u=U, db=DB):
    require(u, "fde")
    tool = _entry(db, u["tenant"], ident)
    _verify_tool(db, u, tool)
    source = tool["target"]
    versions = {source: _target_fingerprint(db, u["tenant"], source)} if source else {}
    binding = _selected_binding(tool, versions)
    if body.expected_binding is not None and body.expected_binding != binding:
        reject("工具或来源绑定已变化，请核对后重新选择。", 409)
    sample = visible_sample(db, u["tenant"], body.sample_id)
    target = sample["meta"].get("target_id")
    cap = tool["capability"]
    if body.historical_receipts:
        if (
            ident != "receipts"
            or body.expected_binding != binding
            or not _historical_receipts_allowed(db, u, sample)
        ):
            reject("历史回执与快照绑定未通过核对，请重新选择。", 409)
        data = {"events": sample["trace"]["events"]}
    elif cap == READ_TURNS:
        if target and target != tool["target"] and tool["target"] != "service":
            reject("工具实例与数据来源不一致。", 409)
        turns = sample["chat"]
        if not _can_read_trace(db, u, sample):
            turns = [x for x in turns if x["role"] in ("user", "assistant")]
        data = {"turns": turns}
    else:
        if not _can_read_trace(db, u, sample):
            reject("当前快照或来源授权仅允许会话输入输出。", 409)
        if cap == COMPOSITE:
            targets = [
                _entry(db, u["tenant"], dep)["target"]
                for dep in tool["manifest"]["dependencies"]
            ]
            if (target or "booking") != targets[1] or targets[0] != "service":
                reject("组合工具的来源绑定与所选样本不一致。", 409)
        if cap == READ_EVENTS and (target or "booking") != tool["target"]:
            reject("回执工具与样本来源不匹配。", 409)
        data = _evidence(db, sample, u)
        if cap == READ_EVENTS:
            data = {"events": data["events"]}
        else:
            events = data["events"]
            # Imported verdicts already include the source and reply checks.
            # Replaying only raw event times would restore a rejected verdict.
            if not data["snapshot"]:
                state, quality, reason = asof(events, data["replied_at"])
                data.update(
                    status_at_reply=state or "UNKNOWN",
                    evidence_quality=quality,
                    reason=reason,
                )
                claim = data["claim"]
                data["false_claim"] = (
                    bool(claim and state != "CONFIRMED")
                    if state
                    and claim is not None
                    and sample["meta"].get("complete", True)
                    else None
                )
            if cap == COMPOSITE:
                data["steps"] = [
                    {
                        "tool": dep,
                        "revision": tool["manifest"]["versions"][dep],
                        "result": value,
                    }
                    for dep, value in zip(
                        tool["manifest"]["dependencies"],
                        (
                            {"messages": len(sample["chat"])},
                            {"events": len(events)},
                            {"status": data["status_at_reply"]},
                        ),
                    )
                ]
    recording = "present" if data.get("events") or data.get("turns") else "missing"
    audit(
        db,
        u,
        "tool.invoke",
        ident,
        {
            "sample": sample["id"],
            "revision": tool["revision"],
            "recording": recording,
            "external_calls": 0,
            **({"historical_receipts": True} if body.historical_receipts else {}),
        },
    )
    return {
        "tool_id": ident,
        "sample_id": sample["id"],
        **({"historical_receipts": True} if body.historical_receipts else {}),
        "binding_digest": binding,
        "capability": cap,
        "revision": tool["revision"],
        "output": data,
        "mode": "snapshot_only",
        "recording": recording,
        "external_verified": False,
        "external_calls": 0,
    }


def _rule_impact(db, tenant, sample, rule_id, batch, view, offset):
    """Count one hit per authorized request before filtering or paging details.

    Search text only locates the graph node. Its rule has the same impact even
    if the user found it by typing a single exact sample ID.
    """
    meta = sample["meta"]
    target = meta.get("target_id") or "local"
    environment = meta.get("environment") or ""
    limit = 20
    restriction = {"global": "1", "domain": "in_domain", "batch": "in_batch"}[view]
    order = "target_id, environment, request_id"
    # Prefer a representative from the specified batch so every batch detail
    # can be reopened through the same filter, even after a later reimport.
    records = rows(
        db,
        f"""WITH visible_hits AS (
            SELECT s.id, coalesce(t.id, 'local') target_id,
                   coalesce(s.meta ->> '$.environment', '') environment,
                   s.meta ->> '$.request_id' request_id,
                   s.meta ->> '$.snapshot_id' batch_id
            FROM samples s
            LEFT JOIN targets t ON t.tenant=s.tenant AND t.id=s.meta ->> '$.target_id'
            WHERE s.tenant=? AND {VISIBLE}
              AND CASE WHEN json_valid(s.trace) THEN s.trace ->> '$.rule_id' END=?
              AND {trace_allowed_sql("s")}
              AND coalesce(s.meta ->> '$.request_id', '')<>''
        ), requests AS (
            SELECT target_id, environment, request_id,
                   min(CASE WHEN batch_id=? THEN id END) AS batch_sample,
                   min(id) AS any_sample,
                   (target_id=? AND environment=?) AS in_domain
            FROM visible_hits GROUP BY target_id, environment, request_id
        ), dedup AS (
            SELECT target_id, environment, request_id, in_domain,
                   batch_sample IS NOT NULL AS in_batch,
                   coalesce(batch_sample,any_sample) AS sample_id FROM requests
        ), totals AS (
            SELECT count(*) AS all_count, count(*) FILTER (WHERE in_batch) AS batch_count,
                   count(*) FILTER (WHERE in_domain) AS domain_count FROM dedup
        ), page AS (
            SELECT * FROM dedup WHERE {restriction} ORDER BY {order} LIMIT ? OFFSET ?
        ) SELECT * FROM totals LEFT JOIN page ON 1 ORDER BY {order}""",
        (tenant, tenant, rule_id, batch or None, target, environment, limit, offset),
    )
    counts = records[0]
    totals = {
        "global": counts["all_count"],
        "domain": counts["domain_count"],
        "batch": counts["batch_count"] if batch else None,
    }
    items = [
        {
            "target_id": row["target_id"],
            "environment": redact(row["environment"]),
            "request_id": redact(row["request_id"]),
            "sample_id": row["sample_id"],
            "in_batch": bool(row["in_batch"]),
            "in_domain": bool(row["in_domain"]),
        }
        for row in records
        if row["sample_id"] is not None
    ]
    return {
        **totals,
        "target_id": target,
        "environment": redact(environment),
        "batch_id": batch or None,
        "view": view,
        "offset": offset,
        "limit": limit,
        "has_more": offset + len(items) < (totals[view] or 0),
        "items": items,
    }


@router.get("/ontology")
def ontology(
    sample_id: str = "",
    batch: str = "",
    q: str = Query("", max_length=120),
    impact_view: Literal["global", "batch", "domain"] = "global",
    impact_offset: int = Query(0, ge=0, le=2_147_483_647),
    u=U,
    db=DB,
):
    require(u, "fde")
    tenant = u["tenant"]
    where = ["s.tenant=?", VISIBLE]
    args = [tenant, tenant]
    if batch:
        where.append("json_extract(s.meta,'$.snapshot_id')=?")
        args.append(batch)
    if q:
        where.append(
            "(instr(lower(s.id),lower(?))>0 OR instr(lower(s.title),lower(?))>0 OR instr(lower(s.meta ->> '$.request_id'),lower(?))>0)"
        )
        args.extend([q, q, q])
    clause = " AND ".join(where)
    items = rows(
        db,
        f"SELECT s.id,s.title FROM samples s WHERE {clause} ORDER BY rowid DESC LIMIT 100",
        args,
    )
    nodes: list[dict] = []
    edges: list[dict] = []
    result = {"items": items, "nodes": nodes, "edges": edges, "evidence": None}
    if not sample_id and not items:
        return result
    sid = sample_id or items[0]["id"]
    row = db.execute(
        f"SELECT s.* FROM samples s WHERE {clause} AND s.id=?", [*args, sid]
    ).fetchone()
    if not row:
        reject(NOT_FOUND, 404)
    if not any(rec["id"] == sid for rec in items):
        items.insert(0, {"id": sid, "title": row["title"]})
        items.pop()
    # Enrich only the final visible page, including an explicitly selected older row.
    # An IO-only sample must not gain provenance from a later target upgrade.
    if u["mode"] == "full":
        choices = {item["id"]: item for item in items}
        for ident, target, environment in db.execute(
            f"""SELECT s.id, t.id, s.meta ->> '$.environment'
               FROM samples s JOIN targets t
                 ON t.tenant=s.tenant AND t.id=s.meta ->> '$.target_id'
               WHERE s.tenant=? AND s.id IN (SELECT value FROM json_each(?))
                 AND s.meta ->> '$.source_mode'='full' AND {trace_allowed_sql("s")}""",
            (tenant, dump(list(choices))),
        ):
            choices[ident]["scope"] = {
                "target": target,
                "environment": redact(environment or ""),
            }
    s = sample_dict(row)
    e = result["evidence"] = _evidence(db, s, u)
    result_evidence.project(db, u, s, e)
    if e["mode"] == "io" and _historical_receipts_allowed(db, u, s):
        e["historical_receipts"] = True

    def node(key, label, value, source):
        nodes.append({"id": key, "label": label, "value": value, "source": source})

    def edge(a, rel, b, kind="observed"):
        edges.append({"from": a, "relation": rel, "to": b, "kind": kind})

    node("conversation", "会话", s["meta"].get("conversation_id") or sid, "会话数据")
    node("reply", "客服回复", e["reply"], "回复时点 " + (e["replied_at"] or "未提供"))
    node("request", "业务请求", e["request_ref"], e["snapshot"] or "本地示例")
    edge("conversation", "包含", "reply")
    edge("reply", "关联", "request")
    if e["claim"] is not None:
        node(
            "claim",
            "表述判断",
            "宣称成功" if e["claim"] else "未报成功",
            s["meta"]["claim_source"],
        )
        edge("reply", "表达", "claim", "extracted")
    if e["mode"] in ("full", "result"):
        node("receipt", "回复时点状态", e["status_at_reply"], e["reason"] or "样本快照")
        edge(
            "receipt",
            "对应",
            "request",
            "missing" if e["status_at_reply"] == "UNKNOWN" else "observed",
        )
        if e["rule_id"]:
            node("rule", "来源规则", e["rule_id"], "导入记录")
            edge("reply", "命中", "rule")
            scope = _rule_impact(
                db, tenant, s, e["rule_id"], batch, impact_view, impact_offset
            )
            result["impact_scope"] = scope
            result["impact"] = scope["batch" if batch else "global"]
    return result
