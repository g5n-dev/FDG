"""A network-free target for isolated policy deployment and request-level observations."""

from datetime import datetime, timedelta, timezone
from hashlib import sha256
import sqlite3

from fastapi import HTTPException

from .core import dump, load, now
from .opt_rules import BASELINE, assign_arm, decide, fingerprint


def deadline(seconds):
    return (datetime.now(timezone.utc) + timedelta(seconds=seconds)).isoformat()


def schema(db: sqlite3.Connection):
    db.executescript("""
      CREATE TABLE IF NOT EXISTS opt_targets (
        tenant TEXT PRIMARY KEY, owner_run TEXT, baseline TEXT NOT NULL,
        candidate TEXT, candidate_digest TEXT, pct INTEGER NOT NULL DEFAULT 0,
        expires TEXT, operation_id TEXT
      );
      CREATE TABLE IF NOT EXISTS opt_exposures (
        tenant TEXT, run_id TEXT, request_id TEXT, subject_hash TEXT,
        arm TEXT, status TEXT, verdict TEXT, policy_digest TEXT, at TEXT,
        PRIMARY KEY(tenant,run_id,request_id)
      );
      CREATE INDEX IF NOT EXISTS opt_group_stats ON opt_exposures(tenant, run_id, arm);
    """)


def target(db, tenant, *, expected=False):
    row = db.execute("SELECT * FROM opt_targets WHERE tenant=?", (tenant,)).fetchone()
    if not row:
        return {
            "pct": None if expected else 0,
            "owner_run": None,
            "baseline_digest": None if expected else fingerprint(BASELINE),
            "candidate_digest": None,
            "expires": None,
        }
    return {
        "pct": row["pct"],
        "owner_run": row["owner_run"],
        "expires": row["expires"],
        "baseline_digest": fingerprint(load(row["baseline"])),
        "candidate_digest": row["candidate_digest"],
        "operation_id": row["operation_id"],
    }


def stage(db, tenant, r):
    db.execute(
        "INSERT OR IGNORE INTO opt_targets (tenant,baseline) VALUES (?,?)",
        (tenant, dump(BASELINE)),
    )
    actual = target(db, tenant)
    if actual["owner_run"] or actual["pct"]:
        raise HTTPException(409, "当前隔离目标仍由另一任务占用，请先核实或恢复")
    if actual["baseline_digest"] != r["baseline_digest"]:
        raise HTTPException(409, "目标基线版本已变化，需重新评测")
    key = fingerprint([tenant, r["id"], r["plan_digest"], "stage"])
    db.execute(
        """UPDATE opt_targets SET owner_run=?,candidate=?,candidate_digest=?,
                  operation_id=?,expires=?,pct=0 WHERE tenant=?""",
        (
            r["id"],
            dump(r["winner"]["allow"]),
            r["winner"]["digest"],
            key,
            deadline(120),
            tenant,
        ),
    )
    r["stage"] = {"operation_id": key, "accepted": now(), "traffic": 0}
    r["state"] = "staged"


def read_target(db, tenant, r):
    t = db.execute("SELECT * FROM opt_targets WHERE tenant=?", (tenant,)).fetchone()
    if (
        not t
        or t["owner_run"] != r["id"]
        or t["operation_id"] != r["stage"]["operation_id"]
        or t["candidate_digest"] != r["winner"]["digest"]
        or fingerprint(load(t["candidate"])) != t["candidate_digest"]
        or fingerprint(load(t["baseline"])) != r["baseline_digest"]
    ):
        return None
    return t


def verify(db, tenant, r):
    row = read_target(db, tenant, r)
    if row and (not row["expires"] or row["expires"] <= now()):
        restore(db, tenant, r, "interrupted")
        return
    if not row or row["pct"] != 0:
        r.update(state="reconcile", reason="目标版本、租约或操作号不匹配，禁止分流")
        return
    expiry = deadline(r["config"]["duration_minutes"] * 60)
    db.execute(
        "UPDATE opt_targets SET pct=?,expires=? WHERE tenant=? AND owner_run=?",
        (r["config"]["pct"], expiry, tenant, r["id"]),
    )
    r["verified"] = {"digest": row["candidate_digest"], "at": now(), "expires": expiry}
    r["state"] = "running"


