"""Domain events translated to scoped internal review items, within the producer transaction."""

from .core import load
from .delivery_store import change, receive, stamp, system


def retire_approval(db, item, *, current=False):
    """A withdrawn warning is a handoff, never proof that a business issue was fixed."""
    reason = (
        "审批依据已恢复，后续进度请查看原计划"
        if current
        else "原计划已结束审批，失效提醒已撤下"
    )
    note = reason
    if not isinstance(load(item["payload"]), dict):
        # The original decision must still commit if an old alert lacks
        # metadata. Never reconstruct a rebuild request from incomplete data.
        item = dict(item, payload="{}")
        note += "。原提醒的附加信息无法读取，未沿用重建申请。"
    change(
        db,
        system(item["tenant"]),
        item,
        "linked",
        "approval_return",
        note=note,
        reason=reason,
        extra={"requested": None, "adjustment": {}, "confirmation": None},
    )


def approval_alert(db, tenant, run, eligibility):
    rid = run["id"]
    reason = {"expired": "审批已过期", "stale": "审批依据变化"}.get(
        eligibility, "审批待核实"
    )
    prior = db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='optimization'
           AND origin=? AND kind='approval'""",
        (tenant, rid),
    ).fetchone()
    if prior:
        if prior["status"] in ("resolved", "dismissed") or load(prior["payload"]).get(
            "successor"
        ):
            return
        if prior["status"] != "linked":
            # Preserve the assignee, observation date and any pending request.
            if prior["reason"] != reason:
                change(
                    db,
                    system(tenant),
                    prior,
                    prior["status"],
                    "approval_update",
                    note=reason,
                    reason=reason,
                )
            return
    receive(
        db,
        tenant,
        source="optimization",
        kind="approval",
        scope=rid,
        ref=rid,
        owner=run["created_by"],
        mode=run.get("access_mode", "full"),
        reason=reason,
        payload={"version": run["version"]},
        # Each return to the approval queue permits one new warning.
        event=[rid, prior["revision"]] if prior else None,
    )


def optimization(db, tenant, r):
    config = r["config"]
    rid = r["id"]
    state = r["state"]
    issue = config.get("issue")
    full = r.get("access_mode", "full")
    if config.get("compare_only"):
        return

    def send(kind, reason, access="fde", extra=None):
        return receive(
            db,
            tenant,
            source="optimization",
            kind=kind,
            scope=rid,
            ref=rid,
            owner=r["created_by"],
            mode=full,
            reason=reason,
            access=access,
            payload={"version": r["version"], **(extra or {})},
        )

    if r.get("field") == "dialogue.date":
        checks = r.get("objective_checks", [])
        if not checks or any(c["result"] != "pass" for c in checks):
            send("date", "日期继承待复验" if checks else "请先补齐日期金标和检查点")
        return
    if state == "handoff" and not r.get("field"):
        send("scope", "请确认可执行目标及失败断言")
        return
    if r.get("evidence_requests") and state not in ("stopped", "rejected"):
        send(
            "evidence",
            f"{len(r['evidence_requests'])} 项缺证，请回到来源补齐后重新冻结",
        )
    if state == "review":
        reason = r.get("reason", "")
        if any(k in reason for k in ("额度", "轮次上限", "截止时间", "预算")):
            kind = "budget"
        elif r.get("gate") and not r["gate"].get("passed"):
            kind = "acceptance"
        else:
            kind = "review"
        send(kind, reason or "请复核原快照和依赖")
    if state in ("approved", "rejected", "stopped"):
        alert = db.execute(
            """SELECT * FROM delivery_work WHERE tenant=? AND source='optimization'
               AND origin=? AND kind='approval' AND status NOT IN ('linked','resolved','dismissed')""",
            (tenant, rid),
        ).fetchone()
        if alert:
            retire_approval(db, alert)
    if state == "reconcile" or r.get("outcome") == "interrupted":
        send("drift", "实验已中断，请核对恢复回执、来源与授权")
    if r.get("outcome") in ("inconclusive", "guardrail_breached"):
        send("observation", "样本不足或触发保护条件，请检查覆盖率及转人工比例")
    if state == "pending_promotion":
        send("promotion", "隔离实验已恢复，等待业务审批人处置提案", "shared")
    if (
        issue
        and state in ("pending_promotion", "restored")
        and r.get("outcome") != "interrupted"
    ):
        send("case", "原问题单待独立复验，实验结论不自动结单", extra={"issue": issue})


def metric_issue(row):
    right = row.get("right") or {}
    gate = right.get("gate")
    threshold = right.get("threshold") or {}
    matched, delta = row.get("matched", 0), row.get("paired_delta")
    insufficient = (
        row["status"] != "paired"
        or not matched
        or delta is None
        or gate not in {"passed", "failed", "none"}
        or right.get("partial")
        or (row.get("left") or {}).get("partial")
    )
    worse = delta is not None and (
        (threshold.get("op") == "gte" and delta < 0)
        or (threshold.get("op") == "lte" and delta > 0)
    )
    if insufficient:
        return "缺配对或指标不可判，先补齐样本"
    if gate == "failed":
        return "候选未过门槛"
    if worse:
        return "同口径配对指标退化"
    return None


def voice(db, job, status, result):
    tenant = job["tenant"]
    scope = [job["project_id"], job["contract_version"], job["workflow_id"]]
    execution = job["id"]
    key = tenant, execution, *scope
    job_key = db.execute(
        """SELECT rowid FROM voice_evaluation_executions WHERE tenant=? AND id=?
        AND project_id=? AND contract_version=? AND workflow_id=?""",
        key,
    ).fetchone()
    if not job_key:
        return
    origin = dict(
        project=scope[0], version=scope[1], workflow=scope[2], sequence=job_key[0]
    )
    related = db.execute(
        """SELECT * FROM delivery_work WHERE tenant=? AND source='voice'
        AND status='running' AND json_extract(payload,'$.next')=?
        AND json_extract(payload,'$.project')=? AND json_extract(payload,'$.version')=?
        AND json_extract(payload,'$.workflow')=?""",
        key,
    ).fetchall()
    if status in ("completed", "failed"):
        receive(
            db,
            tenant,
            source="voice",
            kind="voice_failure",
            scope=scope,
            ref=execution,
            owner=job["actor_id"],
            reason="评测执行失败，须核对授权及运行记录"
            if status == "failed"
            else "后续批次执行完成，请核对结果",
            passed=status == "completed",
            payload=origin,
        )
    if status == "failed":
        for row in related:
            if row["kind"] == "voice_failure":
                continue
            change(
                db,
                system(tenant),
                row,
                "open",
                "failed",
                note="复验执行失败，请核对运行记录。",
            )
        return
    if status not in ("waiting", "completed") or not result:
        return

    def signal(kind, key, reason, passed, **fields):
        receive(
            db,
            tenant,
            source="voice",
            kind=kind,
            scope=[scope, key],
            ref=execution,
            owner=job["actor_id"],
            reason=reason,
            passed=passed,
            payload={**origin, **fields},
        )

    # A worker can publish a legacy result without metric identities.
    # Keep it readable, but never use it to confirm individual failures.
    rows = [
        r
        for r in (result.get("comparison") or {}).get("rows", [])
        if isinstance(r, dict) and r.get("id") and r.get("label") and r.get("status")
    ]
    waiting = status == "waiting" or not rows
    signal(
        "voice_sample",
        "selection",
        "缺少配对样本，请补样后复验" if waiting else "两侧已可选数，需确认复验结果",
        not waiting,
    )
    for row in rows:
        right = row.get("right") or {}
        threshold = right.get("threshold") or {}
        gate = right.get("gate")
        delta = row.get("paired_delta")
        matched = row.get("matched", 0)
        key = [row["id"], right.get("scenario"), right.get("method"), threshold]
        issue = metric_issue(row)
        message = issue or "复验已回读，请确认"
        signal(
            "voice_metric",
            key,
            f"{row['label']} · {message}",
            not issue,
            metric=row["id"],
            matched=matched,
            left_known=(row.get("left") or {}).get("known"),
            left_total=(row.get("left") or {}).get("total"),
            right_known=right.get("known"),
            right_total=right.get("total"),
            gate=gate,
            delta=delta,
            threshold=threshold,
            left=result.get("left_run_id"),
            right=result.get("right_run_id"),
        )
    # A report missing the specific metric is never evidence of a fix.
    for previous in related:
        item = db.execute(
            "SELECT * FROM delivery_work WHERE tenant=? AND id=?",
            (tenant, previous["id"]),
        ).fetchone()
        if item["status"] == "running":
            change(
                db,
                system(tenant),
                item,
                "open",
                "incomplete",
                note="新批次未覆盖原指标，需补样或核对定义。",
            )


def debug(db, u, meta, rows):
    tenant = u["tenant"]
    parent = meta.get("parent_id")
    if not parent:
        return
    if not db.execute(
        "INSERT OR IGNORE INTO delivery_debug_reports VALUES (?,?,?)",
        (tenant, u["id"], meta["id"]),
    ).rowcount:
        return
    # Continue only the exact branch, including intervening successful rounds.
    # The last confirmed receipt stays immutable while the branch moves forward.
    existing = {
        load(r["payload"])["case"]: (load(r["payload"])["lineage"], r["id"])
        for r in db.execute(
            """SELECT w.id,w.payload FROM delivery_debug_heads h JOIN delivery_work w
               ON w.tenant=h.tenant AND w.id=h.work WHERE h.tenant=? AND h.owner=? AND h.tip=?""",
            (tenant, u["id"], parent),
        )
    }
    for row in rows:
        case = stamp(row["case_id"])
        before = existing.get(case)
        if row["change"] not in ("regressed", "lost") and before is None:
            continue
        good = row["verdict"] in ("fixed", "passed")
        lineage = before[0] if before else meta["id"]
        decision = "候选已恢复，待核实" if good else "相较上一版退化或缺失，须逐笔复验"
        reported = receive(
            db,
            tenant,
            source="debug",
            kind="debug",
            scope=[u["id"], meta["binding"], lineage, case],
            ref=meta["id"],
            owner=u["id"],
            access="private",
            mode=u["mode"],
            passed=good,
            reason=decision,
            payload=dict(
                case=case,
                lineage=lineage,
                parent=parent,
                version=meta["candidate_version"],
                change=row["change"],
                target=meta["target"],
            ),
        )
        work = reported or (before[1] if before else None)
        if work:
            db.execute(
                """INSERT INTO delivery_debug_heads VALUES (?,?,?,?)
                ON CONFLICT(tenant,work) DO UPDATE SET tip=excluded.tip""",
                (tenant, u["id"], work, meta["id"]),
            )


# Bound an upgrade to rows which existed when delivery was installed. New writes
# call the hooks in their own transaction. Each sweep continues from its last
# committed offset and a restart can replay at most one bounded batch.
_SOURCES = {"opt_runs": 100, "voice_evaluation_executions": 24, "debug_runs": 8}


def prepare_history(db):
    db.execute("""CREATE TABLE IF NOT EXISTS delivery_imports(
        origin TEXT PRIMARY KEY, through INTEGER NOT NULL, processed INTEGER NOT NULL,
        skipped INTEGER NOT NULL DEFAULT 0)""")
    for table in _SOURCES:
        if db.execute(
            "SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)
        ).fetchone():
            db.execute(
                f"""INSERT OR IGNORE INTO delivery_imports(origin,through,processed)
                SELECT ?,coalesce(max(rowid),0),0 FROM {table}""",
                (table,),
            )


def _historical(db, source, row):
    tenant = row["tenant"]
    if source == "opt_runs":
        run = load(row["data"])
        if not run or run["id"] != row["id"] or run["version"] != row["version"]:
            raise ValueError
        optimization(db, tenant, run)
    elif source == "voice_evaluation_executions":
        if row["status"] in ("waiting", "completed", "failed"):
            voice(db, row, row["status"], load(row["result"]))
    else:
        from . import debug_workspace as workspace
        from .delivery_store import person

        meta = load(row["meta"])
        if not meta.get("parent_id"):
            return
        user = person(db, tenant, row["author"], "fde")
        targets = workspace._targets(db, user)
        if not workspace._valid(row, targets):
            return
        _, cases = workspace._with_parent(db, user, targets, meta, load(row["cases"]))
        debug(db, user, meta, cases)


def import_history(db):
    """Rebuild internal alerts only. Never resubmit user work or change a legacy report."""
    import logging
    from fastapi import HTTPException

    for source, limit in _SOURCES.items():
        mark = db.execute(
            "SELECT processed,through FROM delivery_imports WHERE origin=? AND processed<through",
            (source,),
        ).fetchone()
        if not mark:
            continue
        skipped = count = 0
        offset = mark[0]
        for row in db.execute(
            f"""SELECT rowid AS position,* FROM {source}
            WHERE rowid>? AND rowid<=? ORDER BY rowid LIMIT ?""",
            (*mark, limit),
        ):
            db.execute("SAVEPOINT delivery_import")
            try:
                _historical(db, source, row)
            except (
                HTTPException,
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                IndexError,
            ):
                db.execute("ROLLBACK TO delivery_import")
                skipped += 1
            finally:
                db.execute("RELEASE delivery_import")
            offset = row["position"]
            count += 1
        if skipped:
            logging.getLogger("fdg.delivery").warning(
                "交付记录回读跳过 %d 项缺少授权或依据的历史记录（%s）", skipped, source
            )
        db.execute(
            "UPDATE delivery_imports SET processed=?,skipped=skipped+? WHERE origin=?",
            (mark[1] if count < limit else offset, skipped, source),
        )
