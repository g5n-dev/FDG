"""Metric contracts, frozen task graphs and evidence-derived progress."""

from datetime import date, timedelta
from decimal import Decimal
from math import ceil, floor
from typing import Annotated, Literal

from fastapi import HTTPException
from pydantic import Discriminator, Field, Tag, model_validator

from . import delivery_dsl as dsl
from .delivery_evidence import resolve
from .delivery_store import Day, Key, Strict, Text, Version, person, stamp, today

Code = Annotated[str, Field(pattern=r"^[A-Za-z0-9_\-]{1,40}$")]
MAX_OUTCOMES = 5000


class Voice(Strict):
    project_id: Key
    version: Version


class Clause(Strict):
    id: Code
    title: Key
    scope: Text
    metric: Key
    unit: Key = "件"
    op: Literal["gte", "lte"] = "gte"
    threshold: float = Field(ge=0, le=100)
    minimum: int = Field(ge=1, le=10**9)
    coverage: float = Field(ge=0, le=100)


class Task(Strict):
    id: Code
    name: Key
    owner: Key
    reviewer: Key
    due: Day
    weight: int = Field(ge=1, le=100)
    deliverable: Text
    depends: list[Code] = Field(default_factory=list, max_length=60)
    clauses: list[Code] = Field(min_length=1, max_length=30)
    kind: Literal["work", "review", "signoff"] = "work"
    # Keep requests without DSL fields byte-compatible with the retry ledger.
    modules: list[dsl.Module] | None = Field(
        default=None, min_length=2, max_length=6, exclude_if=lambda v: v is None
    )
    evidence: Literal[
        "any",
        "document",
        "case",
        "evaluation",
        "work",
        "debug",
        "mapping",
        "voice_job",
        "date",
        "promotion",
    ] = "any"


class Definition(Strict):
    customer: Key
    project: Key
    number: Key
    title: Key
    start: Day
    end: Day
    owner: Key
    signatory: Key
    reason: Text
    document: str = Field(default="", max_length=300)
    voice: Voice | None = None
    clauses: list[Clause] = Field(default_factory=list, max_length=29)
    tasks: list[Task] = Field(default_factory=list, max_length=60)

    @model_validator(mode="after")
    def check(self):
        if date.fromisoformat(self.end) > date.max - timedelta(days=2):
            raise ValueError("须为期末复测和签收预留日期")
        if date.fromisoformat(self.start) > date.fromisoformat(self.end):
            raise ValueError("考核期结束日早于开始日")
        ids = {x.id for x in self.clauses}
        if (
            (not ids and not self.voice)
            or len(ids) != len(self.clauses)
            or "voice" in ids
        ):
            raise ValueError("至少一条口径，条款标识唯一且不能使用保留标识 voice")
        for t in self.tasks:
            date.fromisoformat(t.due)
        return self


class Goal(Strict):
    """A rate over unique business requests. True means the numerator occurred."""

    id: Code
    metric: Key
    scope: Text
    numerator: Text
    source: Text
    unit: Key = "笔"
    op: Literal["gte", "lte"]
    threshold: float = Field(ge=0, le=100)
    minimum: int = Field(ge=1, le=10**9)
    coverage: float = Field(ge=0, le=100)


class MetricTask(Task):
    # The legacy task schema and retry digest must keep their original field order.
    clauses: list[Code] = Field(alias="metrics", min_length=1, max_length=6)
    kind: Literal["work", "review"] = "work"


