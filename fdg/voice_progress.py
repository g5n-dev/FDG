"""Read-only intent coverage, current-rule fixes and independently admitted retests."""

from collections import defaultdict
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends

from .core import VISIBLE_RESOURCE, actor, get_db, load
from .voice_evidence import independent
from .voice_alternatives import competing_calls
from .voice_quality import PATH, _scope

router = APIRouter(prefix="/api/voice", tags=["意图识别与复测"])
U, DB = Depends(actor), Depends(get_db)
EVIDENCE_LIMIT = 12
EVIDENCE_ORDER = (
    "error",
    "false_positive",
    "unlabeled",
    "fixed",
    "retest",
    "risk",
    "adverse",
    "missing",
    "correct",
)


def _fixes(db, params, revision):
    """Only an unchanged, still-visible labelled turn fixed by this exact release can qualify."""
    if not revision:
        return {}, {}
    turns: dict[tuple[str, int], str] = {}
    cutoffs: dict[str, int] = {}
    for row in db.execute(
        f"""SELECT f.call_id,f.turn,f.intent,f.cutoff FROM voice_intent_fixes f
            JOIN voice_calls c ON c.tenant=f.tenant AND c.id=f.call_id
             AND c.project_id=f.project_id AND c.contract_version=f.contract_version
            JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
             AND i.rule_version=f.rule_version AND i.revision=f.label_revision
            WHERE f.tenant=:tenant AND f.project_id=:project AND f.contract_version=:version
              AND f.rule_version=:revision AND f.label_revision>0 AND c.sequence<=f.cutoff
              AND {VISIBLE_RESOURCE}""",
        params,
    ):
        turns[row["call_id"], row["turn"]] = row["intent"]
        cutoffs[row["intent"]] = max(row["cutoff"], cutoffs.get(row["intent"], 0))
    return turns, cutoffs


def carry_retests(db, u, project, version, revision, fixed_now):
    """Move an open requirement to the new release, never the previous verdict."""
    previous = progress(project, version, u=u, db=db)
    obligations = [
        (item["intent"], item["carried_retest"] or revision)
        for item in previous["items"]
        if item["status"] != "passed"
        and (item["fixed"] or item["carried_retest"])
        and item["intent"] not in fixed_now
    ]
    if not obligations:
        return
    args = (u["tenant"], project, version)
    cutoff = db.execute(
        """SELECT max(sequence) FROM voice_calls
            WHERE tenant=? AND project_id=? AND contract_version=?""",
        args,
    ).fetchone()[0]
    db.executemany(
        """INSERT INTO voice_pending_retests
        (tenant,project_id,contract_version,rule_version,intent,origin,cutoff)
        VALUES(?,?,?,?,?,?,?)""",
        ((*args, revision + 1, name, origin, cutoff) for name, origin in obligations),
    )


def _pending(db, params):
    # The original repair must still be in scope with an unchanged human label.
    # Only the obligation survives. No older test call or score is imported.
    return db.execute(
        f"""SELECT DISTINCT p.intent,p.origin,p.cutoff FROM voice_pending_retests p
            JOIN voice_intent_fixes f ON f.tenant=p.tenant AND f.project_id=p.project_id
             AND f.contract_version=p.contract_version AND f.rule_version=p.origin AND f.intent=p.intent
            JOIN voice_calls c ON c.tenant=f.tenant AND c.id=f.call_id
             AND c.project_id=f.project_id AND c.contract_version=f.contract_version
            JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
             AND i.rule_version=p.rule_version AND i.revision=f.label_revision
            WHERE p.tenant=:tenant AND p.project_id=:project AND p.contract_version=:version
             AND p.rule_version=:revision AND f.label_revision>0 AND c.sequence<=f.cutoff
             AND {VISIBLE_RESOURCE}""",
        params,
    )


