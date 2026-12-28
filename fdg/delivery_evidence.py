"""Bounded, actor-authorized evidence lookup and live reference validation."""

from fastapi import HTTPException

from . import delivery_dsl as dsl
from .core import load, visible_sample
from .delivery_store import stamp


def _passed_voice_review(rows):
    from .delivery_hooks import metric_issue

    gated = [r for r in rows if (r.get("right") or {}).get("threshold")]
    return bool(gated) and not any(metric_issue(r) for r in rows)


def resolve(db, user, proof, definition, task, *, assessment=None):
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
                plan = dsl.find(task, "evaluation")
                if plan and (
                    row["sample_id"] != plan["sample"]
                    or row["revision"] != plan["sample_revision"]
                    or row["gold_version"] != plan["gold_version"]
                    or report.get("mode") != plan["mode"]
                    or report.get("partial")
                ):
                    raise HTTPException(
                        409, "请按任务指定的样本、金标版本和证据范围完成全字段评测。"
                    )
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
                if plan and assessment is not None:
                    assessment.update(
                        kind=kind,
                        **{
                            k: report[k]
                            for k in (
                                "passed",
                                "known",
                                "total",
                                "failed",
                                "unknown",
                                "errors",
                            )
                        },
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

        targets = debug._targets(db, user)
        meta, cases = debug._read_run(db, user, targets, ref)
        plan = dsl.find(task, "comparison")
        if plan:
            if meta["target"] != plan["target"] or meta["source"] != plan["source"]:
                raise HTTPException(409, "对照报告的目标或样本来源与任务不符。")
            if plan["source"] == "example" and (
                meta["baseline_version"] != "v1"
                or debug._basis(cases) != debug._basis(dsl.EXAMPLE_CASES)
            ):
                raise HTTPException(409, "请使用本次演练约定的原版、业务编号与预期。")
            if baseline := plan.get("baseline_run"):
                parent, original = debug._read_run(db, user, targets, baseline)
                if (
                    parent["source"] != "local"
                    or parent["target"] != plan["target"]
                    or parent["baseline_version"] != meta["baseline_version"]
                    or debug._basis(original) != debug._basis(cases)
                ):
                    raise HTTPException(409, "对照报告变更了任务约定的基线或样本。")
            meta, _ = debug._with_parent(db, user, targets, meta, cases)
        if meta["outcome"] != "incomplete" and not (
            (review or (plan and plan["require_no_regression"]))
            and (
                meta["outcome"] == "regression"
                or meta["summary"].get("regressed")
                or meta["summary"].get("missing")
                or any(
                    (meta.get("vs_parent") or {}).get(k) for k in ("regressed", "lost")
                )
            )
        ):
            if plan and assessment is not None:
                assessment.update(
                    kind=kind,
                    **{
                        k: meta["summary"][k]
                        for k in (
                            "paired",
                            "total",
                            "baseline_correct",
                            "candidate_correct",
                            "fixed",
                            "regressed",
                            "missing",
                        )
                    },
                )
                if previous := meta.get("vs_parent"):
                    assessment["previous"] = {
                        key: previous[key]
                        for key in (
                            "paired",
                            "previous_correct",
                            "candidate_correct",
                            "fixed",
                            "regressed",
                            "gained",
                            "lost",
                        )
                    }
            return stamp([kind, ref, meta["binding"]])
        if plan:
            raise HTTPException(409, "本次对照存在缺证或未消除的退化，请核对后复跑。")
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
        FROM evaluations WHERE tenant=:tenant ORDER BY created_at DESC,rowid DESC""",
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
    if kind == "evaluation" and (plan := dsl.find(task, "evaluation")):
        # Use eval_history(tenant, sample_id, created_at) before applying the
        # candidate limit. Busy unrelated samples must not hide this report.
        query = """SELECT id, sample_id || ' · 样本 v' || revision || ' · 金标 v' || gold_version, created_at
            FROM evaluations WHERE tenant=:tenant AND sample_id=:sample
              AND revision=:sample_revision AND gold_version=:gold_version
              AND CASE WHEN json_valid(report) THEN
                    json_extract(report,'$.mode')=:mode
                    AND NOT coalesce(json_extract(report,'$.partial'),0) END
            ORDER BY created_at DESC,rowid DESC"""
        params.update(
            {k: plan[k] for k in ("sample", "sample_revision", "gold_version", "mode")}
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
