"""Time-aligned speech QA and versioned intent rule evaluation on human-labelled turns."""

from collections import Counter, defaultdict
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .core import (
    VISIBLE_RESOURCE,
    actor,
    audit,
    digest,
    dump,
    get_db,
    load,
    now,
)
from .voice_calls import _require_fde, detail

router = APIRouter(prefix="/api/voice", tags=["语音标注与质检"])
U, DB = Depends(actor), Depends(get_db)
RULES = [
    {"intent": "投诉", "keywords": ["投诉", "不满意"]},
    {"intent": "转人工", "keywords": ["转人工", "人工客服"]},
    {"intent": "退费退款", "keywords": ["退费", "退款", "没到账"]},
    {"intent": "预约改期", "keywords": ["改期", "改到", "换时间"]},
    {"intent": "进度查询", "keywords": ["进度", "查一下", "到哪了"]},
    {"intent": "故障报修", "keywords": ["报修", "故障", "坏了"]},
    {"intent": "保修咨询", "keywords": ["保修", "质保"]},
    {"intent": "预约安装", "keywords": ["安装", "预约"]},
]
SERVICE_RULES = [
    *RULES[:6],
    {"intent": "费用咨询", "keywords": ["收费", "费用", "发票"]},
    {"intent": "预约办理", "keywords": ["预约", "预订"]},
]
PATH = "/projects/{project_id}/contracts/{version}/intents"
# Persisted bit values. Keep existing assignments stable when adding categories.
ISSUE_BITS = {"late": 1, "silence": 2, "overlap": 4, "unanswered": 8}


def init(db):
    db.executescript("""
        CREATE TABLE IF NOT EXISTS voice_index(
            tenant TEXT,call_id TEXT,revision INTEGER,intents TEXT,tags TEXT,risks INTEGER,
            machine TEXT,labels TEXT,rule_version INTEGER,timing_flags INTEGER NOT NULL DEFAULT 0,
            followups TEXT NOT NULL DEFAULT '[]',
            PRIMARY KEY(tenant,call_id));
        CREATE TABLE IF NOT EXISTS voice_rules(
            tenant TEXT,project_id TEXT,contract_version INTEGER,revision INTEGER,
            rules TEXT,actor TEXT,created_at TEXT,operation TEXT,checksum TEXT,
            PRIMARY KEY(tenant,project_id,contract_version,revision),UNIQUE(tenant,actor,operation));
        CREATE TABLE IF NOT EXISTS voice_intent_fixes(
            tenant TEXT NOT NULL,project_id TEXT NOT NULL,contract_version INTEGER NOT NULL,
            rule_version INTEGER NOT NULL,intent TEXT NOT NULL,call_id TEXT NOT NULL,
            label_revision INTEGER NOT NULL,turn INTEGER NOT NULL,cutoff INTEGER NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,rule_version,call_id,turn)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS voice_pending_retests(
            tenant TEXT NOT NULL,project_id TEXT NOT NULL,contract_version INTEGER NOT NULL,
            rule_version INTEGER NOT NULL,intent TEXT NOT NULL,origin INTEGER NOT NULL,
            cutoff INTEGER NOT NULL,
            PRIMARY KEY(tenant,project_id,contract_version,rule_version,intent)
        ) WITHOUT ROWID;
        CREATE TABLE IF NOT EXISTS voice_alternatives(
            tenant TEXT NOT NULL,call_id TEXT NOT NULL,rule_version INTEGER NOT NULL,
            revision INTEGER NOT NULL,alternatives TEXT NOT NULL,
            PRIMARY KEY(tenant,call_id)
        ) WITHOUT ROWID;
    """)
    _migrate_timing_flags(db)
    _migrate_followups(db)


