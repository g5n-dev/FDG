"""Project the frozen development checks without changing a run or its queue checkpoint."""

from .opt_protocol import assess_replay
from .opt_rules import decide, fingerprint


def _status(issues):
    codes = {issue["code"] for issue in issues}
    if "gate_failed" in codes:
        return "gate_failed"
    if "no_evidence" in codes:
        return "unknown"
    if codes & {"confirmation_loss", "unknown_increased", "known_changed"}:
        return "regression"
    if "no_improvement" in codes:
        return "no_gain"
    return "improving" if codes else "passed"


def check_candidate(run, candidate, *, evidence, failed_gate=False):
    # Older versions stored only the boolean and score. Reuse the frozen filters,
    # never the current sample table or the independent acceptance vectors.
    issues = candidate.get("issues")
    if issues is None:
        issues = assess_replay(run, candidate["score"])["issues"]
    if failed_gate:
        issues = [
            *issues,
            {
                "code": "gate_failed",
                "message": run["historical_check"]["reason"]
                if run.get("gate", {}).get("passed")
                and not run.get("historical_check", {}).get("passed", True)
                else "开发集达标，独立验收未通过。请复核开发集覆盖范围。",
            },
        ]
    result = {"status": _status(issues), "issues": issues}
    if evidence:
        result["evidence"] = [
            {"id": row["id"], "status": row["status"], "verdict": verdict}
            for row in run["snapshot"]
            if (verdict := decide(row["status"], candidate["allow"])["verdict"])
            in ("false_claim", "lost")
        ]
    return result


def _verified_removal(source, replacement):
    """Match the exact correction, including old runs with only a single parent."""
    before, after = source["score"], replacement["score"]
    mistakes = before["mistakes"]
    if not mistakes or before["lost_confirmations"] or after["false_claims"]:
        return []
    if "parents" in replacement and source["digest"] not in replacement["parents"]:
        return []
    if any(
        before[key] != after[key] for key in ("known", "unknown", "valid_confirmations")
    ):
        return []
    corrected = [s for s in source["allow"] if s not in mistakes]
    if (
        corrected != replacement["allow"]
        or fingerprint(corrected) != replacement["digest"]
    ):
        return []
    return [s for s in source["allow"] if s in mistakes]


def summary(rounds, failed_winner):
    """Keep historical failures separate from work still outstanding."""
    candidates = [
        (step["round"], number, candidate)
        for step in rounds
        for number, candidate in enumerate(step["candidates"], 1)
    ]
    failed = []
    repairs = []
    for step, number, source in candidates:
        if source["qualified"] and source["digest"] != failed_winner:
            continue
        failed.append(step)
        for later, index, fix in candidates:
            if later <= step or not fix["qualified"] or fix["digest"] == failed_winner:
                continue
            removed = _verified_removal(source, fix)
            if removed:
                repairs.append(
                    {
                        "round": step,
                        "candidate": number,
                        "by_round": later,
                        "by_candidate": index,
                        "removed": removed,
                        "before": source["score"]["false_claims"],
                        "after": fix["score"]["false_claims"],
                    }
                )
                break
    result = {
        "total": len(candidates),
        "flagged": len(failed),
        "flagged_rounds": sorted(set(failed)),
    }
    if candidates:
        result.update(pending=len(failed) - len(repairs), repairs=repairs)
    return result


def report(run, *, evidence):
    items = []
    failed_winner = (
        run["winner"]["digest"]
        if run.get("gate", {}).get("passed") is False
        or run.get("historical_check", {}).get("passed") is False
        else None
    )
    for step in run["rounds"]:
        for number, candidate in enumerate(step["candidates"], 1):
            check = check_candidate(
                run,
                candidate,
                evidence=evidence,
                failed_gate=candidate["digest"] == failed_winner,
            )
            items.append(dict(round=step["round"], candidate=number, **check))
    return {**summary(run["rounds"], failed_winner), "items": items}