class MetricDefinition(Strict):
    project: Key
    number: Key | None = None
    title: Key | None = None
    owner: Key | None = None
    start: Day
    end: Day
    collection: Literal["requests", "totals"] | None = None
    north_star: Goal | None = None
    guards: list[Goal] = Field(default_factory=list, max_length=5)
    voice: Voice | None = None
    tasks: list[MetricTask] = Field(default_factory=list, max_length=60)
    reason: str = Field(default="", max_length=500)

    @model_validator(mode="after")
    def check(self):
        if date.fromisoformat(self.end) == date.max:
            raise ValueError("须为期末独立复测预留日期")
        if date.fromisoformat(self.start) > date.fromisoformat(self.end):
            raise ValueError("观察期结束日早于开始日")
        if self.voice:
            if self.north_star or self.guards or self.collection:
                raise ValueError("语音项目直接读取绑定版本的北极星和护栏，不能另填目标")
            if not self.number:
                raise ValueError("请沿用语音来源的指标编号")
        elif self.north_star is None:
            raise ValueError("请定义一个北极星指标")
        else:
            goals = [self.north_star, *self.guards]
            if self.collection != "totals":
                if len({g.unit for g in goals}) != 1:
                    raise ValueError("同批回执应使用同一单位，分母不同请改用逐项汇总")
                if any(g.minimum > MAX_OUTCOMES for g in goals):
                    raise ValueError("逐笔评测上限为 5,000 笔，超过上限请使用逐项汇总")
            ids = {goal.id for goal in goals}
            names = {goal.metric.casefold() for goal in goals}
            if len(ids) != len(goals) or len(names) != len(goals) or "voice" in ids:
                raise ValueError("北极星和护栏的标识、名称须各自唯一，voice 为保留标识")
        for task in self.tasks:
            date.fromisoformat(task.due)
        return self


def _schema(value):
    if (
        isinstance(value, Definition)
        or isinstance(value, dict)
        and "signatory" in value
    ):
        return "legacy"
    return "metrics"


Contract = Annotated[
    Annotated[MetricDefinition, Tag("metrics")] | Annotated[Definition, Tag("legacy")],
    Discriminator(_schema),
]


def goals(definition):
    if "north_star" not in definition:
        return definition["clauses"]
    if definition.get("voice"):
        return []
    return [definition["north_star"], *definition["guards"]]


def bindings(task):
    return task["metrics"] if "metrics" in task else task["clauses"]


class Evidence(Strict):
    kind: Literal[
        "document",
        "case",
        "evaluation",
        "work",
        "debug",
        "mapping",
        "voice_job",
        "date",
        "promotion",
    ]
    reference: Text
    basis: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    note: Text
    received: Day | None = None
    signer: Key | None = None
    checks: list[Key] = Field(
        default_factory=list, max_length=12, exclude_if=lambda v: not v
    )


class Measure(Strict):
    total: int = Field(ge=0, le=10**9)
    known: int = Field(ge=0, le=10**9)
    numerator: int = Field(ge=0, le=10**9)
    through: Day
    reference: Text

    @model_validator(mode="after")
    def check(self):
        date.fromisoformat(self.through)
        if not self.numerator <= self.known <= self.total:
            raise ValueError("分子、可判量与总量不一致")
        return self


class Outcome(Strict):
    id: Key
    observed: dict[Code, bool | None] = Field(min_length=1, max_length=6)


class Outcomes(Strict):
    through: Day
    reference: Text
    rows: list[Outcome] = Field(min_length=1, max_length=MAX_OUTCOMES)

    @model_validator(mode="after")
    def unique_requests(self):
        date.fromisoformat(self.through)
        if len({row.id for row in self.rows}) != len(self.rows):
            raise ValueError("业务编号重复，须核对原始回执后再评测")
        return self


def aggregate(definition, batch):
    """Score a shared population. Unknown observations stay in its denominator."""
    targets = {g["id"]: g for g in goals(definition)}
    if len({g["unit"] for g in targets.values()}) != 1:
        raise HTTPException(422, "批量评测须使用相同的样本单位，其他情况请逐项登记。")
    known = dict.fromkeys(targets, 0)
    hits = dict.fromkeys(targets, 0)
    issues = []
    for n, row in enumerate(batch.rows, 1):
        if row.observed.keys() != targets.keys():
            raise HTTPException(422, f"第 {n} 笔须覆盖所有指标，缺证请填 null。")
        missing, adverse = [], []
        for key, goal in targets.items():
            value = row.observed[key]
            if value is None:
                missing.append(key)
                continue
            known[key] += 1
            hits[key] += int(value)
            if value != (goal["op"] == "gte"):
                adverse.append(key)
        if missing or adverse:
            issues.append(dict(id=row.id, missing=missing, adverse=adverse))
    digest = stamp(sorted((row.id, sorted(row.observed.items())) for row in batch.rows))
    measures = {
        key: dict(
            reference=batch.reference,
            through=batch.through,
            total=len(batch.rows),
            known=known[key],
            numerator=hits[key],
            rows_digest=digest,
        )
        for key in targets
    }
    return measures, issues