def _migrate_followups(db):
    """Only edited turns can contain another customer request after a reply."""
    with db:
        db.execute("BEGIN IMMEDIATE")
        if any(
            col[1] == "followups"
            for col in db.execute("PRAGMA table_info(voice_index)")
        ):
            return
        db.execute(
            "ALTER TABLE voice_index ADD COLUMN followups TEXT NOT NULL DEFAULT '[]'"
        )
        # Use the indexed rule revision even for calls not in the current visible scope.
        # Preserve the original transcript, labels, rule history and business outcomes.
        after = 0
        while True:
            page = db.execute(
                """SELECT i.rowid,i.tenant,i.call_id,i.revision,i.rule_version,c.duration_ms,
                          l.segments,v.payload,r.rules
                   FROM voice_index i
                   JOIN voice_calls c ON c.tenant=i.tenant AND c.id=i.call_id
                   JOIN voice_labels l ON l.tenant=i.tenant AND l.call_id=i.call_id
                       AND l.revision=i.revision
                   JOIN voice_contracts v ON v.tenant=c.tenant AND v.project_id=c.project_id
                       AND v.version=c.contract_version
                   LEFT JOIN voice_rules r ON r.tenant=c.tenant AND r.project_id=c.project_id
                       AND r.contract_version=c.contract_version AND r.revision=i.rule_version
                   WHERE i.rowid>? AND i.revision>0 ORDER BY i.rowid LIMIT 64""",
                (after,),
            ).fetchall()
            if not page:
                return
            for (
                key,
                tenant,
                cid,
                rev,
                version,
                duration,
                encoded,
                payload,
                saved,
            ) in page:
                segments = load(encoded)
                if not any(
                    a["turn"] == b["turn"]
                    and a["speaker"] == "agent"
                    and b["speaker"] == "customer"
                    for a, b in zip(segments, segments[1:])
                ):
                    continue
                contract = load(payload)
                if version and not saved:
                    raise RuntimeError("无法确认已标注通话的历史规则版本")
                rules = load(saved) if saved else contract.get("initial_rules") or RULES
                report = timing(segments, duration, contract, rules)
                followups, intents = _indexed_requests(report)
                db.execute(
                    """UPDATE voice_index SET followups=?,intents=?,risks=?,timing_flags=?,machine=?
                       WHERE rowid=?""",
                    (
                        dump(followups),
                        dump(intents),
                        report["risks"],
                        _mask(report),
                        dump([t["intent"] for t in report["turns"] if t["text"]]),
                        key,
                    ),
                )
                db.execute(
                    INDEX_ALTERNATIVES,
                    (
                        tenant,
                        cid,
                        version,
                        rev,
                        dump(alternative_intents(segments, rules)),
                    ),
                )
            after = page[-1][0]


def _mask(report):
    return sum(ISSUE_BITS[issue] for issue in report["issues"])


def _migrate_timing_flags(db):
    """Upgrade pre-facet indexes once. Schema and data become visible atomically."""
    with db:
        # Multiple server workers may start against the same old database.
        db.execute("BEGIN IMMEDIATE")
        if any(
            col[1] == "timing_flags"
            for col in db.execute("PRAGMA table_info(voice_index)")
        ):
            return
        db.execute(
            "ALTER TABLE voice_index ADD COLUMN timing_flags INTEGER NOT NULL DEFAULT 0"
        )
        # No defects implies an empty mask. Replay only affected records, in
        # bounded pages, without fetching recordings or rerunning intent rules.
        after = 0
        while True:
            page = db.execute(
                """SELECT i.rowid,c.duration_ms,coalesce(l.segments,c.segments),v.payload
                   FROM voice_index i
                   JOIN voice_calls c ON c.tenant=i.tenant AND c.id=i.call_id
                   JOIN voice_contracts v ON v.tenant=c.tenant AND v.project_id=c.project_id
                       AND v.version=c.contract_version
                   LEFT JOIN voice_labels l ON l.tenant=i.tenant AND l.call_id=i.call_id
                       AND l.revision=i.revision
                   WHERE i.rowid>? AND i.risks>0 ORDER BY i.rowid LIMIT 64""",
                (after,),
            ).fetchall()
            if not page:
                return
            updates = []
            for row_id, duration, encoded, payload in page:
                segments = load(encoded)
                if "turn" not in segments[0]:
                    segments = _original({"segments": segments})["segments"]
                report = timing(segments, duration, load(payload), ())
                updates.append((_mask(report), row_id))
            db.executemany(
                "UPDATE voice_index SET timing_flags=? WHERE rowid=?", updates
            )
            after = page[-1][0]