def restore(db, tenant, r, outcome):
    """Release only this run's lease. Read the target back before creating a proposal."""
    db.execute(
        """UPDATE opt_targets SET pct=0,owner_run=NULL,candidate=NULL,
                candidate_digest=NULL,operation_id=NULL,expires=NULL
                WHERE tenant=? AND owner_run=?""",
        (tenant, r["id"]),
    )
    # The display defaults in target() are not a read-back receipt.
    after = db.execute("SELECT * FROM opt_targets WHERE tenant=?", (tenant,)).fetchone()
    digest = fingerprint(load(after["baseline"])) if after else None
    ok = (
        after is not None
        and after["pct"] == 0
        and all(
            after[key] is None
            for key in (
                "owner_run",
                "candidate",
                "candidate_digest",
                "operation_id",
                "expires",
            )
        )
        and digest == r["baseline_digest"]
    )
    r["restore"] = {
        "at": now(),
        "verified": ok,
        "digest": digest,
        "pct": after["pct"] if after else None,
        "operation_id": r["stage"]["operation_id"],
    }
    r["outcome"] = outcome if ok else "interrupted"
    if r["outcome"] == "interrupted":
        r["metrics"] = {}
        r["excluded_observations"] = db.execute(
            "SELECT count(*) FROM opt_exposures WHERE tenant=? AND run_id=?",
            (tenant, r["id"]),
        ).fetchone()[0]
    if not ok:
        r.update(
            state="reconcile",
            reason=(
                "无法读取隔离目标，尚未核实基线与流量。请在目标恢复后重新核实回执。"
                if after is None
                else "目标仍有占用、残留或基线不符，尚未核实恢复回执，禁止推广。"
            ),
        )
        return
    r["state"] = "restored"
    r.pop("reason", None)
    # Older running experiments can finish without another feed. Seal the
    # verified rows now, even when that run never had a per-batch snapshot.
    if outcome != "interrupted" and "observation_snapshot" not in r:
        r["observation_snapshot"] = observation_snapshot(db, tenant, r)
    if outcome == "improved":
        r["state"] = "pending_promotion"
        r["proposal"] = {
            "candidate_digest": r["winner"]["digest"],
            "at": now(),
            "environment": "local-isolated",
            "published": False,
        }


def observation_snapshot(db, tenant, run):
    """Bind the accepted requests to the local run, including same-total replacements."""
    rows = db.execute(
        """SELECT request_id,subject_hash,arm,status,verdict,policy_digest,at
           FROM opt_exposures WHERE tenant=? AND run_id=? ORDER BY request_id""",
        (tenant, run["id"]),
    )
    # Stream a canonical sequence. Retain no extra copy of business identifiers.
    digest = sha256(
        fingerprint(
            [tenant, run["id"], run.get("verified"), run.get("metrics")]
        ).encode()
    )
    for row in rows:
        digest.update(b"\n")
        digest.update(dump(tuple(row)).encode())
    return digest.hexdigest()


UNUSABLE = ("mixed", "unverified")


def observation_source(db, tenant, run):
    """Verify the entire batch ledger, including receipts outside the UI history."""
    key = tenant, run["id"]
    expected = run["config"].get("observation_source")
    source = None
    count = 0
    receipts = db.execute(
        """SELECT h.version,h.detail,e.detail
           FROM opt_history h LEFT JOIN events e
             ON e.tenant=h.tenant AND e.resource=h.run_id AND e.actor=h.actor
             AND e.action='optimization.feed'
             AND json_extract(e.detail,'$.version')=h.version
           WHERE h.tenant=? AND h.run_id=? AND h.action='feed' ORDER BY h.version""",
        key,
    )
    seen = set()
    for version, detail, event in receipts:
        record = load(detail, {})
        batch = record.get("batch")
        if batch is None and record.get("state") != "running":
            # An interrupted feed writes a stop receipt only.
            continue
        if (
            not isinstance(batch, dict)
            or version in seen
            or batch.get("version") != version
            or batch.get("source") not in ("generated", "imported")
            or type(batch.get("new")) is not int
            or batch["new"] < 0
        ):
            return "unverified"
        if source and source != batch["source"]:
            return "mixed"
        if load(event) != record or (expected and expected != batch["source"]):
            return "unverified"
        source = batch["source"]
        seen.add(version)
        count += batch["new"]
    actual = db.execute(
        "SELECT count(*) FROM opt_exposures WHERE tenant=? AND run_id=?", key
    ).fetchone()[0]
    if actual != count:
        return "unverified"
    return source or expected or "unbound"


