"""Separate historical assertions, simulated policy results and unsupported objectives."""

import re
from collections import Counter
from unicodedata import normalize

from fastapi import HTTPException

from .cap_alignment import infer_claim
from .core import load
from .opt_rules import BASELINE, FIELD, decide, fingerprint

DEFAULT_NAME = "预约回复 · 减少未确认误报"
DATE = "dialogue.date"


def resolve(plan):
    # Titles are not execution instructions. Legacy requests may use the
    # original default, but a custom title alone cannot authorize a policy run.
    title = re.sub(r"\s+", "", normalize("NFKC", plan.name)).casefold()
    if plan.objective == DATE or re.search(
        r"相对日期|日期|时刻继承|时间继承|日期保留|顺延一天|跨轮改期|改期规则|relative.date|date.inherit",
        title,
    ):
        return DATE
    if plan.objective == FIELD or plan.name == DEFAULT_NAME:
        return FIELD
    return None


def historical_verdict(meta, anchored, usable):
    if not usable or not anchored:
        return "unknown"
    claim = meta["claim"] if "claim" in meta else infer_claim(meta["response"], "")
    if not isinstance(claim, bool):
        return "unknown"
    if claim:
        return "valid" if meta["status"] == "CONFIRMED" else "false_claim"
    return "lost" if meta["status"] == "CONFIRMED" else "withheld"


def observed(rows):
    counts = Counter(row["observed_verdict"] for row in rows)
    return {
        "known": len(rows) - counts["unknown"],
        "unknown": counts["unknown"],
        "false_claims": counts["false_claim"],
        "valid_confirmations": counts["valid"],
        "lost_confirmations": counts["lost"],
    }


def compare_history(rows, policy):
    """Only a matched, observed error reproduced by the baseline can be fixed."""
    fixed = introduced = lost = 0
    for row in rows:
        original = row.get("observed_verdict", "unknown")
        if original == "unknown":
            continue
        before = decide(row["status"], BASELINE)["verdict"]
        after = decide(row["status"], policy)["verdict"]
        fixed += int(original == before == "false_claim" and after == "withheld")
        introduced += int(original != "false_claim" and after == "false_claim")
        lost += int(original == "valid" and after != "valid")
    if introduced or lost:
        reason = "候选对照历史新增误报或丢失正确确认，转人工复核。"
    elif not fixed:
        reason = "未复现并修复可判的历史误报。模拟基线改善仅供研究，不能进入审批。"
    else:
        reason = f"候选在回放中纠正 {fixed} 笔可定位的历史误报。"
    return {
        "passed": bool(fixed and not introduced and not lost),
        "fixed": fixed,
        "introduced": introduced,
        "lost_confirmations": lost,
        "reason": reason,
    }


def handoff(db, u, run):
    """Read the original comparator at each relevant checkpoint, without saving a new evaluation."""
    from .workbench import Judge, evaluate

    checks, requests = [], []
    date = run["field"] == DATE
    for row in run["snapshot"]:
        sid = row["id"]
        matches = []
        if date and row["gold_version"]:
            g = db.execute(
                "SELECT expectation FROM gold WHERE tenant=? AND sample_id=? AND revision=?",
                (u["tenant"], sid, row["gold_version"]),
            ).fetchone()
            expected = load(g[0], {})
            for key in ("日期", "时刻", "时间", "预约日期", "预约时间"):
                if key not in expected:
                    continue
                try:
                    report, _ = evaluate(
                        db,
                        u,
                        sid,
                        Judge(
                            gold_version=row["gold_version"],
                            sample_revision=row["revision"],
                            fields=[key],
                            mode=u["mode"],
                        ),
                    )
                except HTTPException as exc:
                    if exc.status_code != 409:
                        raise
                    continue
                for point in report["checks"]:
                    matches.append(
                        {
                            "sample_id": sid,
                            "gold_version": report["gold"],
                            "turn": point["turn"],
                            "stage": point["stage"],
                            "field": key,
                            "result": point["result"],
                            "rule_revision": report["rules"][key]["revision"],
                        }
                    )
        checks.extend(matches)
        if not date:
            need = "请明确选择可执行目标，并绑定对应的失败断言。"
        elif not matches:
            need = "缺少有效日期或时刻金标，请核对原始输入与适用字段。"
        else:
            failed = [
                f"第{x['turn']}轮{x['stage']}·{x['field']}"
                for x in matches
                if x["result"] == "fail"
            ]
            need = (
                "待修复 " + "、".join(failed[:8])
                if failed
                else "请核对日期证据及跨轮继承规则。"
            )
        requests.append(
            {"sample_id": sid, "request_id": row["request_id"], "need": need}
        )
    count = sum(x["result"] == "fail" for x in checks)
    reason = (
        f"日期与时刻共核对 {len(checks)} 个检查点，{count} 个失败。已交接，请在交付待办中配置日期专用复验。预约成功话术验收不能证明日期已修复。"
        if date
        else "自定义任务尚未指定可执行目标，请核对原始问题并选择相应目标。"
    )
    run.update(
        state="handoff",
        reason=reason,
        objective_checks=checks,
        evidence_requests=requests,
        target_id=None,
        rule=None,
        judge="field-rules@1" if date else None,
        objective_digest=fingerprint([run["field"], run["snapshot_digest"], checks]),
    )
