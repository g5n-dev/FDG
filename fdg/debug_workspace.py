"""Bound, offline input/output comparisons and tenant-local decision notes."""

from collections import Counter, defaultdict
from typing import Literal

from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator

from .cap_alignment import decode_json, digest, load_rows, redact, reject
from .core import actor, audit, dump, get_db, load, now, read_only, require, uid
from .debug_adapter import DebugBatch, compare_rounds, evaluate

router = APIRouter(prefix="/api/debug")
U, DB = Depends(actor), Depends(get_db)
PROTOCOL = "fdg/debug@1"
CHANGED = "系统绑定或接入范围已变化，请重新选择目标系统。"
MISSING = "记录不存在或无权访问。"
ALIASES = {
    "case_id": ("case_id", "request_id", "id", "业务编号", "单号", "编号"),
    "expected": ("expected", "reference", "gold", "预期", "预期值", "标准"),
    "baseline": ("baseline", "before", "原输出", "原版", "当前输出"),
    "candidate": ("candidate", "after", "候选输出", "新版", "新输出"),
}


def init(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS debug_runs(
        tenant TEXT NOT NULL, id TEXT NOT NULL, author TEXT NOT NULL,
        target TEXT NOT NULL, binding TEXT NOT NULL, evidence TEXT NOT NULL,
        lesson_id TEXT NOT NULL, meta TEXT NOT NULL, cases TEXT NOT NULL,
        created_at TEXT NOT NULL, PRIMARY KEY(tenant,id));
    CREATE INDEX IF NOT EXISTS debug_history ON debug_runs(tenant,author,created_at);
    CREATE TABLE IF NOT EXISTS debug_lessons(
        tenant TEXT NOT NULL, id TEXT NOT NULL, author TEXT NOT NULL,
        run_id TEXT NOT NULL, note TEXT NOT NULL, created_at TEXT NOT NULL,
        retired INTEGER NOT NULL DEFAULT 0, PRIMARY KEY(tenant,id), UNIQUE(tenant,run_id),
        FOREIGN KEY (tenant,run_id) REFERENCES debug_runs(tenant,id));
    """)


class Source(BaseModel):
    model_config = ConfigDict(extra="forbid")
    content: str
    format: Literal["json", "csv"] = "json"


class Run(DebugBatch):
    format: Literal["json", "csv"] = "json"
    source: Literal["local", "example"] = "local"
    parent_id: str = Field(default="", max_length=128)

    @model_validator(mode="before")
    @classmethod
    def parse_records(cls, fields):
        if isinstance(fields, dict):
            raw = fields.get("records")
            fmt = fields.get("format", "json")
            if isinstance(raw, str):
                records, _ = load_rows(raw, fmt)
                return dict(fields, records=records)
            if fmt == "csv":
                reject("CSV 需要含表头的完整文本。")
        return fields


class Note(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    share_mapping: bool = Field(default=False, strict=True)
    title: str = Field(min_length=1, max_length=80)
    reason: str = Field(min_length=1, max_length=600)
    action: str = Field(min_length=1, max_length=600)
    boundary: str = Field(min_length=1, max_length=600)


def _check_text(values):
    for text in values:
        if isinstance(text, str) and (redact(text) != text or "\x00" in text):
            reject("内容含号码、邮箱或无效字符，请先脱敏并核对。")


def _targets(db, u):
    require(u, "fde")
    targets = {}
    for row in db.execute(
        """SELECT id,name,kind,mode,config,created_at FROM targets
           WHERE tenant=? AND kind IN ('service','business') ORDER BY rowid""",
        (u["tenant"],),
    ):
        ident, name, kind, mode, *_ = row
        if mode != "io" and not (mode == "full" and u["mode"] == "full"):
            continue
        binding = digest([PROTOCOL, u["tenant"], u["mode"], *row])
        targets[ident] = dict(
            id=ident, name=name, kind=kind, mode=mode, binding=binding
        )
    return targets


def _valid(row, targets):
    return targets.get(row["target"], {}).get("binding") == row["binding"]


def _remember_input_shape(body, cases):
    # Expanding integer IDs into strings or missing columns into explicit nulls
    # can push a valid batch past 3 MiB. Record only how to render mapped fields.
    mapping = body.mapping.model_dump()
    for record, row in zip(body.records, cases, strict=True):
        if type(record[mapping["case_id"]]) is int:
            row["integer_id"] = True
        omitted = [key for key, name in mapping.items() if name not in record]
        if omitted:
            row["omitted"] = omitted


def _present(meta, cases):
    # JSON.parse collapses 1.0 to 1. Preserve the original numeric type when
    # displaying and resubmitting a frozen baseline from the browser.
    for row in cases:
        literals = {k: dump(v) for k, v in row.items() if type(v) is float}
        if row.pop("integer_id", False):
            literals["case_id"] = row["case_id"]
        if literals:
            row["literals"] = literals
    return dict(**meta, rows=cases)


def _read_run(db, u, targets, ident):
    row = db.execute(
        "SELECT * FROM debug_runs WHERE tenant=? AND id=? AND author=?",
        (u["tenant"], ident, u["id"]),
    ).fetchone()
    if not row:
        reject(MISSING, 404)
    if not _valid(row, targets):
        reject(CHANGED, 409)
    return load(row["meta"]), load(row["cases"])


def _report(db, u, targets, ident):
    meta, cases = _read_run(db, u, targets, ident)
    return _present(*_with_parent(db, u, targets, meta, cases))


def _lessons(db, u, targets):
    # Never project the author's per-case inputs/outputs into the team catalog.
    lessons = {}
    for row in db.execute(
        """SELECT l.*,r.target,r.binding,r.meta FROM debug_lessons l
           JOIN debug_runs r ON r.tenant=l.tenant AND r.id=l.run_id
           WHERE l.tenant=? AND l.retired=0 ORDER BY l.created_at DESC""",
        (u["tenant"],),
    ):
        if not _valid(row, targets):
            continue
        meta = load(row["meta"])
        lessons[row["id"]] = dict(
            **load(row["note"]),
            id=row["id"],
            run_id=row["run_id"],
            created_at=row["created_at"],
            mine=row["author"] == u["id"],
            **{
                key: meta[key]
                for key in (
                    "target",
                    "target_name",
                    "baseline_version",
                    "candidate_version",
                    "outcome",
                    "summary",
                    "source",
                    "protocol",
                )
            },
        )
    return lessons


@router.get("")
def workspace(u=U, db=DB):
    targets = _targets(db, u)
    lessons = _lessons(db, u, targets)
    history = []
    seen = set()
    breakdown: dict[str, dict[str, Counter]] = defaultdict(
        lambda: {"example": Counter(), "local": Counter()}
    )
    for row in db.execute(
        """SELECT author,target,binding,lesson_id,meta,evidence FROM debug_runs
           WHERE tenant=? AND (author=? OR lesson_id!='') ORDER BY created_at DESC""",
        (u["tenant"], u["id"]),
    ):
        if not _valid(row, targets):
            continue
        meta = load(row["meta"])
        if row["author"] == u["id"]:
            history.append(meta)
        key = row["lesson_id"], row["evidence"], meta["source"]
        if row["lesson_id"] in lessons and key not in seen:
            seen.add(key)
            breakdown[row["lesson_id"]][meta["source"]][meta["outcome"]] += 1
    for ident, lesson in lessons.items():
        counts = breakdown[ident]
        feedback = counts["example"] + counts["local"]
        lesson.update(
            retests=sum(feedback.values()) - feedback["incomplete"],
            feedback=dict(feedback),
            breakdown=counts,
        )
    return dict(
        protocol=PROTOCOL,
        tenant=u["tenant"],
        targets=list(targets.values()),
        runs=history,
        lessons=list(lessons.values()),
    )


@router.post("/inspect", dependencies=[Depends(read_only)])
def inspect(body: Source, u=U):
    require(u, "fde")
    records, columns = load_rows(body.content, body.format)
    if len(records) > 500:
        reject("单次最多对照 500 条。")
    mapping = {}
    for key, aliases in ALIASES.items():
        matches = [col for col in columns if col.lower() in aliases]
        mapping[key] = matches[0] if len(matches) == 1 else ""
    return dict(total=len(records), columns=columns, mapping=mapping)


@router.get("/runs/{ident}")
def report(ident: str, u=U, db=DB):
    data = _report(db, u, _targets(db, u), ident)
    if db.execute(
        "SELECT 1 FROM debug_lessons WHERE tenant=? AND run_id=? AND retired=1",
        (u["tenant"], ident),
    ).fetchone():
        data["lesson_retired"] = True
    return data


def _basis(cases):
    return digest(sorted((r["case_id"], r["expected"], r["baseline"]) for r in cases))


def _with_parent(db, u, targets, meta, cases):
    if not meta.get("parent_id"):
        return meta, cases
    # Read only the selected direct parent, never a sibling or the whole lineage.
    # Recheck access and the frozen basis on read, including for older reports.
    parent, previous = _read_run(db, u, targets, meta["parent_id"])
    if (
        parent["target"] != meta["target"]
        or parent["source"] != meta["source"]
        or parent["baseline_version"] != meta["baseline_version"]
        or parent["candidate_version"] == meta["candidate_version"]
        or _basis(previous) != _basis(cases)
    ):
        reject("复调请保留相同的系统、原版和逐笔预期，只替换候选版本与输出。", 409)
    delta, rows = compare_rounds(previous, cases)
    delta["previous_version"] = parent["candidate_version"]
    return dict(meta, vs_parent=delta), rows


def _check_reuse(db, u, targets, body, evidence):
    if body.lesson_id:
        if body.lesson_id not in _lessons(db, u, targets):
            reject("经验已停用或来源变更，请重新选择。", 409)
        # Relabelling a version or sorting the source examples is not a new test.
        if db.execute(
            """SELECT 1 FROM debug_runs r JOIN debug_lessons l
               ON l.tenant=r.tenant AND l.run_id=r.id
               WHERE r.tenant=? AND l.id=? AND r.evidence=?""",
            (u["tenant"], body.lesson_id, evidence),
        ).fetchone():
            reject(
                "同一系统的原案例不能作为这条经验的复验，请补充独立案例或新输出。", 409
            )


async def _unique_json(request: Request):
    # Typed JSON clients can send arrays directly. Reject duplicate keys before
    # using the framework's last-value-wins representation for the comparison.
    decode_json(await request.body())


@router.post("/runs", dependencies=[Depends(_unique_json)])
def compare(body: Run, u=U, db=DB):
    targets = _targets(db, u)
    selected = targets.get(body.target)
    if not selected or selected["binding"] != body.binding:
        reject(CHANGED, 409)
    result = evaluate(body)
    cases = result["rows"]
    _check_text(
        [
            body.baseline_version,
            body.candidate_version,
            *body.mapping.model_dump().values(),
        ]
    )
    _check_text(value for row in cases for value in row.values())
    evidence = digest([body.binding, sorted(cases, key=lambda r: r["case_id"])])
    _check_reuse(db, u, targets, body, evidence)
    fields = body.model_dump(exclude={"format", "records"})
    ident = "dbg_" + digest([PROTOCOL, u["tenant"], u["id"], fields, evidence])
    if db.execute(
        "SELECT 1 FROM debug_runs WHERE tenant=? AND id=?", (u["tenant"], ident)
    ).fetchone():
        return _report(db, u, targets, ident)
    stamp = now()
    meta = dict(
        **fields,
        id=ident,
        protocol=PROTOCOL,
        created_at=stamp,
        target_name=selected["name"],
        summary=result["summary"],
        outcome=result["outcome"],
    )
    # Keep the original evidence and run ID independent of the presentation.
    # History stores only counts, never a second copy of the parent's outputs.
    _remember_input_shape(body, cases)
    meta, rows = _with_parent(db, u, targets, meta, cases)
    db.execute(
        "INSERT INTO debug_runs VALUES(?,?,?,?,?,?,?,?,?,?)",
        (
            u["tenant"],
            ident,
            u["id"],
            body.target,
            body.binding,
            evidence,
            body.lesson_id,
            dump(meta),
            dump(cases),
            stamp,
        ),
    )
    audit(
        db,
        u,
        "debug.run",
        ident,
        dict(
            target=body.target,
            lesson_id=body.lesson_id,
            summary=result["summary"],
            outcome=result["outcome"],
        ),
    )
    from . import delivery_hooks

    delivery_hooks.debug(db, u, meta, rows)
    return _present(meta, rows)


@router.post("/runs/{ident}/lessons")
def save_lesson(ident: str, body: Note, u=U, db=DB):
    targets = _targets(db, u)
    source = _report(db, u, targets, ident)
    if source["outcome"] == "incomplete":
        reject("案例缺证，请补充依据后重新对照。", 409)
    note = body.model_dump(exclude={"share_mapping"})
    if body.share_mapping:
        note["mapping"] = source["mapping"]
    _check_text(note.values())
    existing = db.execute(
        "SELECT * FROM debug_lessons WHERE tenant=? AND run_id=?", (u["tenant"], ident)
    ).fetchone()
    if existing:
        if existing["retired"] or load(existing["note"]) != note:
            reject("这份报告已有经验记录，请复核历史或使用新的调试报告。", 409)
        lesson = existing["id"]
    else:
        lesson = uid("method_")
        db.execute(
            "INSERT INTO debug_lessons(tenant,id,author,run_id,note,created_at) VALUES(?,?,?,?,?,?)",
            (u["tenant"], lesson, u["id"], ident, dump(note), now()),
        )
        audit(db, u, "debug.lesson", lesson, {"run_id": ident})
    return next(item for item in workspace(u, db)["lessons"] if item["id"] == lesson)


@router.post("/lessons/{ident}/retire")
def retire(ident: str, u=U, db=DB):
    require(u, "fde")
    changed = db.execute(
        "UPDATE debug_lessons SET retired=1 WHERE tenant=? AND id=? AND author=? AND retired=0",
        (u["tenant"], ident, u["id"]),
    )
    if changed.rowcount:
        audit(db, u, "debug.retire", ident)
    elif not db.execute(
        "SELECT 1 FROM debug_lessons WHERE tenant=? AND id=? AND author=?",
        (u["tenant"], ident, u["id"]),
    ).fetchone():
        reject(MISSING, 404)
    return dict(id=ident, retired=True)