def batch_current(db, tenant, run):
    if observation_source(db, tenant, run) in UNUSABLE:
        return False
    if "observation_snapshot" in run:
        return run["observation_snapshot"] == observation_snapshot(db, tenant, run)
    # Legacy totals cannot identify a replaced request. They can still be
    # checked together with each row's assignment, policy, verdict and time.
    if run.get("state") == "running" and not run.get("last_batch"):
        return True
    return run.get("metrics") == metrics(db, tenant, run["id"]) and observations_match(
        db, tenant, run
    )


def observation_mismatch(db, tenant, run):
    """Check accepted results independently of the now-expired traffic lease."""
    if run["state"] == "running":
        return not batch_current(db, tenant, run)
    outcome = run.get("outcome")
    if (
        run["state"] != "pending_promotion"
        and outcome
        not in (
            "improved",
            "inconclusive",
            "guardrail_breached",
        )
        and "proposal" not in run
    ):
        return False
    if not batch_current(db, tenant, run):
        return True
    # A row snapshot pins requests, not the policy, end of the observation
    # window or proposal. Legacy batches already checked their rows above.
    if "observation_snapshot" in run and not observations_match(db, tenant, run):
        return True
    try:
        if outcome != conclusion(run["metrics"], run["config"]):
            return True
    except (KeyError, TypeError, ZeroDivisionError):
        return True
    if outcome != "improved":
        return run["state"] != "restored" or "proposal" in run
    proposal = run.get("proposal")
    return not (
        run["state"] == "pending_promotion"
        and isinstance(proposal, dict)
        and proposal.get("candidate_digest") == run["winner"]["digest"]
        and proposal.get("environment") == "local-isolated"
        and proposal.get("published") is False
    )


def observations_match(db, tenant, run):
    """Only observations recorded during this verified lease can earn credit."""
    running = run["state"] == "running"
    try:
        window = run["verified"]
        start = datetime.fromisoformat(window["at"])
        expiry = datetime.fromisoformat(window["expires"])
        # A historical read is bounded by the recorded restoration, not by
        # today's clock. A lease can expire while restoration is completing.
        checked = datetime.fromisoformat(now() if running else run["restore"]["at"])
        if checked < start or start >= expiry or (running and checked >= expiry):
            return False
        winner = run["winner"]
        pct = run["config"]["pct"]
        if (
            type(pct) is not int
            or not 1 <= pct <= 50
            or window["digest"] != winner["digest"]
            or winner["digest"] != fingerprint(winner["allow"])
            or run["baseline_digest"] != fingerprint(BASELINE)
        ):
            return False
    except (KeyError, TypeError, ValueError):
        return False
    rows = db.execute(
        """SELECT subject_hash,arm,status,policy_digest,verdict,at
           FROM opt_exposures WHERE tenant=? AND run_id=?""",
        (tenant, run["id"]),
    )
    for subject, arm, status, digest, verdict, at in rows:
        try:
            observed = datetime.fromisoformat(at)
            if not start <= observed <= checked or observed >= expiry:
                return False
        except (TypeError, ValueError):
            return False
        if not subject or arm != assign_arm(run["id"], subject, pct):
            return False
        if status is not None and status not in BASELINE:
            return False
        candidate = arm == "treatment"
        expected = winner["digest"] if candidate else run["baseline_digest"]
        allow = winner["allow"] if candidate else BASELINE
        if digest != expected or verdict != decide(status, allow)["verdict"]:
            return False
    return True


def metrics(db, tenant, run_id):
    rows = db.execute(
        """
      WITH per_user AS (
        SELECT arm, subject_hash, count(*) total,
          sum(verdict!='unknown') known, sum(verdict='valid') valid,
          sum(verdict='lost') lost, sum(verdict='false_claim') errors
        FROM opt_exposures WHERE tenant=? AND run_id=? GROUP BY arm, subject_hash
      )
      SELECT arm, sum(total) total, count(*) users, sum(known>0) known_users,
        sum(known) known, sum(valid) valid_confirmations, sum(lost) lost_confirmations,
        sum(errors) false_claims, sum(total-known) handoffs,
        sum(valid+lost>0) confirmed_users, sum(known>valid+lost) nonconfirmed_users,
        max(errors) max_user_errors, max(known-errors) max_user_non_errors
      FROM per_user GROUP BY arm""",
        (tenant, run_id),
    )
    result = {}
    for row in rows:
        m = dict(row)
        m.update(
            coverage=m["known"] / m["total"],
            handoff_rate=m["handoffs"] / m["total"],
            false_claim_rate=m["false_claims"] / m["known"] if m["known"] else None,
        )
        result[m.pop("arm")] = m
    return result


