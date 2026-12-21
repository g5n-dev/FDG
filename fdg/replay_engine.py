"""Durable replay scheduler. Only the parent process owns the database and outbox."""

import asyncio
import logging

from fastapi import HTTPException

from . import replay_notify, replay_sandbox
from . import replay_store as st
from .core import audit, dump, load, membership, now, uid

log = logging.getLogger("fdg.replay")
READY = """SELECT * FROM replay_jobs WHERE status IN ('queued','running')
 AND (lease IS NULL OR until_time<=?) ORDER BY updated,id LIMIT 1"""
DUE = "SELECT * FROM replay_schedules WHERE enabled=1 AND next_at<=? ORDER BY next_at LIMIT 1"
OUTGOING = """SELECT * FROM replay_outbox WHERE status='queued'
 OR (status='sending' AND updated<?) ORDER BY created,id LIMIT 1"""


def _check(db, row, doc):
    user = st.owner(db, row)
    st.get_job(db, row["tenant"], row["project"], row["ver"], row["id"])
    if (
        doc.get("delegate_id")
        and not db.execute(
            """SELECT 1 FROM delegates d JOIN replay_grants g ON g.id=d.id
        WHERE d.tenant=? AND d.user_id=? AND d.id=? AND d.revoked=0 AND d.expires>?
          AND g.project=? AND g.ver=? AND g.template=?""",
            (
                row["tenant"],
                row["actor"],
                doc["delegate_id"],
                now(),
                row["project"],
                row["ver"],
                doc["parent_id"],
            ),
        ).fetchone()
    ):
        raise HTTPException(403, "委托已过期或被撤销。")
    return user


def _claim(connect):
    with connect() as db:
        if db.execute(READY, (now(),)).fetchone() is None:
            return None
    with connect(write=True) as db:
        row = db.execute(READY, (now(),)).fetchone()
        if not row:
            return None
        d = load(row["doc"])
        token = uid("lease_")
        d.update(status="running", started_at=d["started_at"] or now())
        step = next(s for s in d["steps"] if s["key"] == d["stage"])
        if step["status"] == "pending":
            step.update(status="running", at=now())
        db.execute(
            "UPDATE replay_jobs SET lease=?,until_time=?,status='running',doc=? WHERE id=?",
            (token, st.future(60), dump(d), row["id"]),
        )
        return row, token, d


def _read_batch(db, row, d, data):
    optimize = d["stage"] == "optimize"
    limit = 25 if optimize else d["plan"]["batch_size"]
    members = db.execute(
        """SELECT m.pos,m.call_id,m.output,c.duration_ms,
      CASE WHEN m.revision=0 THEN c.segments ELSE l.segments END AS segments
      FROM replay_members m JOIN voice_calls c ON c.sequence=m.pos AND c.tenant=?
      LEFT JOIN voice_labels l ON l.tenant=c.tenant AND l.call_id=c.id AND l.revision=m.revision
      WHERE m.job=? AND m.selected=1 AND m.pos>? AND (?=0 OR
        (m.revision>0 AND EXISTS (SELECT 1 FROM json_each(l.segments) j WHERE
          json_extract(j.value,'$.speaker')='customer' AND json_extract(j.value,'$.intent')<>'')))
      ORDER BY m.pos LIMIT ?""",
        (row["tenant"], row["id"], d.get("cursor", 0), int(optimize), limit),
    ).fetchall()
    payload = dict(
        contract=data["limits"],
        rules=data["rules"],
        candidate=data["candidate"],
        checks=["intent" if optimize else d["stage"]],
        calls=[
            dict(
                id=m["call_id"],
                duration_ms=m["duration_ms"],
                segments=load(m["segments"]),
            )
            for m in members
        ],
    )
    return members, payload


def _combine(result, prior, stage):
    if not prior:
        return result
    timing, intent = (result, prior) if stage == "timing" else (prior, result)
    for left, right in zip(timing["turns"], intent["turns"], strict=True):
        if left["turn"] != right["turn"]:
            raise ValueError
        for key in ("intent", "candidate", "expected", "followups"):
            left[key] = right.get(key)
    return timing