def _rules(db, tenant, pid, version):
    row = db.execute(
        "SELECT revision,rules FROM voice_rules WHERE tenant=? AND project_id=? AND contract_version=? ORDER BY revision DESC LIMIT 1",
        (tenant, pid, version),
    ).fetchone()
    if row:
        return row[0], load(row[1])
    initial = db.execute(
        """SELECT json_extract(payload,'$.initial_rules') FROM voice_contracts
           WHERE tenant=? AND project_id=? AND version=?""",
        (tenant, pid, version),
    ).fetchone()
    return 0, load(initial[0]) if initial and initial[0] else RULES


def _matches(text, rules):
    folded = text.casefold()
    for index, rule in enumerate(rules):
        words = [word for word in rule["keywords"] if word.casefold() in folded]
        if words:
            yield index, words


def _exchanges(group, rules):
    """A reply closes only the preceding customer speech, never a later request."""
    customers = []
    exchanges = []
    hits: dict[int, set[str]] = defaultdict(set)
    # When a labelled turn is merged with a later unlabelled request, the
    # original gold covers only the explicitly marked speech. Never use the
    # value of that label to choose a keyword winner.
    marked_scope = any(p.get("intent") and p["speaker"] == "customer" for p in group)

    def finish(reply):
        text = "".join(part["text"] for part in customers)
        matched = list(_matches(text, rules))
        marked = any(part.get("intent") for part in customers)
        if not marked_scope or marked:
            for index, words in matched:
                hits[index].update(words)
        exchanges.append(
            {
                "start_ms": customers[0]["start_ms"],
                "marked": marked,
                "text": text,
                "intent": rules[matched[0][0]]["intent"] if matched else "",
                "response_ms": max(0, reply["start_ms"] - customers[-1]["end_ms"])
                if reply
                else None,
            }
        )
        customers.clear()

    for part in group:
        if part["speaker"] == "customer":
            customers.append(part)
        elif customers:
            finish(part)
    if customers:
        finish(None)
    # One winner per annotated turn for accuracy, plus each separate speech
    # exchange's leading match for routing. Never join words across a reply.
    return exchanges, [
        (i, [word for word in rules[i]["keywords"] if word in hits[i]])
        for i in sorted(hits)
    ]


def _additional(turn, exchanges, primary, expected):
    if len(exchanges) < 2 or (expected and not any(x["marked"] for x in exchanges)):
        return []
    names = dict.fromkeys(
        x["intent"]
        for x in exchanges
        if x["intent"] and not x["marked"] and x["intent"] != (expected or primary)
    )
    return [[turn, name] for name in names]


def _signals(segments, rules, followups=None):
    """Yield the actual customer turn number, all hits in priority order and their source."""
    if segments and "turn" not in segments[0]:
        segments = _original({"segments": segments})["segments"]
    groups = defaultdict(list)
    for part in segments:
        groups[part["turn"]].append(part)
    previous = {}
    for turn, group in groups.items():
        exchanges, direct = _exchanges(group, rules)
        if not exchanges:
            continue
        if followups is not None and len(exchanges) > 1:
            followups.extend(
                _additional(
                    turn,
                    exchanges,
                    rules[direct[0][0]]["intent"] if direct else "",
                    next((p["intent"] for p in group if p["intent"]), ""),
                )
            )
        hits = direct
        if not direct:
            source = max(
                (
                    ref
                    for p in group
                    for ref in p.get("related_turns", [])
                    if previous.get(ref)
                ),
                default=None,
            )
            if source is not None:
                hits = previous[source]
        previous[turn] = hits
        yield turn, hits, bool(direct)


def _alternatives(signals, rules, followups):
    primary, other = set(), set()
    for _, hits, direct in signals:
        if direct:
            primary.add(hits[0][0])
            other.update(index for index, _ in hits[1:])
    return sorted(
        {rules[i]["intent"] for i in other - primary} - {name for _, name in followups}
    )


def alternative_intents(segments, rules) -> list[str]:
    """Secondary direct hits, excluding every intent already selected in the call."""
    followups: list = []
    return _alternatives(_signals(segments, rules, followups), rules, followups)


INDEX_ALTERNATIVES = """INSERT OR REPLACE INTO voice_alternatives
    (tenant,call_id,rule_version,revision,alternatives) VALUES(?,?,?,?,?)"""


