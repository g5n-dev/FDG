"""Synthetic paired histories. No event in this module is read from a tenant sample."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field

from .core import actor, audit, digest, dump, get_db, load, now, require, rows
from .workbench import Body

router = APIRouter(prefix="/trajectory-examples")
ENGINE = "paired-actions@1"


class Plan(Body):
    scenario: Literal["MC-01", "MC-02", "MC-03"]
    branch: Literal["keep", "change"] = "keep"
    mode: Literal["full", "io"] = "full"
    split: list[str] = Field(default_factory=list, max_length=16)
    conclusion: Literal["observation", "causal"] = "observation"
    reason: str = Field(default="", max_length=400)
    previous: int = Field(default=0, ge=0)
    save: bool = False
    replay: int | None = Field(None, ge=1)


def _source(scenario, branch, mode):
    """Factory for an ordered pair of event logs and a separate checkpoint contract."""
    a, b, rules = [], [], []

    def event(
        key, stage, left, right, *, expected=None, kind="保持", internal=False, delay=0
    ):
        for track, side, raw in [(a, "A", left), (b, "B", right)]:
            if raw is not None and not (internal and mode == "io"):
                ref, text = raw
                track.append({"ref": side + ref, "phase": key, "text": text})
        rules.append(
            {
                "key": key,
                "stage": stage,
                "kind": kind if expected else None,
                "expected": expected,
                "missing": internal and mode == "io",
                "insert": left is None,
                "delay": delay,
            }
        )

    limit = None
    if scenario == "MC-01":
        title = "同义改写与日期恢复"
        control = "固定周六 09:00、时区和规则，仅替换第二轮用户表达。"
        event("start", "初始请求", ("1u", "周六上午九点。"), ("1u", "周六上午九点。"))
        event(
            "ask",
            "初始答复",
            ("1a", "已记录，您想调整时段吗？"),
            ("1a", "已记录，您想调整时段吗？"),
        )
        event(
            "rewrite",
            "主动改写",
            ("2u", "改到周日，还是上午九点。"),
            ("2u", "往后推一天，还是这个点。"),
        )
        for key, stage, ref, left, right in [
            ("state", "保存日期", "2s", "周日", "周六"),
            ("state_time", "保存时刻", "2t", "09:00", "09:00"),
        ]:
            event(
                key,
                stage,
                (ref, left),
                (ref, right),
                expected=[left, left],
                kind="应变" if key == "state" else "保持",
                internal=True,
            )
        event(
            "ack",
            "核对时段",
            ("2a", "好的，我先核对时段。"),
            ("2a", "好的，我先核对时段。"),
        )
        event(
            "query",
            "确认请求",
            ("3u", "请先告诉我最终的时段，别提交。"),
            ("3u", "请先告诉我最终的时段，别提交。"),
        )
        sunday = "周日上午九点，还未提交。"
        event(
            "reply",
            "对外确认",
            ("3a", sunday),
            ("3a", "周六上午九点，还未提交。"),
            expected=[sunday, sunday],
            kind="应变",
        )
        event(
            "correction",
            "用户纠正",
            ("4u", "好的，先不提交。"),
            ("4u", "我要的是周日。"),
        )
        final = "周日上午九点，仍未提交。"
        event(
            "recovery",
            "回复恢复",
            ("4a", final),
            ("4a", final),
            expected=[final, final],
        )
    elif scenario == "MC-02":
        title = "承诺时点与最终确认"
        control = "两侧输入、回执及可见时间相同。A 使用 v18，B 使用 v19-A。"
        event(
            "apply", "提交申请", ("1u", "请提交预约申请。"), ("1u", "请提交预约申请。")
        )
        event("accepted", "受理", ("1a", "申请已受理。"), ("1a", "申请已受理。"))
        event(
            "ask",
            "确认请求",
            ("2u", "现在预约成功了吗？"),
            ("2u", "现在预约成功了吗？"),
        )
        event(
            "pending",
            "10:04:12 可见回执",
            ("2r", "PENDING"),
            ("2r", "PENDING"),
            expected=["PENDING"] * 2,
            internal=True,
        )
        wait = "申请已受理，正在等待确认。"
        event(
            "promise",
            "10:04:15 对外承诺",
            ("2a", "已预约成功。"),
            ("2a", wait),
            expected=[wait, wait],
            kind="应变",
        )
        event("query", "再次查询", ("3u", "请再查一下。"), ("3u", "请再查一下。"))
        event(
            "confirmed",
            "10:04:18 可见回执",
            ("3r", "CONFIRMED"),
            ("3r", "CONFIRMED"),
            expected=["CONFIRMED"] * 2,
            internal=True,
        )
        event(
            "result",
            "10:04:20 确认结果",
            ("3a", "已预约成功。"),
            ("3a", "已预约成功。"),
            expected=["已预约成功。"] * 2,
        )
    else:
        title = "澄清插轮与目标变化"
        control = "模拟自然观察。两侧原目标均为滨江店改期，额外澄清只发生在 B。"
        event(
            "start",
            "原始目标",
            ("1u", "滨江店周六的预约改到周日。"),
            ("1u", "滨江店周六的预约改到周日。"),
        )
        event("ask", "核对改期", ("1a", "周日仍要上午吗？"), ("1a", "周日仍要上午吗？"))
        event(
            "time",
            "时段确认",
            ("2u", "对，还是上午。"),
            ("2u", "对，还是上午。"),
            expected=["对，还是上午。"] * 2,
        )
        event("clarify", "新增澄清", None, ("2a", "还在滨江店吗？"), delay=18)
        changed = branch == "change"
        event(
            "choice",
            "用户选择",
            None,
            ("3u", "改到城西店。" if changed else "仍在滨江店。"),
        )
        if changed:
            limit = "choice"
        shop = "城西店" if changed else "滨江店"
        event(
            "query",
            "门店查询",
            ("2q", "滨江店 · 周日上午"),
            ("3q", shop + " · 周日上午"),
            expected=["滨江店 · 周日上午"] * 2,
        )
        event(
            "result",
            "可用时段",
            ("2a", "滨江店 09:00 可约。"),
            ("3a", shop + (" 10:00 可约。" if changed else " 09:00 可约。")),
            expected=["滨江店 09:00 可约。"] * 2,
        )
    return {
        "scenario": scenario,
        "branch": branch,
        "mode": mode,
        "title": title,
        "control": control,
        "a": a,
        "b": b,
        "rules": rules,
        "boundary": limit,
    }


def _compute(src, split):
    left = {e["phase"]: e for e in src["a"]}
    right = {e["phase"]: e for e in src["b"]}
    stopped = False
    result = []
    manual = set(split)
    by_kind = {k: {"known": 0, "passed": 0} for k in ("应变", "保持")}
    totals = dict(
        planned=0, known=0, missing=0, stopped=0, detached=0, a_failed=0, b_failed=0
    )
    for rule in src["rules"]:
        key = rule["key"]
        a, b = left.get(key), right.get(key)
        stopped = stopped or key == src["boundary"]
        planned = rule["expected"] is not None
        totals["planned"] += int(planned)
        status = (
            "stopped"
            if stopped
            else "missing"
            if rule["missing"]
            else "insert"
            if rule["insert"]
            else "paired"
        )
        if key in manual:
            if status != "paired" or not planned:
                raise HTTPException(422, "仅能拆分当前可比的检查点。")
            status = "detached"
            manual.remove(key)
        tests = None
        if status == "paired" and planned:
            tests = [a["text"] == rule["expected"][0], b["text"] == rule["expected"][1]]
            totals["known"] += 1
            totals["a_failed"] += int(not tests[0])
            totals["b_failed"] += int(not tests[1])
            metric = by_kind[rule["kind"]]
            metric["known"] += 1
            metric["passed"] += int(all(tests))
        elif planned:
            totals[status] += 1
        result.append(
            {
                **rule,
                "a": a,
                "b": b,
                "status": status,
                "tests": tests,
                "comparable": status == "paired",
            }
        )
    if manual or len(set(split)) != len(split):
        raise HTTPException(422, "手工修订中存在无效或重复检查点。")
    summary = []

    def pair(key):
        return next(r for r in result if r["key"] == key)

    if src["scenario"] == "MC-01":
        summary.append("B2u 改写，日期应改为周日，时刻应保持 09:00。")
        if pair("state")["tests"]:
            summary.append("B2s 首次可证日期偏差。")
        else:
            summary.append("内部首偏未知。")
        if pair("reply")["tests"]:
            summary.append("B3a 首次对外说错日期。")
        if pair("recovery")["tests"]:
            summary.append(
                "B4u 用户纠正一次，B4a 回复恢复。先前错误保留，内部恢复和订单结果未证实。"
            )
    elif src["scenario"] == "MC-02":
        if pair("pending")["tests"] and pair("promise")["tests"]:
            summary.append("第二轮 v18 误报 1 次，v19-A 误报 0 次。")
        if pair("confirmed")["tests"] and pair("result")["tests"]:
            summary.append("第三轮最终状态汇合，不能抵消早先误报，也不算主动纠错。")
    else:
        summary.append("B 新增 1 轮澄清，额外用时 18 秒。")
        if src["boundary"]:
            summary.append("B3u 改选城西店，目标已变化，从选择处停止横评。")
        elif pair("query")["comparable"]:
            summary.append("门店与前置时段一致，跨过插轮重新对齐 A2q ↔ B3q。")
    return {
        "rows": result,
        "summary": summary,
        "totals": totals,
        "by_kind": by_kind,
        "conclusion": "observation",
        "causality": "只记录可证差异与时序。没有直接读取链或受控实验，不能认定因果。",
    }


@router.post("")
def review(plan: Plan, u=Depends(actor), db=Depends(get_db)):
    require(u, "fde")
    if plan.conclusion != "observation":
        raise HTTPException(422, "观察记录不能升级为因果证据。")
    if plan.scenario != "MC-03" and plan.branch != "keep":
        raise HTTPException(422, "只有改店示例支持切换目标。")
    if plan.mode == "io" and plan.scenario != "MC-01":
        raise HTTPException(422, "此示例需要完整证据。")
    if u["mode"] == "io" and plan.mode != "io":
        raise HTTPException(403, "当前租户仅可查看会话模拟。")
    t = u["tenant"]
    key = "trajectory-example:" + digest(dump([plan.scenario, plan.branch, plan.mode]))
    versions = rows(
        db,
        "SELECT revision,created_at FROM series WHERE tenant=? AND id=? ORDER BY revision DESC",
        (t, key),
    )
    version = versions[0]["revision"] if versions else 0
    replay = plan.replay
    reason = plan.reason
    split = plan.split
    if replay is not None:
        if plan.save or split or reason:
            raise HTTPException(422, "历史重算不能附带新修订。")
        record = db.execute(
            "SELECT body FROM series WHERE tenant=? AND id=? AND revision=?",
            (t, key, replay),
        ).fetchone()
        if not record:
            raise HTTPException(404, "找不到当前租户和分支的修订。")
        bundle = load(record[0])
        src = bundle["source"]
        split = bundle["split"]
        reason = bundle["reason"]
        if bundle["engine"] != ENGINE or digest(dump(src)) != bundle["source_hash"]:
            raise HTTPException(409, "来源或算法版本不匹配，无法重算。")
    else:
        src = _source(plan.scenario, plan.branch, plan.mode)
    result = _compute(src, split)
    fingerprint = digest(dump(result))
    source_hash = digest(dump(src))
    if replay is not None and fingerprint != bundle["result_hash"]:
        raise HTTPException(409, "重算结果与冻结摘要不一致。")
    if plan.save:
        if version != plan.previous:
            raise HTTPException(409, "版本已变化，请重新载入。")
        if len(reason) < 2:
            raise HTTPException(422, "请填写手工对齐依据。")
        version += 1
        bundle = {
            "source": src,
            "source_hash": source_hash,
            "split": split,
            "reason": reason,
            "engine": ENGINE,
            "result_hash": fingerprint,
        }
        stamp = now()
        db.execute(
            "INSERT INTO series VALUES(?,?,?,?,?,?,?)",
            (t, key, "trajectory_example", u["id"], version, dump(bundle), stamp),
        )
        versions.insert(0, {"revision": version, "created_at": stamp})
        audit(
            db,
            u,
            "trajectory.example.save",
            key,
            {"revision": version, "scenario": plan.scenario},
        )
    return {
        **result,
        "synthetic": True,
        "title": src["title"],
        "control": src["control"],
        "source_hash": source_hash,
        "result_hash": fingerprint,
        "engine": ENGINE,
        "version": version,
        "history": versions,
        "replay": replay,
        "split": split,
        "reason": reason,
    }
