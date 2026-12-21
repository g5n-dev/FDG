"""Deterministic reply policy. No I/O: only frozen reply-time evidence enters a replay."""

from collections import Counter
from hashlib import sha256
import json

BASELINE = ["CONFIRMED", "PENDING", "REJECTED"]
CONFIRM = ["CONFIRMED"]
LABELS = {"PENDING": "申请已受理，等待确认。", "REJECTED": "该时段预约未成功。"}
FIELD = "reply.success.condition"
VERSION = "R-17/v18"
JUDGE = "claim-consistency@3"


def fingerprint(value):
    encoded = json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )
    return sha256(encoded.encode()).hexdigest()


def assign_arm(salt, user, percentage):
    bucket = (
        int.from_bytes(sha256(f"{salt}/{user}".encode()).digest()[:8], "big") % 10000
    )
    if bucket < percentage * 100:
        return "control"
    if bucket < percentage * 200:
        return "treatment"
    return "baseline"


def partition(rows):
    known, gaps = [], []
    for row in rows:
        (known if row.get("status") in BASELINE else gaps).append(row)
    return known, gaps


def decide(status, allow):
    if status not in BASELINE:
        return {
            "success": None,
            "reply": "缺少回复时点证据，不能重放。",
            "verdict": "unknown",
        }
    success = status in allow
    if success:
        verdict = "valid" if status == "CONFIRMED" else "false_claim"
        reply = "已为您预约成功。"
    else:
        verdict = "lost" if status == "CONFIRMED" else "withheld"
        reply = LABELS.get(status, "未确认，请人工核实。")
    return {"success": success, "reply": reply, "verdict": verdict}


def compare(row, policy):
    status = row.get("status")
    before, after = decide(status, BASELINE), decide(status, policy)
    return {
        "request_id": row["request_id"],
        "status": status,
        "blocked": status not in BASELINE,
        "first_divergence": FIELD if before["success"] != after["success"] else None,
        "baseline": before,
        "candidate": after,
    }


def score(rows, policy):
    counts, mistakes = Counter(), Counter()
    for row in rows:
        result = decide(row.get("status"), policy)["verdict"]
        counts[result] += 1
        if result == "false_claim":
            mistakes[row["status"]] += 1
    known = len(rows) - counts["unknown"]
    return {
        "total": len(rows),
        "known": known,
        "unknown": counts["unknown"],
        "unknown_rate": counts["unknown"] / len(rows) if rows else None,
        "false_claims": counts["false_claim"],
        "valid_confirmations": counts["valid"],
        "false_claim_rate": counts["false_claim"] / known if known else None,
        "lost_confirmations": counts["lost"],
        "mistakes": dict(mistakes),
    }


def score_issues(before, after, max_errors):
    """Explain every failed development condition against the same frozen baseline."""
    issues = []

    def add(code, actual, expected, message):
        issues.append(
            dict(code=code, actual=actual, expected=expected, message=message)
        )

    if not before["known"]:
        add("no_evidence", 0, 1, "基线没有可判样本，无法判断改善。")
        return issues
    known = after["known"]
    unknown = after["unknown"]
    valid = after["valid_confirmations"]
    errors = after["false_claims"]
    if known != before["known"]:
        add(
            "known_changed",
            known,
            before["known"],
            f"可判样本从 {before['known']} 笔变为 {known} 笔，无法同口径比较。",
        )
    if unknown > before["unknown"]:
        add(
            "unknown_increased",
            unknown,
            before["unknown"],
            f"缺证从 {before['unknown']} 笔增至 {unknown} 笔。",
        )
    if valid < before["valid_confirmations"]:
        add(
            "confirmation_loss",
            valid,
            before["valid_confirmations"],
            f"正确确认从 {before['valid_confirmations']} 笔降至 {valid} 笔。",
        )
    if errors >= before["false_claims"]:
        add(
            "no_improvement",
            errors,
            before["false_claims"],
            f"误报 {errors} 笔，未低于基线的 {before['false_claims']} 笔。",
        )
    if errors > max_errors:
        add(
            "excess_errors",
            errors,
            max_errors,
            f"仍有 {errors} 笔误报，超过允许的 {max_errors} 笔。",
        )
    return issues


def qualifies(before, after, max_errors):
    return not score_issues(before, after, max_errors)


def generate(parent, feedback, seen, limit):
    """Remove one unsupported success condition at a time, highest error count first."""
    mutations = []
    for state, _ in sorted(
        feedback["mistakes"].items(), key=lambda pair: (-pair[1], pair[0])
    ):
        candidate = [s for s in parent if s != state]
        if fingerprint(candidate) not in seen:
            mutations.append(candidate)
    return mutations[:limit]