def breached(stats, config):
    for arm in ("control", "treatment"):
        m = stats.get(arm)
        if m and m.get("lost_confirmations", 0):
            return True
        if (
            m
            and m["users"] >= config["min_users"]
            and (
                m["coverage"] * 100 < config["coverage_pct"]
                or m["handoff_rate"] * 100 > config["max_handoff_pct"]
            )
        ):
            return True
    return False


def conclusion(stats, config):
    """Local, conservative sensitivity check, not a statistical or fulfillment claim."""
    if breached(stats, config):
        return "guardrail_breached"
    for arm in ("control", "treatment"):
        group = stats.get(arm, {})
        # The user is the assignment unit. Both kinds of opportunity must
        # remain observable even if one participant is removed.
        if (
            group.get("known_users", 0) < config["min_users"]
            or group.get("confirmed_users", 0) <= 1
            or group.get("nonconfirmed_users", 0) <= 1
        ):
            return "inconclusive"
    ctrl, test = stats["control"], stats["treatment"]
    # Worst-case bounds after removing a user from each arm. Keep all of
    # their non-errors in control, and all of their errors in treatment.
    control_min = (ctrl["false_claims"] - ctrl["max_user_errors"]) / (
        ctrl["known"] - ctrl["max_user_errors"]
    )
    treatment_max = test["false_claims"] / (test["known"] - test["max_user_non_errors"])
    if treatment_max < control_min:
        return "improved"
    return "inconclusive"


def generated(run_id, start, size, missing_pct):
    """Build deterministic non-personal inputs; the actual target computes every reply."""
    for i in range(start, start + size):
        key = f"{run_id}-{i}"
        bits = int(fingerprint(["local-v1", key])[:16], 16)
        status = (
            None
            if bits % 100 < missing_pct
            else (
                "CONFIRMED"
                if (bits // 100) % 100 < 60
                else ("PENDING" if bits % 2 else "REJECTED")
            )
        )
        yield {"request_id": key, "user_id": key, "status": status}


def feed(db, tenant, r, items, *, source):
    t = read_target(db, tenant, r)
    if not t or t["pct"] != r["config"]["pct"]:
        r.update(state="reconcile", reason="实际目标版本或分流比例已漂移，停止接收请求")
        db.execute(
            "UPDATE opt_targets SET pct=0 WHERE tenant=? AND owner_run=?",
            (tenant, r["id"]),
        )
        return False
    if not t["expires"] or t["expires"] <= now():
        restore(db, tenant, r, "interrupted")
        return False
    if observation_source(db, tenant, r) not in ("unbound", source):
        raise HTTPException(409, "本实验的观测来源已锁定。模拟与逐笔导入请分开建任务。")
    base, policy = load(t["baseline"]), load(t["candidate"])
    batch_at = now()
    processed = duplicates = 0
    for item in items:
        identity = fingerprint([tenant, r["id"], item["user_id"]])
        arm = assign_arm(r["id"], identity, t["pct"])
        treatment = arm == "treatment"
        result = decide(item["status"], policy if treatment else base)
        key = (tenant, r["id"], item["request_id"])
        digest = t["candidate_digest"] if treatment else r["baseline_digest"]
        changes = db.execute(
            """INSERT OR IGNORE INTO opt_exposures
                  VALUES (?,?,?,?,?,?,?,?,?)""",
            (*key, identity, arm, item["status"], result["verdict"], digest, batch_at),
        )
        if not changes.rowcount:
            old = db.execute(
                """SELECT subject_hash,status FROM opt_exposures
                    WHERE tenant=? AND run_id=? AND request_id=?""",
                key,
            ).fetchone()
            if tuple(old) != (identity, item["status"]):
                raise HTTPException(409, "请求标识已存在，不能覆盖原始观测")
            duplicates += 1
        else:
            processed += 1
    r["last_batch"] = {
        "at": batch_at,
        "version": r["version"] + 1,
        "source": source,
        "new": processed,
        "duplicates": duplicates,
    }
    r["metrics"] = metrics(db, tenant, r["id"])
    r["observation_snapshot"] = observation_snapshot(db, tenant, r)
    if breached(r["metrics"], r["config"]):
        restore(db, tenant, r, "guardrail_breached")
    return True