def _collect(data, d, row):
    plan = d["plan"]
    total = data.setdefault(
        "counts",
        dict(
            calls=0,
            turns=0,
            known=0,
            correct=0,
            candidate_correct=0,
            fixed=0,
            regressed=0,
            risk_calls=0,
            issues=dict(late=0, silence=0, overlap=0, unanswered=0),
        ),
    )
    total["calls"] += 1
    total["turns"] += len(row["turns"])
    total["risk_calls"] += int(row["risks"] > 0)
    for issue in row["issues"]:
        total["issues"][issue] += 1
    wrong = unknown = False
    for part in row["turns"]:
        if "intent" not in plan["checks"]:
            continue
        gold = part["expected"]
        if not gold:
            unknown = True
            continue
        total["known"] += 1
        good = part["intent"] == gold
        total["correct"] += good
        wrong |= not good
        if part["candidate"] is not None:
            better = part["candidate"] == gold
            total["candidate_correct"] += better
            total["fixed"] += int(better and not good)
            total["regressed"] += int(good and not better)
    return int(wrong), int(unknown)


def _results(members, output, d, data):
    complete = d["stage"] == d["plan"]["checks"][-1]
    records = []
    for m, result in zip(members, output, strict=True):
        if result["id"] != m["call_id"]:
            raise ValueError
        row = _combine(result, load(m["output"]), d["stage"])
        wrong, unknown = _collect(data, d, row) if complete else (None, None)
        # Text remains in the pinned source revision, never in the task ledger.
        for part in row["turns"]:
            part.pop("text", None)
        records.append(
            (dump(row), int(row["risks"] > 0), wrong, unknown, d["id"], m["pos"])
        )
    d["cursor"] = members[-1]["pos"]
    d["step_count"] = d.get("step_count", 0) + len(records)
    if complete:
        d["processed"] = d["step_count"]
    return records


def _score(d, data):
    plan = d["plan"]
    c = data["counts"].copy()
    if c["calls"] != d["total"] or d["processed"] != d["total"]:
        raise ValueError
    alt = c.pop("candidate_correct")

    def pct(n, k):
        return 100 * n / k if k else None

    c.update(
        accuracy=pct(c["correct"], c["known"]),
        candidate_accuracy=pct(alt, c["known"]) if data["candidate"] else None,
        risk_rate=pct(c["risk_calls"], c["calls"])
        if "timing" in plan["checks"]
        else None,
        north_star=data["north_star"],
        contract_verdict=data["contract_verdict"],
    )
    bad = bool(c["regressed"])
    if "timing" in plan["checks"]:
        bad |= c["risk_rate"] > plan["max_risk_rate"]
    missing = "intent" in plan["checks"] and c["known"] < plan["min_labeled"]
    if "intent" in plan["checks"] and not missing:
        bad |= (c["candidate_accuracy"] if data["candidate"] else c["accuracy"]) < plan[
            "min_accuracy"
        ]
    d.update(summary=c, verdict="fail" if bad else "unknown" if missing else "pass")
    if d["plan"]["auto_optimize"] and data["candidate"]:
        # Counterexamples outside the bounded search must be surfaced, not silently ignored.
        d["optimization"] = d["optimization"].removesuffix("，仍需全量回放。") + (
            f"。全量对照修复 {c['fixed']} 轮，退化 {c['regressed']} 轮。"
        )
        if c["regressed"]:
            d["optimization"] += " 候选出现退化，禁止自动应用。"


def report(d):
    # A scheduled report may arrive after a new contract is already active.
    # Use the frozen version without exposing project names or business IDs.
    scope = f"合同 V{d['contract_version']} · "
    if d["status"] == "failed":
        return scope + "评测执行失败，请在授权工作台核对失败步骤。"
    c = d["summary"]
    verdict = {"pass": "通过", "fail": "未通过", "unknown": "证据不足"}[d["verdict"]]
    lines = [f"{scope}沙盒评测{verdict}。共 {c['calls']} 通，{c['turns']} 个客户轮次。"]
    if c["risk_rate"] is not None:
        lines.append(
            f"时间异常 {c['risk_calls']} 通，占 {c['risk_rate']:.2f}%，上限 {d['plan']['max_risk_rate']:g}%。"
        )
    if "intent" in d["plan"]["checks"]:
        baseline = (
            "父任务候选"
            if d.get("baseline_source") == "parent_candidate"
            else "基线规则"
        )
        lines.append(f"已标注 {c['known']} 轮，{baseline}正确识别 {c['correct']} 轮。")
        if c["known"] < d["plan"]["min_labeled"]:
            lines.append(
                f"标注量不足，至少需要 {d['plan']['min_labeled']} 轮，请补充独立复核。"
            )
        if c["candidate_accuracy"] is not None:
            lines.append(
                f"候选准确率 {c['candidate_accuracy']:.2f}%，修复 {c['fixed']} 轮，退化 {c['regressed']} 轮，未发布。"
            )
    m = c["north_star"]
    value = "缺证" if m["value"] is None else f"{m['value']:.2f}{m['unit']}"
    lines.append(f"冻结时全合同{m['label']}为 {value}。回放未改变业务记录。")
    return "\n".join(lines)