def _report(contract, samples):
    """Apply the shared contract metrics to distinct new calls with human-confirmed turns."""
    from .voice import METRICS, _metric

    if not samples:
        return None
    metrics = []
    for index, goal in enumerate([contract["north_star"], *contract["guards"]]):
        known = [row[index] for row in samples if row[index] is not None]
        p95 = None
        if known and METRICS[goal["key"]][1] == "ms":
            p95 = sorted(known)[(95 * len(known) - 1) // 100]
        metrics.append(
            _metric(goal, contract, len(samples), len(known), sum(known), p95)
        )
    states = {m["status"] for m in metrics}
    verdict = (
        "fail" if "fail" in states else "unknown" if "unknown" in states else "pass"
    )
    return {
        "total": len(samples),
        "north_star": metrics[0],
        "guards": metrics[1:],
        "verdict": verdict,
    }


def _status(item, retest):
    if not item.calls:
        if item.alternatives:
            return "sample", "有其他意图优先命中的候选通话，请核对客户原话和实际意图。"
        return "sample", "补充包含此意图的独立通话。"
    if not item.intent:
        if item.unlabeled:
            return "label", "逐轮确认未识别的用户诉求，再检查能否归入现有意图。"
        return "tune", "按人工已确认的意图检查漏识别原因，补充规则后回放。"
    if not item.configured:
        return "missing_rule", "核对意图名称，补充识别规则并回放历史标注。"
    needs_retest = item.fixed or item.carried_retest
    if needs_retest and (retest["errors"] or retest["false_positives"]):
        return "failed", "新增通话仍有漏识别或误报，请核对错判轮次并重新调优。"
    if item.errors or item.false_positives:
        return "tune", "检查错判轮次、关键词和规则优先级，回放后再决定是否启用。"
    if not needs_retest:
        if item.unlabeled:
            return "label", "补齐关联轮次的人工意图，再判断是否需要修改规则。"
        return "clean", "已核对轮次没有错判，当前无需变更规则。"
    if retest["unlabeled"]:
        return "label", "请先确认新增通话中的意图，未标注的机器预测不能证明修复有效。"
    if not retest["calls"]:
        if item.carried_retest:
            return (
                "retest",
                f"规则 v{item.carried_retest} 的复测仍未完成。请用当前版本启用后新增的独立通话重新复测。",
            )
        return "retest", "当前规则已修复历史错判，请导入新增通话并独立标注意图。"
    if retest["report"]["verdict"] == "fail":
        return "failed", "新增通话未通过合同目标或护栏，请核对未达标指标。"
    if retest["report"]["verdict"] != "pass":
        return "insufficient", "新增通话的可判样本量或证据覆盖率不足，请补充独立证据。"
    return "passed", "当前规则在已核对的新增通话中通过识别与合同复测。"


@dataclass
class _Intent:
    intent: str
    configured: bool = False
    alternatives: int = 0
    calls: int = 0
    turns: int = 0
    predicted: int = 0
    confirmed: int = 0
    correct: int = 0
    errors: int = 0
    false_positives: int = 0
    unlabeled: int = 0
    adverse: int = 0
    missing: int = 0
    risks: int = 0
    fixed: int = 0
    carried_retest: int | None = None
    new_correct: int = 0
    new_errors: int = 0
    new_unlabeled: int = 0
    new_false_positives: int = 0
    samples: list[tuple] = field(default_factory=list)
    examples: dict[str, list] = field(default_factory=lambda: defaultdict(list))

    def count_turn(self, row, turn, predicted, expected, *, cutoff, fix, risk):
        self.turns += 1
        self.predicted += int(self.intent == predicted)
        self.confirmed += int(bool(expected) and self.intent == expected)
        fresh = cutoff is not None and row["sequence"] > cutoff
        if not expected:
            self.unlabeled += 1
            self.new_unlabeled += int(fresh)
            kind = "unlabeled"
        elif predicted != expected:
            if self.intent == expected:
                self.errors += 1
                self.new_errors += int(fresh)
                kind = "error"
            elif self.intent:
                self.false_positives += 1
                self.new_false_positives += int(fresh)
                kind = "false_positive"
            else:
                kind = "error"
        else:
            self.correct += 1
            self.new_correct += int(fresh)
            if fix == self.intent:
                self.fixed += 1
                kind = "fixed"
            elif fresh:
                kind = "retest"
            elif risk:
                kind = "risk"
            elif row["adverse"]:
                kind = "adverse"
            elif row["m0"] is None:
                kind = "missing"
            else:
                kind = "correct"
        if len(self.examples[kind]) < EVIDENCE_LIMIT:
            self.examples[kind].append(
                {
                    "id": row["id"],
                    "title": row["title"],
                    "turn": turn,
                    "predicted": predicted,
                    "expected": expected,
                    "kind": kind,
                    "revision": row["revision"],
                }
            )

    def result(self, contract, competing):
        self.alternatives = competing.get("alternatives", 0)
        evidence = [self.examples[k][0] for k in EVIDENCE_ORDER if self.examples.get(k)]
        for kind in EVIDENCE_ORDER:
            evidence.extend(
                self.examples.get(kind, [])[1 : EVIDENCE_LIMIT - len(evidence) + 1]
            )
        retest = {
            "calls": len(self.samples),
            "turns": self.new_correct + self.new_errors,
            "correct": self.new_correct,
            "errors": self.new_errors,
            "false_positives": self.new_false_positives,
            "unlabeled": self.new_unlabeled,
            "report": _report(contract, self.samples),
        }
        status, action = _status(self, retest)
        return {
            "intent": self.intent,
            "configured": self.configured,
            "calls": self.calls,
            "turns": self.turns,
            "predicted": self.predicted,
            "confirmed": self.confirmed,
            "correct": self.correct,
            "errors": self.errors,
            "false_positives": self.false_positives,
            "unlabeled": self.unlabeled,
            "adverse": self.adverse,
            "missing": self.missing,
            "risks": self.risks,
            "fixed": self.fixed,
            "carried_retest": self.carried_retest,
            "status": status,
            "action": action,
            "alternatives": self.alternatives,
            "alternative_evidence": competing.get("alternative_evidence", [])[:3],
            "evidence": evidence,
            "retest": retest,
        }


def _turn_numbers(row, count):
    if not row["revision"]:
        first = 2 if row["first_speaker"] == "agent" else 1
        return range(first, first + count)
    # Edited turns may include an agent-only greeting or multiple customer segments.
    parts = load(row["edited"], [])
    return list(dict.fromkeys(p["turn"] for p in parts if p["speaker"] == "customer"))


@router.get(PATH + "/progress")
def progress(project_id: str, version: int, u=U, db=DB):
    from .voice import EXPRESSIONS, _metric_allowed, _signal

    contract, revision, rules = _scope(db, u, project_id, version)
    params = {
        "tenant": u["tenant"],
        "project": project_id,
        "version": version,
        "revision": revision,
    }
    fixes, cutoffs = _fixes(db, params, revision)
    competing = competing_calls(db, u, project_id, version, revision, rules)
    items = {rule["intent"]: _Intent(rule["intent"], configured=True) for rule in rules}
    if revision > 1:
        for row in _pending(db, params):
            name = row["intent"]
            items.setdefault(name, _Intent(name)).carried_retest = row["origin"]
            cutoffs[name] = row["cutoff"]
    goals = [contract["north_star"], *contract["guards"]]
    fields = []
    for i, goal in enumerate(goals):
        key = goal["key"]
        expression = EXPRESSIONS[key] if _metric_allowed(u, key) else "NULL"
        fields.append(f"({expression}) AS m{i}")
    key, _, adverse, params["threshold"] = _signal(contract, "")
    if not _metric_allowed(u, key):
        adverse = "NULL"
    query = f"""SELECT c.sequence,c.id,c.title,i.revision,i.machine,i.labels,i.followups,i.risks,
        {independent("c")} AS original,
        CASE WHEN i.revision=0 THEN json_extract(c.segments,'$[0].speaker') END AS first_speaker,
        l.segments AS edited,({adverse}) AS adverse,{",".join(fields)}
        FROM voice_calls c JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
        LEFT JOIN voice_labels l ON l.tenant=c.tenant AND l.call_id=c.id AND l.revision=i.revision
        WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version
          AND {VISIBLE_RESOURCE} ORDER BY c.sequence DESC"""
    calls = turns = 0
    for row in db.execute(query, params):
        calls += 1
        machine, labels = load(row["machine"], []), load(row["labels"], [])
        turns += len(machine)
        numbers = _turn_numbers(row, len(machine))
        risk = bool(row["risks"])
        associated = set()
        admitted = set()
        for number, predicted, expected in zip(numbers, machine, labels, strict=True):
            names = (
                (predicted, expected)
                if expected and expected != predicted
                else (predicted,)
            )
            for name in names:
                if name not in items:
                    items[name] = _Intent(name)
                cutoff = cutoffs.get(name) if row["original"] else None
                items[name].count_turn(
                    row,
                    number,
                    predicted,
                    expected,
                    cutoff=cutoff,
                    fix=fixes.get((row["id"], number)),
                    risk=risk,
                )
                associated.add(name)
                if cutoff is not None and row["sequence"] > cutoff and expected == name:
                    admitted.add(name)
        # These are separate exchanges in one unlabelled annotation turn.
        # Keep the original turn denominator and never manufacture gold labels.
        for number, name in load(row["followups"]):
            group = items.setdefault(name, _Intent(name))
            group.count_turn(
                row,
                number,
                name,
                "",
                cutoff=cutoffs.get(name) if row["original"] else None,
                fix=None,
                risk=risk,
            )
            associated.add(name)
        for name in associated:
            group = items[name]
            group.calls += 1
            group.risks += int(risk)
            group.adverse += int(bool(row["adverse"]))
            group.missing += int(row["m0"] is None)
            if name in admitted:
                group.samples.append(tuple(row[f"m{i}"] for i in range(len(goals))))
    return {
        "rule_version": revision,
        "total_calls": calls,
        "total_turns": turns,
        "items": [
            item.result(contract, competing.get(name, {}))
            for name, item in items.items()
        ],
    }
