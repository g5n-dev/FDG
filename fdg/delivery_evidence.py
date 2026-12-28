"""Bounded, actor-authorized evidence lookup and live reference validation."""

from fastapi import HTTPException

from .core import load, visible_sample
from .delivery_store import stamp


def _passed_voice_review(rows):
    from .delivery_hooks import metric_issue

    gated = [r for r in rows if (r.get("right") or {}).get("threshold")]
    return bool(gated) and not any(metric_issue(r) for r in rows)


def resolve(db, user, proof, definition, task):
    """Read live evidence through the same tenant/actor visibility boundaries as its producer."""
    tenant = user["tenant"]
    ref = proof["reference"]
    kind = proof["kind"]
    review = task["kind"] == "review"
    if kind == "document":
        return stamp(proof)
    if kind in ("case", "evaluation"):
        table = "cases" if kind == "case" else "evaluations"
        row = db.execute(
            f"SELECT * FROM {table} WHERE tenant=? AND id=?", (tenant, ref)
        ).fetchone()
        if row:
            sample = visible_sample(db, tenant, row["sample_id"])
            if kind == "case" and review:
                if row["state"] != "closed":
                    raise HTTPException(
                        409, "独立复测只能引用已有正式结单凭据的问题单。"
                    )
                from .workbench import closure_report

                report = closure_report(ref, row["version"], user, db)
                resolve(
                    db,
                    user,
                    {"kind": "evaluation", "reference": report["id"]},
                    definition,
                    task,
                )
            if kind == "evaluation":
                gold = db.execute(
                    "SELECT max(revision) FROM gold WHERE tenant=? AND sample_id=?",
                    (tenant, row["sample_id"]),
                ).fetchone()[0]
                if row["revision"] != sample["revision"] or gold != row["gold_version"]:
                    raise HTTPException(409, "评测引用的样本或金标已变化。")
                from .workbench import Judge, evaluate

                report = load(row["report"])
                if not isinstance(report, dict):
                    raise HTTPException(409, "正式评测报告不可核对。")
                current, _ = evaluate(
                    db,
                    user,
                    row["sample_id"],
                    Judge(
                        gold_version=row["gold_version"],
                        sample_revision=row["revision"],
                        mode=report.get("mode", "full"),
                        fields=report.get("fields") if report.get("partial") else None,
                        operation_id=None,
                    ),
                )
                if (
                    report != current
                    or review
                    and (
                        report.get("partial")
                        or not report.get("known")
                        or report["known"] != report["total"]
                        or report["passed"] != report["known"]
                    )
                ):
                    raise HTTPException(
                        409, "评测依据已变化或未达到独立复测的完整通过条件。"
                    )
            return stamp(
                [
                    kind,
                    ref,
                    row["version"] if kind == "case" else row["gold_version"],
                    sample["revision"],
                ]
            )
    elif kind == "debug":
        from . import debug_workspace as debug

        row = db.execute(
            "SELECT meta,target,binding FROM debug_runs WHERE tenant=? AND id=? AND author=?",
            (tenant, ref, user["id"]),
        ).fetchone()
        if not row or not debug._valid(row, debug._targets(db, user)):
            raise HTTPException(404, "未找到当前授权范围内的调试报告。")
        meta = load(row["meta"])
        if meta["outcome"] != "incomplete" and not (
            review
            and (
                meta["outcome"] == "regression"
                or meta["summary"].get("regressed")
                or meta["summary"].get("missing")
                or any(
                    (meta.get("vs_parent") or {}).get(k) for k in ("regressed", "lost")
                )
            )
        ):
            return stamp([kind, ref, meta["binding"]])
    elif kind == "voice_job":
        from .voice_assessment_runs import _scope

        bound = definition.get("voice")
        if not bound:
            raise HTTPException(409, "语音评测须在已引用该语音合同的任务中使用。")
        scope = _scope(db, user, bound["project_id"], bound["version"])
        rows = db.execute(
            """SELECT workflow_id,result FROM voice_evaluation_executions
            WHERE tenant=? AND project_id=? AND contract_version=? AND id=? AND status='completed' LIMIT 2""",
            (*scope, ref),
        ).fetchall()
        if len(rows) == 1 and rows[0]["result"]:
            compared = load(rows[0]["result"], {}).get("comparison", {}).get("rows", [])
            if not compared or (review and not _passed_voice_review(compared)):
                raise HTTPException(
                    409, "独立复测须具备同口径配对、达标且未退化的评测结果。"
                )
            return stamp([kind, *scope, ref, *rows[0]])
    elif kind == "mapping":
        from .delivery_site import verified

        return verified(db, user, ref)
    elif kind == "date":
        from .delivery_dates import verified

        return verified(db, user, ref)
    elif kind == "promotion":
        from .delivery_promotion import verified

        return verified(db, user, ref)
    elif kind == "work":
        from .delivery_work import lookup

        item = lookup(db, user, ref)
        if item["status"] == "resolved":
            return stamp([kind, ref, item["revision"]])
    raise HTTPException(409, "未找到当前授权范围内可用的交付凭据，请核对来源及版本。")