def delivery_doc(raw):
    obj = load(raw)
    # Recover the three ambiguous outcomes persisted before the explicit flag.
    if obj["status"] == "failed" and obj.get("detail") in {
        "通知请求超时，尚未确认是否送达。",
        "通知请求失败，尚未确认是否送达。",
        "上次发送结果未知，请先核实收件方再决定是否重发。",
    }:
        obj["uncertain"] = True
    return obj


def _reviewed_chain(db, job, who, channel, reviewed):
    """Traverse only explicit references scoped to this sender and report."""
    seen = set()
    while reviewed and reviewed not in seen:
        seen.add(reviewed)
        prior = db.execute(
            """SELECT id,status,doc FROM replay_outbox
               WHERE id=? AND job=? AND actor=? AND channel_id=?""",
            (reviewed, job, who, channel),
        ).fetchone()
        if not prior:
            break
        yield prior
        reviewed = load(prior["doc"]).get("reviewed_delivery")


def delivery_checks(db, job, who):
    # The 100 most recent notifications can omit a channel. Check each channel's
    # last attempt independently and never hide an older in-flight delivery.
    rows = db.execute(
        """SELECT doc FROM replay_outbox WHERE rowid IN (
          SELECT coalesce(max(CASE WHEN status IN ('queued','sending') THEN rowid END),max(rowid))
          FROM replay_outbox WHERE job=? AND actor=? GROUP BY channel_id
        ) AND status IN ('queued','sending','failed')""",
        (job, who),
    )
    checks = {}
    for row in rows:
        obj = delivery_doc(row["doc"])
        pending = obj["status"] in ("queued", "sending")
        if obj["mode"] != "live":
            continue
        channel = obj["channel_id"]
        if pending or obj.get("uncertain"):
            checks[channel] = {"id": obj["id"], "pending": pending}
            continue
        # Rejection proves only that this attempt failed. Keep the latest ID
        # as the review fence so a tab opened before the rejection cannot send.
        for prior in _reviewed_chain(
            db, job, who, channel, obj.get("reviewed_delivery")
        ):
            if prior["status"] != "failed":
                break
            if delivery_doc(prior["doc"]).get("uncertain"):
                checks[channel] = {
                    "id": obj["id"],
                    "pending": False,
                    "uncertain_delivery": prior["id"],
                }
                break
    return checks


def enqueue(
    db,
    row,
    d,
    who,
    ident,
    operation,
    sub_id=None,
    *,
    confirm_live=False,
    confirmation_id=None,
    reviewed_delivery=None,
):
    previous = db.execute(
        "SELECT channel_id FROM replay_outbox WHERE job=? AND actor=? AND operation=?",
        (row["id"], who, operation),
    ).fetchall()
    if any(r[0] == ident for r in previous):
        return False
    if previous and operation != "automatic":
        raise HTTPException(409, "该次通知已经绑定其他渠道。")
    channel = next(
        (c for c in replay_notify.channels(row["tenant"]) if c["id"] == ident), None
    )
    if operation == "automatic":
        version = st.recipient(db, row["tenant"], sub_id or row["id"], ident)
    else:
        version = st.reviewed_version(
            db,
            {"tenant": row["tenant"], "id": who},
            row["project"],
            row["ver"],
            ident,
            confirm_live,
            confirmation_id,
        )
        check = delivery_checks(db, row["id"], who).get(ident)
        if check and check["pending"]:
            raise HTTPException(409, "该渠道已有通知排队或发送中，请等待投递结果。")
        if reviewed_delivery != (check["id"] if check else None):
            raise HTTPException(
                409, "上次投递结果未知或已变化，请刷新并核对接收端，再决定是否重发。"
            )
    did = uid("delivery_")
    stamp = now()
    obj = dict(
        id=did,
        channel_id=ident,
        name=channel["name"] if channel else "渠道已停用",
        kind=channel["kind"] if channel else "",
        mode=channel["mode"] if channel else "preview",
        status="queued" if channel else "failed",
        detail="" if channel else "渠道不可用，未发送。",
        created_at=stamp,
        title="FDG · 语音沙盒评测结果",
        text=report(d),
    )
    if reviewed_delivery:
        obj["reviewed_delivery"] = reviewed_delivery
    db.execute(
        "INSERT INTO replay_outbox VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            did,
            d["id"],
            ident,
            who,
            operation,
            sub_id,
            stamp,
            stamp,
            obj["status"],
            dump(obj),
        ),
    )
    st.bind_recipient(db, row["tenant"], did, ident, version)
    return True