def timing(parts, duration, contract, rules):
    by_turn = defaultdict(list)
    gaps = []
    overlaps = []
    covered = customer_end = 0
    customer_start = -1
    for piece in parts:
        by_turn[piece["turn"]].append(piece)
        start, end = piece["start_ms"], piece["end_ms"]
        if start > covered:
            gaps.append((covered, start))
        covered = max(covered, end)
        if piece["speaker"] == "customer":
            customer_start, customer_end = start, end
        elif customer_start < start < customer_end:
            overlaps.append(
                {
                    "start_ms": start,
                    "end_ms": min(end, customer_end),
                    "turn": piece["turn"],
                }
            )
    if covered < duration:
        gaps.append((covered, duration))
    silence = [
        {"start_ms": a, "end_ms": b, "duration_ms": b - a}
        for a, b in gaps
        if b - a > contract["silence_limit_ms"]
    ]
    turns = []
    interrupted_turns = {item["turn"] for item in overlaps}
    predictions: dict[int, str] = {}
    for number, group in by_turn.items():
        exchanges, direct = _exchanges(group, rules)
        query = "".join(x["text"] for x in exchanges)
        suggestion, keywords = (
            (rules[direct[0][0]]["intent"], direct[0][1]) if direct else ("", [])
        )
        links = sorted({n for p in group for n in p["related_turns"]})
        inherited = None
        if query and not suggestion:
            inherited = next((n for n in reversed(links) if predictions.get(n)), None)
            if inherited is not None:
                suggestion = predictions[inherited]
        predictions[number] = suggestion
        expected = next((p["intent"] for p in group if p["intent"]), "")
        delays = [x["response_ms"] for x in exchanges if x["response_ms"] is not None]
        flags = []
        if any(delay > contract["response_limit_ms"] for delay in delays):
            flags.append("响应超时")
        if len(delays) < len(exchanges):
            flags.append("未见坐席回复")
        if number in interrupted_turns:
            flags.append("坐席抢话")
        turns.append(
            {
                "turn": number,
                "inherited": inherited,
                "text": query,
                "intent": suggestion,
                "keywords": keywords,
                "expected": expected,
                "response_ms": max(delays, default=None),
                "exchanges": exchanges if len(exchanges) > 1 else [],
                "flags": flags,
                "related_turns": links,
                "start_ms": group[0]["start_ms"],
                "end_ms": max(p["end_ms"] for p in group),
            }
        )
    counts = {
        "late": sum("响应超时" in t["flags"] for t in turns),
        "silence": len(silence),
        "overlap": max(0, len(overlaps) - contract["interruption_limit"]),
        "unanswered": sum("未见坐席回复" in t["flags"] for t in turns),
    }
    defects = sum(counts.values())
    return {
        "turns": turns,
        "gaps": silence,
        "overlaps": overlaps,
        "longest_ms": max((b - a for a, b in gaps), default=0),
        "risks": defects,
        "issues": [issue for issue, n in counts.items() if n],
        "status": "fail" if defects else "pass",
    }


def _indexed_requests(result):
    turns = result["turns"]
    followups = [
        pair
        for t in turns
        for pair in _additional(t["turn"], t["exchanges"], t["intent"], t["expected"])
    ]
    intents = {x["intent"] for x in turns if x["intent"]}
    return followups, sorted(intents | {name for _, name in followups})