def template(start, end, owner, reviewer, clauses, *, primary=None):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    steps = [
        ("确认合同与验收范围", 10, "work", "双方确认的条款与验收口径", "scope"),
        ("业务系统与数据建模", 15, "work", "租户业务映射、字段与用例", "data"),
        ("基线评测", 15, "work", "基线评测报告与缺证清单", "baseline"),
        ("整改与补证", 20, "work", "整改版本及补证回执", "improve"),
        ("独立复测", 25, "review", "逐条复核合同期报告及护栏", "verify"),
        ("客户签收", 15, "signoff", "客户代表签收凭据编号", "handover"),
    ]
    if primary:
        steps = [
            ("定义成功条件", 10, "work", f"核对{primary}的分子、分母和护栏", "scope"),
            (
                "对齐业务回执",
                15,
                "work",
                "按业务编号去重，核对数据来源和缺证规则",
                "data",
            ),
            ("测量基线", 15, "work", "固定金标与版本，区分失败和缺证", "baseline"),
            ("整改与回归", 20, "work", "按同一批业务请求核对改进和护栏退化", "improve"),
            (
                "独立复测",
                40,
                "review",
                "检查留出样本、观察期北极星及全部护栏",
                "verify",
            ),
        ]
    return [
        dict(
            id=f"T{i}",
            name=name,
            weight=weight,
            kind=kind,
            owner=owner,
            reviewer=reviewer,
            deliverable=result,
            due=(first + timedelta(days=(last - first).days * (i - 1) // 4)).isoformat()
            if i <= 4
            else (last + timedelta(days=i - 4)).isoformat(),
            **{"metrics" if primary else "clauses": clauses},
            depends=[f"T{i - 1}"] if i > 1 else [],
            evidence="document" if i == 6 else "any",
            modules=[
                {"type": "guide", "stage": stage},
                *(
                    [{"type": "criteria"}]
                    if primary or stage in ("scope", "verify")
                    else []
                ),
                {"type": "signoff" if kind == "signoff" else "evidence"},
                {"type": "approval"},
            ],
        )
        for i, (name, weight, kind, result, stage) in enumerate(steps, 1)
    ]


def graph(tasks):
    remaining = {x["id"]: x for x in tasks}
    ordered = []
    ancestors = {}
    if len(remaining) != len(tasks):
        raise HTTPException(422, "任务编号不能重复。")
    while remaining:
        ready = [
            k for k, t in remaining.items() if set(t["depends"]) <= ancestors.keys()
        ]
        if not ready:
            raise HTTPException(422, "前置任务缺失或存在循环依赖。")
        for k in ready:
            t = remaining.pop(k)
            parents = set(t["depends"])
            ancestors[k] = parents.union(*(ancestors[p] for p in parents))
            ordered.append(t)
    return ordered, ancestors


def validate(db, tenant, definition):
    tasks = definition["tasks"]
    clauses = {c["id"] for c in goals(definition)}
    if definition.get("voice"):
        clauses.add("voice")
    if sum(t["weight"] for t in tasks) != 100:
        raise HTTPException(422, "所有必交任务的验收权重合计必须为 100%。")
    ordered, parents = graph(tasks)
    for t in tasks:
        dsl.modules(t)
        if (
            not set(bindings(t)) <= clauses
            or len(set(bindings(t))) != len(bindings(t))
            or len(set(t["depends"])) != len(t["depends"])
        ):
            raise HTTPException(422, "关联指标或前置任务缺失或重复。")
        if t["evidence"] == "voice_job" and not definition.get("voice"):
            raise HTTPException(422, "指定语音评测凭据的任务须先引用相应语音合同。")
        if t["owner"] == t["reviewer"]:
            raise HTTPException(422, "任务执行人和独立验收人必须不同。")
        if t["due"] < definition["start"] or any(
            x["due"] > t["due"] for x in tasks if x["id"] in t["depends"]
        ):
            raise HTTPException(422, "截止日不能早于考核开始日或前置任务截止日。")
    for ident in {definition["owner"], *(t["owner"] for t in tasks)}:
        person(db, tenant, ident, "fde")
    for ident in {t["reviewer"] for t in tasks}:
        person(db, tenant, ident, "approver")
    if "north_star" in definition:
        review = ordered[-1]
        if (
            review["kind"] != "review"
            or any(t["kind"] != "work" for t in ordered[:-1])
            or len(parents[review["id"]]) != len(tasks) - 1
            or set(bindings(review)) != clauses
            or review["due"] <= definition["end"]
        ):
            raise HTTPException(
                422,
                "最后须有一项独立复测，汇集全部任务、覆盖北极星与所有护栏，截止日在观察期之后。",
            )
        return
    if (
        len(tasks) < 2
        or any(t["kind"] != "work" for t in ordered[:-2])
        or [t["kind"] for t in ordered[-2:]] != ["review", "signoff"]
        or len(parents[ordered[-2]["id"]]) != len(tasks) - 2
        or ordered[-2]["id"] not in ordered[-1]["depends"]
        or any(set(t["clauses"]) != clauses for t in ordered[-2:])
        or ordered[-1]["evidence"] not in ("any", "document")
        or ordered[-2]["due"] <= definition["end"]
        or ordered[-1]["due"] <= definition["end"]
    ):
        raise HTTPException(
            422,
            "须由一项独立复测汇集全部交付，最后一项客户签收依赖复测、覆盖全部条款且截止日在期末之后。",
        )


def manual_metric(clause, measure, end):
    m = measure or {}
    total, known, numerator = (m.get(k, 0) for k in ("total", "known", "numerator"))
    sufficient = known >= clause["minimum"] and known * 100 >= total * Decimal(
        str(clause["coverage"])
    )
    delta = numerator * 100 - known * Decimal(str(clause["threshold"]))
    passed = delta >= 0 if clause["op"] == "gte" else delta <= 0
    return dict(
        clause=clause["id"],
        key=clause["id"],
        label=clause["metric"],
        unit="%",
        op=clause["op"],
        threshold=clause["threshold"],
        total=total,
        known=known,
        numerator=numerator,
        minimum=clause["minimum"],
        coverage=clause["coverage"],
        value=numerator * 100 / known if known else None,
        status="unknown" if not sufficient else "pass" if passed else "fail",
        through=m.get("through"),
        complete=m.get("through") == end,
        reference=m.get("reference"),
        revision=m.get("revision"),
    )


def voice_contract(db, tenant, definition):
    from .voice import get_contract

    bound = definition["voice"]
    contract = get_contract(db, tenant, bound["project_id"], bound["version"])
    current = db.execute(
        "SELECT max(version) FROM voice_contracts WHERE tenant=? AND project_id=?",
        (tenant, bound["project_id"]),
    ).fetchone()[0]
    if (
        current != bound["version"]
        or contract["start_date"] != definition["start"]
        or contract["end_date"] != definition["end"]
        or contract["contract_no"] != definition["number"]
    ):
        raise HTTPException(
            409, "请按当前语音合同编号、版本和完整考核期建立或修订交付合同。"
        )
    return contract


def voice_metrics(db, tenant, definition):
    from . import voice, voice_cycles

    contract = voice_contract(db, tenant, definition)
    user = person(db, tenant, definition["owner"], "fde")
    if user["mode"] != "full":
        raise HTTPException(409, "语音合同依据超出当前接入范围。")
    project, version = contract["project_id"], contract["version"]
    report, _ = voice._measure(db, tenant, contract, include_quality=True, viewer=user)
    raw = db.execute(
        """SELECT count(*),max(sequence) FROM voice_calls WHERE tenant=? AND project_id=? AND contract_version=?""",
        (tenant, project, version),
    ).fetchone()
    if raw[0] != report["total"]:
        raise HTTPException(409, "合同范围内有不可核对的依据，暂停全期结论。")
    metrics = [
        dict(
            x,
            clause="voice",
            minimum=contract["min_calls"],
            coverage=contract["min_coverage"],
            complete=today() > contract["end_date"],
            revision=raw[1],
        )
        for x in [report["north_star"], *report["guards"]]
    ]
    cycles = voice_cycles._read(
        db,
        tenant,
        "project_id=:project AND version=:version",
        dict(project=project, version=version),
    )
    cycle = None
    if cycles:
        row = cycles[0]
        cycle = {
            k: row[k]
            for k in (
                "id",
                "status",
                "min_new_calls",
                "observation",
                "closed_at",
                "updated_at",
            )
        }
    return metrics, cycle, contract["demo"]


def metrics(db, tenant, definition, runtime):
    items = [
        manual_metric(c, runtime.get("measures", {}).get(c["id"]), definition["end"])
        for c in goals(definition)
    ]
    cycle = None
    demo = False
    error = None
    if definition.get("voice"):
        try:
            extra, cycle, demo = voice_metrics(db, tenant, definition)
            items.extend(extra)
        except HTTPException:
            error = "语音合同版本或授权范围已变化，请核对并修订。"
    demo = demo or any(
        (dsl.find(t, "comparison") or {}).get("source") == "example"
        for t in definition["tasks"]
    )
    ready = (
        bool(items)
        and not error
        and all(x["status"] == "pass" and x["complete"] for x in items)
    )
    reason = error
    if not reason and today() <= definition["end"]:
        reason = "考核期尚未结束"
    if not reason and not ready:
        reason = "全期指标未全部达标或缺少覆盖期末的证据"
    if not reason and cycle and cycle["status"] != "pass":
        reason = "最新整改复测未通过或仍在补样，请核对新增复测结果"
    report = dict(
        items=items,
        cycle=cycle,
        demo=demo,
        ready=ready and not reason,
        blocker=reason,
        passed=sum(x["status"] == "pass" for x in items),
        unavailable=bool(error),
    )
    if "north_star" in definition:
        # Keep the legacy report byte-for-byte stable. Its digest is part of
        # each saved review. Only metric contracts carry a metric verdict.
        for i, item in enumerate(items):
            item["role"] = "north_star" if i == 0 else "guard"
            # Explain the boundary as counts for a fixed population. Never
            # use rounded percentages, or treat missing evidence as a miss.
            if item["clause"] != "voice":
                coverage = Decimal(str(item["coverage"])) * item["total"] / 100
                target = Decimal(str(item["threshold"])) * item["known"] / 100
                item["required_known"] = max(item["minimum"], ceil(coverage))
                item["target_count"] = (ceil if item["op"] == "gte" else floor)(target)
        failed = [item for item in items if item["status"] == "fail"]
        if failed and not error:
            report["blocker"] = "、".join(
                ("北极星" if x["role"] == "north_star" else "护栏")
                + "「"
                + x["label"]
                + "」未达标"
                for x in failed
            )
        elif not ready and not error and today() > definition["end"]:
            missing = [
                x["label"]
                for x in items
                if x["status"] == "unknown" or not x["complete"]
            ]
            report["blocker"] = (
                "全期指标未全部达标，请补齐" + "、".join(missing) + "的证据"
            )
        report["verdict"] = (
            "fail" if failed else "pass" if report["ready"] else "unknown"
        )
    return report


def progress(db, u, contract, *, report=None, people=None):
    # The same actor can sign thousands of receipts. Deduplicate role lookups
    # only within this authorized SQLite snapshot, never across a request/write.
    if people is None:
        people = {}

    def authorized(ident, role):
        key = u["tenant"], ident, role
        if key not in people:
            people[key] = person(db, *key)
        return people[key]

    definition = contract["definition"]
    runtime = contract["runtime"]
    current = today()
    report = report or metrics(db, u["tenant"], definition, runtime)
    ordered, _ = graph(definition["tasks"])
    rows = []
    accepted = set()
    invalid = []
    submitted = weight = planned = 0
    for task in ordered:
        key = task["id"]
        missing = [i for i in task["depends"] if i not in accepted]
        blocker = "等待前置任务 " + "、".join(missing) if missing else None
        claim = runtime.get("proofs", {}).get(key)
        if task["kind"] != "work" and not blocker:
            blocker = report["blocker"]
        if claim and not blocker:
            try:
                user = authorized(claim["actor"], "fde")
                if (
                    claim["actor"] != task["owner"]
                    or resolve(db, user, claim["proof"], definition, task)
                    != claim["source"]
                ):
                    blocker = "交付依据已变化，须重新提交"
                if task["kind"] != "work" and claim.get("measurement") != stamp(report):
                    blocker = "复测依据已更新，须重新验收"
                if claim.get("accepted"):
                    authorized(claim["accepted"]["actor"], "approver")
            except (
                HTTPException,
                ValueError,
                TypeError,
                AttributeError,
                KeyError,
                IndexError,
            ):
                blocker = "来源版本或人员授权已变化，须复核"
        if claim and blocker:
            invalid.append(key)
        valid = claim if not blocker else None
        review = valid and valid.get("accepted")
        if valid:
            submitted += 1
        if review:
            accepted.add(key)
            weight += task["weight"]
        if task["due"] < current:
            planned += task["weight"]
        state = (
            "accepted"
            if review
            else "submitted"
            if valid
            else "blocked"
            if blocker
            else "returned"
            if key in runtime.get("returns", {})
            else "ready"
        )
        rows.append(
            {
                **task,
                "state": state,
                "blocker": blocker,
                "claim": valid,
                "returned": runtime.get("returns", {}).get(key),
                "overdue": state != "accepted" and task["due"] < current,
                "next_owner": task["reviewer"]
                if state == "submitted"
                else task["owner"],
            }
        )
    count = len(ordered)
    completed = bool(
        count and len(accepted) == count and report["ready"] and weight == 100
    )
    metric_contract = "north_star" in definition
    next_steps = [r["id"] for r in rows if r["state"] not in ("accepted", "blocked")]
    return dict(
        tasks=rows,
        submitted=submitted,
        total=count,
        execution=round(100 * submitted / count, 1) if count else 0,
        accepted=len(accepted),
        weight=weight,
        planned=planned,
        variance=weight - planned,
        overdue=sum(r["overdue"] for r in rows),
        blocked=sum(bool(r["blocker"]) for r in rows),
        next=next_steps,
        invalid=invalid,
        report=report,
        signed=completed and not metric_contract,
        fulfilled=completed and not report["demo"] and not metric_contract,
        **({"verified": completed and not report["demo"]} if metric_contract else {}),
        status="demo"
        if completed and report["demo"]
        else ("verified" if metric_contract else "signed")
        if completed
        else "recheck"
        if invalid or runtime.get("reopened")
        else ("awaiting_review" if metric_contract else "awaiting_signoff")
        if count and rows[-1]["state"] in ("ready", "submitted")
        else "active",
    )


def revoke(runtime, keys, reason):
    affected = []
    for key in keys:
        if runtime.get("proofs", {}).pop(key, None):
            affected.append(key)
            runtime.setdefault("returns", {})[key] = reason
    if affected:
        runtime["reopened"] = True
    return affected


def submit(db, u, task, body, progress, definition):
    human_note = "仅当前任务执行人可提交交付物。"
    if u["role"] != "fde" or u["id"] != task["owner"]:
        raise HTTPException(403, human_note)
    if task["state"] not in ("ready", "returned") or not body:
        raise HTTPException(
            409, task["blocker"] or "当前任务暂不可提交，请核对交付物或撤回已有凭据。"
        )
    proof = body.model_dump(exclude={"basis"})
    dsl.check_submission(task, body.checks)
    if task["evidence"] not in ("any", body.kind):
        raise HTTPException(422, "交付物来源与冻结任务不一致。")
    if task["kind"] == "signoff":
        if (
            body.kind != "document"
            or body.signer != definition["signatory"]
            or not body.received
            or not definition["end"] < body.received <= today()
            or any(
                t["claim"] and t["claim"]["proof"]["reference"] == body.reference
                for t in progress["tasks"]
            )
        ):
            raise HTTPException(
                422, "请登记本版专属的客户签收凭据、约定代表与期末后的实际签收日期。"
            )
        try:
            date.fromisoformat(body.received)
        except ValueError as exc:
            raise HTTPException(422, "签收日期无效。") from exc
    elif body.signer or body.received:
        raise HTTPException(422, "仅签收任务可登记客户代表。")
    # Keep only server-verified counts for the independent reviewer. Raw debug
    # outputs remain private to the author and never enter the delivery log.
    assessment: dict = {}
    source = resolve(db, u, proof, definition, task, assessment=assessment)
    if body.basis is not None and source != body.basis:
        raise HTTPException(409, "选中的交付依据已换版，请重新选择并核实。")
    return dict(
        actor=u["id"],
        proof=proof,
        source=source,
        measurement=stamp(progress["report"]) if task["kind"] != "work" else None,
        **({"assessment": assessment} if assessment else {}),
    )