def _subscribed(event, doc):
    # A successful score can be followed by a report-generation failure.
    return event == "all" or (
        event == "attention" and (doc["status"] == "failed" or doc["verdict"] != "pass")
    )


def _automatic(db, row, d):
    # Agent invocations never grant a path to recipients, even via a subscription.
    if not d["plan"]["auto_report"] or d["source"] in ("agent", "assistant"):
        return
    channels = {key: None for key in d["plan"]["channels"]}
    for sub in st.subscriptions(
        db, row["tenant"], row["project"], row["ver"], row["actor"]
    ):
        if _subscribed(sub["event"], d):
            channels.setdefault(sub["channel_id"], sub["id"])
    for key, sub_id in channels.items():
        enqueue(db, row, d, row["actor"], key, "automatic", sub_id)


def _step(d):
    i = next(i for i, s in enumerate(d["steps"]) if s["key"] == d["stage"])
    d["steps"][i].update(status="completed", at=now())
    d.update(cursor=0, step_count=0)
    if i + 1 == len(d["steps"]):
        d.update(stage="done", finished_at=now(), status="completed")
    else:
        d["stage"] = d["steps"][i + 1]["key"]


def _failed(db, row, error):
    d = load(row["doc"])
    d.update(error=error, status="failed", finished_at=now())
    for step in d["steps"]:
        if step["status"] == "running":
            step.update(status="failed", at=now())
        elif step["status"] == "pending":
            step.update(status="cancelled", at=now())
    st.persist(db, d)
    try:
        u = _check(db, row, d)
    except HTTPException:
        return
    audit(db, u, "voice.replay.failed", row["id"], {"stage": d["stage"]})
    _automatic(db, row, d)


def run_once(connect):
    claim = _claim(connect)
    if not claim:
        return False
    row, token, d = claim
    data = load(row["inputs"])
    stage = d["stage"]
    records = []
    try:
        with connect() as db:
            _check(db, row, d)
            if stage in ("intent", "timing", "optimize"):
                members, payload = _read_batch(db, row, d, data)
        if stage == "optimize":
            result = (
                replay_sandbox.optimize(payload)
                if members
                else dict(candidate=None, reason="没有人工确认的意图，已跳过候选搜索。")
            )
            data["candidate"] = result["candidate"]
            d["optimization"] = result["reason"]
            if result["candidate"]:
                d["suggested_rules"] = result["candidate"]
        elif stage in ("intent", "timing"):
            records = _results(members, replay_sandbox.run_batch(payload), d, data)
        elif stage == "score":
            _score(d, data)
        elif stage == "report":
            d["report"] = report(d)
        else:
            raise ValueError
        if not records or d["step_count"] == d["total"]:
            _step(d)
        with connect(write=True) as db:
            current = db.execute(
                "SELECT * FROM replay_jobs WHERE id=? AND lease=? AND status='running'",
                (row["id"], token),
            ).fetchone()
            if not current:
                return True
            user = _check(db, row, d)
            if records:
                db.executemany(
                    """UPDATE replay_members SET output=?,risk=?,wrong=?,unknown_label=?
                    WHERE job=? AND pos=?""",
                    records,
                )
            st.persist(db, d, data)
            if d["status"] == "completed":
                audit(
                    db,
                    user,
                    "voice.replay.completed",
                    d["id"],
                    {"total": d["total"], "verdict": d["verdict"]},
                )
                _automatic(db, row, d)
    except Exception as exc:
        if isinstance(exc, replay_sandbox.SandboxError):
            error = str(exc)
        elif isinstance(exc, HTTPException):
            error = "任务权限或样本可见范围已变化，已停止执行。"
        else:
            log.warning("Replay stage failed: %s (%s)", stage, type(exc).__name__)
            error = "评测步骤执行失败，请检查冻结数据后重试。"
        with connect(write=True) as db:
            current = db.execute(
                "SELECT * FROM replay_jobs WHERE id=? AND lease=?", (row["id"], token)
            ).fetchone()
            if current:
                _failed(db, current, error)
    return True