def _index(db, tenant, call_id, labels, result, revision):
    turns = result["turns"]
    followups, intents = _indexed_requests(result)
    tags = sorted(
        set(labels["tags"])
        | {tag for item in labels["segments"] for tag in item["tags"]}
    )
    machine = [x["intent"] for x in turns if x["text"]]
    gold = [x["expected"] for x in turns if x["text"]]
    db.execute(
        """INSERT OR REPLACE INTO voice_index
           (tenant,call_id,revision,intents,tags,risks,machine,labels,rule_version,timing_flags,followups)
           VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
        (
            tenant,
            call_id,
            labels["revision"],
            dump(intents),
            dump(tags),
            result["risks"],
            dump(machine),
            dump(gold),
            revision,
            _mask(result),
            dump(followups),
        ),
    )


def _original(call):
    turn = 0
    pieces = []
    for part in call["segments"]:
        if not turn or part["speaker"] == "customer":
            turn += 1
        pieces.append(dict(**part, turn=turn, intent="", tags=[], related_turns=[]))
    return {"segments": pieces, "tags": [], "revision": 0}


def index_labels(db, u, call_id, labels):
    from .voice import get_contract

    call = detail(db, u, call_id)
    contract = get_contract(
        db, u["tenant"], call["project_id"], call["contract_version"]
    )
    revision, rules = _rules(
        db, u["tenant"], call["project_id"], call["contract_version"]
    )
    labels = labels or _original(call)
    _index(
        db,
        u["tenant"],
        call_id,
        labels,
        timing(labels["segments"], call["duration_ms"], contract, rules),
        revision,
    )
    db.execute(
        INDEX_ALTERNATIVES,
        (
            u["tenant"],
            call_id,
            revision,
            labels["revision"],
            dump(alternative_intents(labels["segments"], rules)),
        ),
    )


@router.get("/calls/{call_id}/quality")
def quality(
    call_id: str, revision: int | None = Query(None, ge=0, le=2**31 - 1), u=U, db=DB
):
    from .voice import get_contract
    from .voice_labels import read_labels

    call = detail(db, u, call_id)
    labels = read_labels(db, u, call_id, revision)
    project, version = call["project_id"], call["contract_version"]
    contract = get_contract(db, u["tenant"], project, version)
    rule_version, rules = _rules(db, u["tenant"], project, version)
    report = timing(labels["segments"], call["duration_ms"], contract, rules)
    comparison = None
    if labels["revision"]:
        from .voice_evaluation import compare

        comparison = compare(call["segments"], labels["segments"])
    return dict(
        **report,
        project_id=project,
        contract_version=version,
        title=call["title"],
        call_id=call_id,
        sample_id=call["sample_id"],
        revision=labels["revision"],
        tags=labels["tags"],
        history=labels["history"],
        rule_version=rule_version,
        comparison=comparison,
        limits={
            k: contract[k]
            for k in ("response_limit_ms", "silence_limit_ms", "interruption_limit")
        },
    )


class Strict(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", str_strip_whitespace=True)


class Rule(Strict):
    intent: str = Field(min_length=1, max_length=80)
    keywords: list[Annotated[str, Field(min_length=1, max_length=50)]] = Field(
        min_length=1, max_length=25
    )


class Candidate(Strict):
    previous: int = Field(ge=0, le=2**31 - 1)
    rules: list[Rule] = Field(min_length=1, max_length=40)

    @model_validator(mode="after")
    def unique(self):
        labels = [r.intent.casefold() for r in self.rules]
        words = [w.casefold() for r in self.rules for w in r.keywords]
        if len(set(labels)) != len(labels) or len(set(words)) != len(words):
            raise ValueError("意图名和关键词不能重复")
        return self


class Publish(Candidate):
    preview: str = Field(pattern=r"^[a-f0-9]{64}$")
    operation: str = Field(pattern=r"^[0-9A-Za-z_-]{8,120}$")


def _summary(gold, predicted):
    eligible = [(g, p) for g, p in zip(gold, predicted) if g]
    correct = sum(g == p for g, p in eligible)
    detected = sum(bool(p) for _, p in eligible)
    return {
        "total": len(gold),
        "known": len(eligible),
        "correct": correct,
        "detected": detected,
        "accuracy": 100 * correct / len(eligible) if eligible else None,
        "precision": 100 * correct / detected if detected else None,
        "f1": 200 * correct / (len(eligible) + detected) if eligible else None,
    }


def _scope(db, u, project, version):
    from .voice import get_contract

    _require_fde(u)
    contract = get_contract(db, u["tenant"], project, version)
    rev, rules = _rules(db, u["tenant"], project, version)
    return contract, rev, rules


WHERE = f"""FROM voice_calls c JOIN voice_index i ON i.tenant=c.tenant AND i.call_id=c.id
          WHERE c.tenant=:tenant AND c.project_id=:project AND c.contract_version=:version AND {VISIBLE_RESOURCE}"""


@router.get(PATH)
def score(project_id: str, version: int, u=U, db=DB):
    _, rev, rules = _scope(db, u, project_id, version)
    params = {"tenant": u["tenant"], "project": project_id, "version": version}
    machine, gold = [], []
    flagged: list[dict] = []
    for row in db.execute(
        f"SELECT c.id,c.title,i.machine,i.labels {WHERE} ORDER BY c.started_at DESC,c.id",
        params,
    ):
        predicted = load(row["machine"])
        targets = load(row["labels"])
        machine.extend(predicted)
        gold.extend(targets)
        for expected, actual in zip(targets, predicted):
            if expected and expected != actual and len(flagged) < 20:
                flagged.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "intent": actual,
                        "expected": expected,
                    }
                )
    history = [
        dict(r)
        for r in db.execute(
            "SELECT revision,actor,created_at,rules FROM voice_rules WHERE tenant=? AND project_id=? AND contract_version=? ORDER BY revision DESC LIMIT 20",
            (u["tenant"], project_id, version),
        )
    ]
    for h in history:
        h["rules"] = load(h["rules"])
    return {
        "revision": rev,
        "rules": rules,
        "history": history,
        "score": _summary(gold, machine),
        "errors": flagged,
        "intents": sorted(set(machine) - {""}),
    }


def _trial_rows(rows, rules):
    """Stream visible evidence in database order. Only transcripts cross the pipe."""
    from . import replay_sandbox as sandbox

    page, calls = [], []
    parts = chars = 0
    try:
        for row in rows:
            segments = load(row["segments"])
            if not isinstance(segments, list):
                raise sandbox.SandboxError(sandbox.INVALID)
            if page and (
                len(page) >= sandbox.TRIAL_CALLS
                or parts + len(segments) > sandbox.TRIAL_PARTS
                or chars + len(row["segments"]) > sandbox.TRIAL_CHARS
            ):
                yield from zip(page, sandbox.trial_batch(rules, calls), strict=True)
                page, calls = [], []
                parts = chars = 0
            page.append(row)
            calls.append(
                {
                    "id": row["id"],
                    "duration_ms": row["duration_ms"],
                    "segments": segments,
                }
            )
            parts += len(segments)
            chars += len(row["segments"])
        # Even an empty contract requires a functioning sandbox to publish.
        yield from zip(page, sandbox.trial_batch(rules, calls), strict=True)
    except sandbox.SandboxError as exc:
        raise HTTPException(503, str(exc)) from None


def _trial(db, u, pid, v, body, apply=False, *, target=None):
    _, rev, current = _scope(db, u, pid, v)
    if rev != body.previous:
        raise HTTPException(409, "意图规则已变化，请重新打开后回放。")
    rules = [item.model_dump() for item in body.rules]
    if rules == current:
        raise HTTPException(422, "请先修改规则，再回放候选。")
    params = {"tenant": u["tenant"], "project": pid, "version": v}
    query = f"""SELECT c.id,c.title,c.fingerprint,c.duration_ms,i.revision,i.machine,i.labels,
                    CASE WHEN i.revision=0 THEN c.segments ELSE
                        (SELECT s.segments FROM voice_labels s WHERE s.tenant=c.tenant
                            AND s.call_id=c.id AND s.revision=i.revision)
                    END AS segments
               {WHERE} ORDER BY c.id"""
    evidence, old, new, gold, changes = [], [], [], [], []
    updates, alternatives, fixes = [], [], []
    fixed = regressed = target_fixed = 0
    for row, index in _trial_rows(db.execute(query, params), rules):
        followups = index["followups"]
        predictions = index["predictions"]
        baseline = load(row["machine"])
        targets = load(row["labels"])
        for turn, previous, after, label in zip(
            index["turns"], baseline, predictions, targets, strict=True
        ):
            if previous == after:
                continue
            if label:
                if label == after:
                    fixed += 1
                    target_fixed += int(not target or label == target)
                    # Persist every real fix, independent of the UI's 50-row sample.
                    if apply and row["revision"] > 0:
                        fixes.append((label, row["id"], row["revision"], turn))
                regressed += int(label == previous)
            if len(changes) < 50:
                changes.append(
                    {
                        "id": row["id"],
                        "title": row["title"],
                        "turn": turn,
                        "before": previous,
                        "after": after,
                        "expected": label,
                    }
                )
        evidence.append([row["id"], row["fingerprint"], row["revision"]])
        old.extend(baseline)
        new.extend(predictions)
        gold.extend(targets)
        if apply:
            updates.append(
                (
                    dump(predictions),
                    dump(
                        sorted(
                            (set(predictions) - {""}) | {name for _, name in followups}
                        )
                    ),
                    dump(followups),
                    rev + 1,
                    u["tenant"],
                    row["id"],
                )
            )
            alternatives.append(
                (
                    u["tenant"],
                    row["id"],
                    rev + 1,
                    row["revision"],
                    dump(index["alternatives"]),
                )
            )
    token = digest(dump([u["tenant"], pid, v, rev, rules, evidence]))
    if apply:
        if token != body.preview:
            raise HTTPException(409, "样本、标注或规则已变化，请重新回放。")
        if regressed > fixed:
            raise HTTPException(409, "已标注轮次净退化，请修订规则后再启用。")
        if rev:
            # Capture only unresolved work while indexes still describe the old release.
            from .voice_progress import carry_retests

            carry_retests(db, u, pid, v, rev, {fix[0] for fix in fixes})
        db.executemany(
            "UPDATE voice_index SET machine=?,intents=?,followups=?,rule_version=? WHERE tenant=? AND call_id=?",
            updates,
        )
        db.executemany(INDEX_ALTERNATIVES, alternatives)
        if fixes:
            # Bound future observations by import order across the whole contract.
            # No historical release is backfilled from today's predictions.
            cutoff = db.execute(
                """SELECT max(sequence) FROM voice_calls
                WHERE tenant=:tenant AND project_id=:project AND contract_version=:version""",
                params,
            ).fetchone()[0]
            db.executemany(
                """INSERT INTO voice_intent_fixes
                (tenant,project_id,contract_version,rule_version,intent,call_id,label_revision,turn,cutoff)
                VALUES(?,?,?,?,?,?,?,?,?)""",
                ((u["tenant"], pid, v, rev + 1, *fix, cutoff) for fix in fixes),
            )
    result = {
        "before": _summary(gold, old),
        "after": _summary(gold, new),
        "fixed": fixed,
        "regressed": regressed,
        "changes": changes,
        "changed": sum(a != b for a, b in zip(old, new)),
        "preview": token,
    }
    if target is not None:
        result["target_fixed"] = target_fixed
    return result


def _search(db, params, rules, intent):
    """Count exact gains and losses for all one-rule moves in one labeled scan.

    Reordering or transferring a trigger preserves the set of turns with a
    direct match. Linked turns therefore keep the same source and can use its
    full hit list. An earlier move replaces the winner if it crosses that
    winner. A later move only replaces it with the second match.
    """
    order = {r["intent"]: i for i, r in enumerate(rules)}
    if intent and intent not in order:
        raise HTTPException(409, "本版规则未配置该意图，请先添加意图及关键词并回放。")
    known = errors = 0
    gains, losses = Counter(), Counter()
    down_gains, down_losses = Counter(), Counter()
    transfers, protected = Counter(), set()
    query = f"""SELECT i.machine,i.labels,
                  (SELECT l.segments FROM voice_labels l WHERE l.tenant=i.tenant
                   AND l.call_id=i.call_id AND l.revision=i.revision) AS segments
                  {WHERE} AND i.revision>0
                  AND EXISTS(SELECT 1 FROM json_each(i.labels) WHERE value<>'')"""
    for row in db.execute(query, params):
        signals = _signals(load(row["segments"]), rules)
        for (_, hits, _), old, label in zip(
            signals, load(row["machine"]), load(row["labels"]), strict=True
        ):
            if not label:
                continue
            relevant = not intent or label == intent
            known += int(relevant)
            errors += int(relevant and old != label)
            if not hits:
                continue
            first, words = hits[0]
            if old == label:
                # Protect every previously correct decision, including a sole
                # keyword winner with no conflicting matches of its own.
                if len(words) == 1:
                    protected.add((first, words[0]))
                for rival, _ in hits[1:]:
                    losses[rival, first] += 1
                if len(hits) > 1:
                    down_losses[first, hits[1][0]] += 1
                continue
            if not relevant or label not in order:
                continue
            wanted = order[label]
            if any(index == wanted for index, _ in hits[1:]):
                gains[wanted, first] += 1
                if hits[1][0] == wanted:
                    down_gains[first, wanted] += 1
                    if (
                        len(words) == 1
                        and len(rules[first]["keywords"]) > 1
                        and len(rules[wanted]["keywords"]) < 25
                    ):
                        transfers[first, words[0], wanted] += 1

    if not known:
        raise HTTPException(
            409,
            "当前范围没有该意图的人工标注，请先标注可见客户轮次。"
            if intent
            else "请先为客户轮次补充人工标注。",
        )
    if not errors:
        raise HTTPException(409, "当前人工标注范围没有错判，无需调整规则。")
    if not gains:
        raise HTTPException(
            409, "错判轮次没有可调整的关键词命中冲突，请检查意图和关键词后再回放。"
        )

    best = None
    for source in range(len(rules)):
        for step, fixes, risks in ((-1, gains, losses), (1, down_gains, down_losses)):
            repaired = 0
            for dest in range(source + step, len(rules) if step > 0 else -1, step):
                if risks[source, dest]:
                    break
                repaired += fixes[source, dest]
                if repaired:
                    # Prefer the shortest move, then a promotion for equal gains.
                    rank = (repaired, -abs(source - dest), -step, -source)
                    if best is None or rank > best[0]:
                        best = (rank, source, dest)
    proposed = list(rules)
    if best:
        _, source, dest = best
        proposed.insert(dest, proposed.pop(source))
        relation = "之前" if source > dest else "之后"
        summary = f"建议将「{rules[source]['intent']}」移到「{rules[dest]['intent']}」{relation}。关键词保持不变。"
    else:
        # Only move one existing trigger between two rules that already
        # matched the same disagreement. Never copy phrases out of call text.
        choice = min(
            (
                (-count, s, w, d)
                for (s, w, d), count in transfers.items()
                if (s, w) not in protected
            ),
            default=None,
        )
        if choice is None:
            raise HTTPException(
                409, "可用调整会引入新增错判，请补充分歧样本或手动修改关键词后回放。"
            )
        _, source, word, dest = choice
        proposed[source] = {
            **rules[source],
            "keywords": [w for w in rules[source]["keywords"] if w != word],
        }
        proposed[dest] = {**rules[dest], "keywords": [*rules[dest]["keywords"], word]}
        summary = f"建议将关键词「{word}」从「{rules[source]['intent']}」移至「{rules[dest]['intent']}」。规则顺序保持不变。"
    return proposed, summary, known, errors


@router.get(PATH + "/suggest")
def suggest(
    project_id: str, version: int, intent: str = Query("", max_length=80), u=U, db=DB
):
    """Rank only visible disagreements, then perform one full publication-ready replay."""
    _, revision, rules = _scope(db, u, project_id, version)
    intent = intent.strip()
    params = {"tenant": u["tenant"], "project": project_id, "version": version}
    proposed, summary, known, errors = _search(db, params, rules, intent)
    body = Candidate(previous=revision, rules=proposed)
    trial = _trial(db, u, project_id, version, body, target=intent)
    target_fixed = trial.pop("target_fixed")
    if not target_fixed or trial["regressed"]:
        raise HTTPException(
            409, "完整回放无法在无新增错判的条件下修复目标意图，请核对人工标注。"
        )
    return {
        "revision": revision,
        "rules": proposed,
        "summary": summary,
        "trial": trial,
        "intent": intent,
        "target_fixed": target_fixed,
        "target_known": known,
        "target_errors": errors,
    }


@router.post(PATH + "/preview")
def preview(project_id: str, version: int, body: Candidate, u=U, db=DB):
    return _trial(db, u, project_id, version, body)


@router.post(PATH + "/publish")
def publish(project_id: str, version: int, body: Publish, u=U, db=DB):
    _require_fde(u)
    fingerprint = digest(dump([project_id, version, body.model_dump()]))
    replay = db.execute(
        "SELECT checksum,revision FROM voice_rules WHERE tenant=? AND actor=? AND operation=?",
        (u["tenant"], u["id"], body.operation),
    ).fetchone()
    if replay:
        if replay["checksum"] != fingerprint:
            raise HTTPException(409, "操作号已用于另一版规则。")
        return {"revision": replay["revision"]}
    _trial(db, u, project_id, version, body, True)
    revision = body.previous + 1
    db.execute(
        "INSERT INTO voice_rules VALUES(?,?,?,?,?,?,?,?,?)",
        (
            u["tenant"],
            project_id,
            version,
            revision,
            dump([item.model_dump() for item in body.rules]),
            u["id"],
            now(),
            body.operation,
            fingerprint,
        ),
    )
    audit(
        db,
        u,
        "voice.intent.publish",
        project_id,
        {"version": version, "revision": revision},
    )
    return {"revision": revision}