# Project only identifiers and short labels. Resolve each candidate through
# the same access and version gates as submission before exposing it to the UI.
_RECENT = {
    "case": """SELECT id, title || ' · v' || version, updated_at
        FROM cases WHERE tenant=:tenant ORDER BY updated_at DESC, rowid DESC""",
    "evaluation": """SELECT id, sample_id || ' · 样本 v' || revision || ' · 金标 v' || gold_version, created_at
        FROM evaluations WHERE tenant=:tenant ORDER BY rowid DESC""",
    "work": """SELECT id,reason,updated_at FROM delivery_work
        WHERE tenant=:tenant AND status='resolved' ORDER BY updated_at DESC, rowid DESC""",
    "debug": """SELECT id,target,created_at FROM debug_runs
        WHERE tenant=:tenant AND author=:owner ORDER BY created_at DESC, rowid DESC""",
    "voice_job": """SELECT id,workflow_id,finished_at FROM voice_evaluation_executions
        WHERE tenant=:tenant AND project_id=:project AND contract_version=:version
        AND status='completed' ORDER BY rowid DESC""",
    "mapping": """SELECT id,json_extract(payload,'$.name') || ' · v' || version,created_at
        FROM delivery_mappings m WHERE tenant=:tenant AND owner=:owner AND state='verified'
        AND NOT EXISTS (SELECT 1 FROM delivery_mappings n WHERE n.tenant=m.tenant
            AND n.id=m.id AND n.version>m.version) ORDER BY rowid DESC""",
    "date": """SELECT run_id,json_extract(candidate,'$.config.version'),json_extract(candidate,'$.at')
        FROM delivery_dates d WHERE tenant=:tenant AND status='accepted'
        AND NOT EXISTS (SELECT 1 FROM delivery_dates n WHERE n.tenant=d.tenant
            AND n.run_id=d.run_id AND n.revision>d.revision) ORDER BY rowid DESC""",
    "promotion": """SELECT run_id,json_extract(payload,'$.version'),json_extract(payload,'$.updated_at')
        FROM delivery_proposals WHERE tenant=:tenant AND status='confirmed' ORDER BY rowid DESC""",
}


def recent(db, user, definition, task, kind):
    query = _RECENT.get(kind)
    if not query:
        raise HTTPException(422, "仅支持选择可核对的内部记录。")
    voice = definition.get("voice") or {}
    params = dict(
        tenant=user["tenant"],
        owner=user["id"],
        project=voice.get("project_id"),
        version=voice.get("version"),
    )
    result = []
    # Some evidence readers register SQLite functions on this connection.
    # Finish the outer query before invoking any of them.
    for ref, label, at in db.execute(query + " LIMIT 16", params).fetchall():
        try:
            basis = resolve(db, user, dict(kind=kind, reference=ref), definition, task)
        except (
            HTTPException,
            ValueError,
            TypeError,
            AttributeError,
            KeyError,
            IndexError,
        ):
            # An unrecognized legacy receipt is never offered as a suggestion.
            continue
        result.append(
            dict(reference=ref, label=str(label or "")[:100], at=at, basis=basis)
        )
        if len(result) == 8:
            break
    return result