def schedule_once(connect):
    with connect() as db:
        if not db.execute(DUE, (now(),)).fetchone():
            return False
    with connect(write=True) as db:
        s = db.execute(DUE, (now(),)).fetchone()
        if not s:
            return False
        next_at = st.future(s["minutes"] * 60)
        if (
            s["last_job"]
            and db.execute(
                "SELECT 1 FROM replay_jobs WHERE id=? AND status IN ('queued','running')",
                (s["last_job"],),
            ).fetchone()
        ):
            db.execute(
                "UPDATE replay_schedules SET next_at=?,error=? WHERE id=?",
                (next_at, "上次仍在运行，已跳过重复触发。", s["id"]),
            )
            return True
        db.execute("SAVEPOINT schedule_create")
        try:
            u = st.owner(db, s)
            template = st.get_job(
                db, s["tenant"], s["project"], s["ver"], s["template"]
            )
            created = st.restart(
                db,
                u,
                template,
                st.Action(operation=uid("schedule_"), confirm_live=True),
                source="schedule",
                schedule_id=s["id"],
            )
            db.execute(
                "UPDATE replay_schedules SET next_at=?,last_job=?,error='' WHERE id=?",
                (next_at, created["id"], s["id"]),
            )
        except (HTTPException, ValueError):
            db.execute("ROLLBACK TO schedule_create")
            db.execute(
                "UPDATE replay_schedules SET enabled=0,error=? WHERE id=?",
                ("模板、证据、权限或渠道不可用，计划已暂停。", s["id"]),
            )
        db.execute("RELEASE schedule_create")
        return True


def _accepted_attempt(db, job, delivery, reviewed, version):
    """Only a linked retry to the same confirmed recipient can be superseded."""
    if not version:
        return None
    channel = delivery["channel_id"]
    for prior in _reviewed_chain(db, job["id"], delivery["actor"], channel, reviewed):
        if prior["status"] == "sent" and version == st.recipient(
            db, job["tenant"], prior["id"], channel
        ):
            return prior["id"]
    return None


def delivery_history(db, job, who, *, before=None, after=None, delivery_id=None):
    """Page the sender's attempts independently of transcript pagination.

    Resolve the cursor inside the authorized job. Row IDs break ties locally,
    but only stable delivery IDs cross requests (including after a restart).
    """
    if sum(key is not None for key in (before, after, delivery_id)) > 1:
        raise HTTPException(422, "查找投递和翻页不能同时使用。")
    scope = (job["id"], who)
    total, failed = db.execute(
        """SELECT count(*),count(*) FILTER (WHERE status='failed')
           FROM replay_outbox WHERE job=? AND actor=?""",
        scope,
    ).fetchone()
    sql = "SELECT rowid,created,id,actor,channel_id,doc FROM replay_outbox WHERE job=? AND actor=?"
    params = scope
    if delivery_id is not None:
        sql += " AND id=?"
        params = (*scope, delivery_id)
    elif before is not None or after is not None:
        anchor = db.execute(
            "SELECT created,rowid FROM replay_outbox WHERE job=? AND actor=? AND id=?",
            (*scope, before if before is not None else after),
        ).fetchone()
        if anchor is None:
            raise HTTPException(409, "投递记录已变化，请返回最新投递重新核对。")
        sql += (
            " AND (created,rowid) < (?,?)"
            if before is not None
            else " AND (created,rowid) > (?,?)"
        )
        params = (*scope, *anchor)
    sql += (
        " ORDER BY created,rowid LIMIT 100"
        if after is not None
        else " ORDER BY created DESC,rowid DESC LIMIT 100"
    )
    rows = db.execute(sql, params).fetchall()
    if after is not None:
        rows.reverse()
    preceding = 0
    if rows and (before is not None or after is not None or delivery_id is not None):
        preceding = db.execute(
            "SELECT count(*) FROM replay_outbox WHERE job=? AND actor=? AND (created,rowid) > (?,?)",
            (*scope, rows[0]["created"], rows[0]["rowid"]),
        ).fetchone()[0]
    end = preceding + len(rows)
    page = dict(
        total=total,
        failed=failed,
        start=preceding + 1 if rows else 0,
        end=end,
        newer=rows[0]["id"] if preceding else None,
        older=rows[-1]["id"] if rows and end < total else None,
    )
    history = []
    for row in rows:
        item = delivery_doc(row["doc"])
        history.append(item)
        if (
            item["mode"] == "live"
            and item.get("reviewed_delivery")
            and (item["status"] in ("sent", "sending") or item.get("uncertain"))
        ):
            # A prior acceptance can fall outside this page. Match its persisted
            # recipient, never the current channel with a possibly reused name.
            version = st.recipient(db, job["tenant"], item["id"], row["channel_id"])
            accepted = _accepted_attempt(
                db, job, row, item["reviewed_delivery"], version
            )
            if accepted:
                item["accepted_prior"] = accepted
    return history, page


def deliver_once(connect):
    expired = st.future(-120)
    with connect() as db:
        if not db.execute(OUTGOING, (expired,)).fetchone():
            return False
    with connect(write=True) as db:
        delivery = db.execute(OUTGOING, (expired,)).fetchone()
        if not delivery:
            return False
        obj = load(delivery["doc"])
        if delivery["status"] == "sending":
            # A crash can occur after the service accepted the request. Later
            # unsubscription or loss of access cannot establish non-delivery.
            obj.update(
                status="failed",
                uncertain=True,
                detail="上次发送结果未知，请先核实收件方再决定是否重发。",
            )
            db.execute(
                "UPDATE replay_outbox SET status='failed',updated=?,doc=? WHERE id=?",
                (now(), dump(obj), delivery["id"]),
            )
            return True
        job = db.execute(
            "SELECT * FROM replay_jobs WHERE id=?", (delivery["job"],)
        ).fetchone()
        try:
            doc = load(job["doc"])
            _check(db, job, doc)
            version = st.recipient(
                db, job["tenant"], delivery["id"], delivery["channel_id"]
            )
            user = membership(db, delivery["actor"], job["tenant"])
            if not user or user["role"] != "fde":
                raise ValueError
            if delivery["sub_id"]:
                sub = db.execute(
                    """SELECT event FROM replay_subs WHERE id=? AND actor=? AND channel_id=?
                    AND tenant=? AND project=? AND ver=?""",
                    (
                        delivery["sub_id"],
                        delivery["actor"],
                        obj["channel_id"],
                        job["tenant"],
                        job["project"],
                        job["ver"],
                    ),
                ).fetchone()
                if not sub or not _subscribed(sub["event"], doc):
                    raise ValueError
                if version != st.recipient(
                    db, job["tenant"], delivery["sub_id"], obj["channel_id"]
                ):
                    raise ValueError
            # Recovery may have expired the original sender before its late
            # success was recorded. Recheck under the queue claim transaction.
            accepted = _accepted_attempt(
                db, job, delivery, obj.get("reviewed_delivery"), version
            )
            if accepted:
                obj.update(
                    status="superseded",
                    accepted_delivery=accepted,
                    detail="接收服务已受理同一目标的原通知，本次未重发。",
                )
            else:
                obj.update(status="sending")
        except (HTTPException, ValueError):
            obj.update(status="failed", detail="发送权限或订阅已失效。")

        def save():
            db.execute(
                "UPDATE replay_outbox SET status=?,updated=?,doc=? WHERE id=?",
                (obj["status"], now(), dump(obj), obj["id"]),
            )

        save()
    if obj["status"] == "sending":
        outcome = replay_notify.deliver(
            job["tenant"],
            obj["channel_id"],
            {"title": obj["title"], "text": obj["text"]},
            obj["id"],
            expected_version=version,
        )
        obj.update(outcome)
        with connect(write=True) as db:
            save()
    return True


async def worker(connect, step):
    while True:
        try:
            active = await asyncio.to_thread(step, connect)
        except Exception as exc:
            log.warning("Replay queue unavailable (%s)", type(exc).__name__)
            active = False
        await asyncio.sleep(0.02 if active else (2 if step == schedule_once else 0.7))
