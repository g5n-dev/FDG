"""Local intent commands and template-limited, revocable agent capabilities."""

import re
import secrets

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, ValidationError

from . import replay_engine, replay_store as st
from .core import actor, audit, digest, dump, get_db, load, now, uid
from .voice_replay import make_report

router = APIRouter(prefix=st.BASE + "/assistant")
U, DB = Depends(actor), Depends(get_db)
TOOLS = {
    "replay_list": "列出授权范围内的任务",
    "replay_get": "查看任务状态与聚合指标",
    "replay_report": "读取评测报告",
    "replay_run": "运行模板评测",
    "replay_optimize": "搜索并对照候选",
    "replay_cancel": "停止本委托发起的任务",
}


class Chat(st.Strict):
    text: str = Field(min_length=1, max_length=300)
    template_id: str = Field(default="", max_length=100)
    execute: bool = False
    operation: st.Operation


class Grant(st.Strict):
    name: str = Field(min_length=2, max_length=60)
    template_id: str = Field(min_length=1, max_length=100)
    tools: list[str] = Field(min_length=1, max_length=6)
    hours: int = Field(ge=1, le=168)


def _own(db, u, pid, v, key):
    row = st.get_job(db, u["tenant"], pid, v, key)
    if row["actor"] != u["id"]:
        raise HTTPException(404, st.MISSING)
    return row


@router.get("")
def configuration(project_id: str, version: int, u=U, db=DB):
    st.scope(db, u, project_id, version)
    params = dict(tenant=u["tenant"], p=project_id, v=version, a=u["id"])
    templates = [
        dict(x)
        for x in db.execute(
            f"""SELECT j.id,json_extract(j.doc,'$.name') name,j.status,
      j.created created_at FROM replay_jobs j WHERE j.tenant=:tenant AND j.actor=:a AND j.project=:p
      AND j.ver=:v AND {st.VISIBLE_JOB} ORDER BY j.created DESC LIMIT 100""",
            params,
        )
    ]
    grants = [
        dict(dict(x), tools=load(x["tools"]), revoked=bool(x["revoked"]))
        for x in db.execute(
            """SELECT d.id,d.name,g.template template_id,g.tools,d.expires,d.revoked
        FROM replay_grants g JOIN delegates d ON g.id=d.id
        WHERE g.tenant=:tenant AND g.project=:p AND g.ver=:v AND d.user_id=:a ORDER BY d.created_at DESC""",
            params,
        )
    ]
    return dict(
        templates=templates,
        grants=grants,
        tools=[dict(id=k, label=v) for k, v in TOOLS.items()],
    )


@router.post("/grants")
def grant(project_id: str, version: int, body: Grant, u=U, db=DB):
    st.scope(db, u, project_id, version)
    row = _own(db, u, project_id, version, body.template_id)
    if row["status"] not in st.DONE:
        raise HTTPException(409, "请选择已结束的模板任务。")
    if len(set(body.tools)) != len(body.tools) or set(body.tools) - set(TOOLS):
        raise HTTPException(422, "请从工具目录选择，不可重复。")
    ident, key, expires = (
        uid("deleg_"),
        secrets.token_urlsafe(32),
        st.future(body.hours * 3600),
    )
    db.execute(
        "INSERT INTO delegates VALUES(?,?,?,?,?,?,?,0,?)",
        (
            ident,
            u["tenant"],
            u["id"],
            body.name,
            digest(key),
            dump(body.tools),
            expires,
            now(),
        ),
    )
    db.execute(
        "INSERT INTO replay_grants VALUES(?,?,?,?,?,?)",
        (ident, u["tenant"], project_id, version, body.template_id, dump(body.tools)),
    )
    audit(
        db,
        u,
        "voice.replay.grant",
        ident,
        dict(tools=body.tools, template=body.template_id),
    )
    return dict(id=ident, key=key, expires=expires)


@router.post("/grants/{ident}/revoke")
def revoke(project_id: str, version: int, ident: str, u=U, db=DB):
    st.scope(db, u, project_id, version)
    if not db.execute(
        """UPDATE delegates SET revoked=1 WHERE id=? AND tenant=? AND user_id=?
       AND EXISTS(SELECT 1 FROM replay_grants g WHERE g.id=delegates.id AND g.project=? AND g.ver=?)""",
        (ident, u["tenant"], u["id"], project_id, version),
    ).rowcount:
        raise HTTPException(404, "委托不存在。")
    audit(db, u, "voice.replay.revoke", ident, {})
    return {"ok": True}


def _parse(text):
    if re.search(
        "退款给|发起退款|下单|部署|发布|对外发送|转账|删除|生产环境|不要|取消授权|不要执行",
        text,
    ):
        return "help"
    if re.search("停止|取消任务|终止", text):
        return "cancel"
    if re.search("自动优化|优化候选|调优|优化规则", text):
        return "optimize"
    if re.search("查看|查询|看一下|结果如何|进度|怎么样|汇总|结果看板", text):
        return "get"
    if re.search("自动评测|运行评测|跑一|沙盒回放|开始评测|时间质检|意图评测", text):
        return "run"
    if re.search("生成报告|生成评测报告|自动报告|输出报告", text):
        return "report"
    return "help"


@router.post("")
def assistant(project_id: str, version: int, body: Chat, u=U, db=DB):
    st.scope(db, u, project_id, version)
    action = _parse(body.text)

    def reply(answer, task=None, plan=None, confirm=False):
        return dict(
            action=action,
            answer=answer,
            task_id=task,
            plan=plan,
            requires_confirmation=confirm,
        )

    if action == "help":
        return reply(
            "支持查看评测结果、自动评测、自动优化、生成报告和停止任务。不能发布规则或办理外部业务。"
        )
    key = body.template_id
    if not key and action == "get":
        items = configuration(project_id, version, u, db)["templates"]
        if items:
            key = items[0]["id"]
    row = _own(db, u, project_id, version, key) if key else None
    doc = load(row["doc"]) if row else None
    if action in ("get", "cancel", "report"):
        if not doc:
            return reply("请先选择一条已有的任务。")
        if action == "get":
            status = {
                "queued": "排队中",
                "running": "运行中",
                "completed": "已完成",
                "failed": "执行失败",
                "cancelled": "已取消",
            }[doc["status"]]
            text = f"{status}，已评测 {doc['processed']} / {doc['total']} 通。"
            if doc["status"] == "completed":
                text += replay_engine.report(doc)
            return reply(text, key)
        if action == "report" and doc["status"] != "completed":
            return reply("本次评测还没有完整结果。", key)
        if action == "cancel" and doc["status"] in st.DONE:
            return reply("该任务已结束。", key)
        if not body.execute:
            return reply(
                "将停止当前任务。"
                if action == "cancel"
                else "将生成本次任务的聚合报告，不会外发。",
                key,
                confirm=True,
            )
        if action == "report":
            return reply(make_report(db, u, row), key)
        st.cancel(db, u, row)
        return reply("任务已停止。", key)
    if doc and doc["status"] not in st.DONE:
        return reply("请用已结束的任务作模板。", key)
    plan = doc["plan"].copy() if doc else {}
    plan.update(channels=[], auto_optimize=action == "optimize")
    if action == "optimize":
        plan["candidate"] = None
        if "intent" not in plan.get("checks", ["intent", "timing"]):
            plan["checks"].append("intent")
    if "只" in body.text and "时间质检" in body.text and action != "optimize":
        plan.update(checks=["timing"], candidate=None)
    elif "只" in body.text and "意图" in body.text:
        plan.update(checks=["intent"])
    if "报告" in body.text:
        plan["auto_report"] = not bool(re.search("不(生成|出|要).*报告", body.text))
    if "异常通话" in body.text:
        plan["scope"] = "risk"
    if "已标注" in body.text:
        plan["scope"] = "labeled"
    if "待标注" in body.text:
        plan["scope"] = "unlabeled"
    request = st.Start(
        name="助手 · " + ("自动优化与复测" if action == "optimize" else "自动评测"),
        operation=body.operation,
        **plan,
    )
    if not body.execute:
        return reply(
            "将按下列配置冻结当前可见样本，运行沙盒评测。不会外发或发布规则。",
            key or None,
            request.model_dump(exclude={"operation", "confirm_live", "name"}),
            True,
        )
    d = st.create(
        db, u, project_id, version, request, source="assistant", parent=key or None
    )
    return reply(f"已创建任务，冻结 {d['total']} 通。可打开详情查看进度。", d["id"])


def authorize_agent(db, u):
    if not u.get("is_agent"):
        raise HTTPException(403, "需要专用委托。")
    row = db.execute(
        """SELECT * FROM replay_grants WHERE id=? AND tenant=?""",
        (u["delegate_id"], u["tenant"]),
    ).fetchone()
    if not row or set(load(row["tools"])) != set(u["scopes"]):
        raise HTTPException(403, "委托未授权评测。")
    _own(db, u, row["project"], row["ver"], row["template"])
    return dict(
        project_id=row["project"],
        version=row["ver"],
        tools=load(row["tools"]),
        template_id=row["template"],
    )


def invoke_agent(db, u, tool, arguments):
    grant = authorize_agent(db, u)
    if tool not in grant["tools"]:
        raise HTTPException(403, "该工具未获授权。")
    pid, v, key = grant["project_id"], grant["version"], grant["template_id"]
    principal = dict(u, is_agent=False)

    def brief(doc):
        # The user-entered task name, keywords, destinations and transcripts
        # are intentionally excluded from the delegated projection.
        return dict(
            id=doc["id"],
            name="语音评测任务",
            created_at=doc["created_at"],
            status=doc["status"],
            verdict=doc["verdict"],
            total=doc["total"],
            processed=doc["processed"],
        )

    if tool == "replay_list":
        rows = db.execute(
            f"""SELECT doc FROM replay_jobs j WHERE tenant=:tenant AND project=:p AND ver=:v AND actor=:a
            AND (id=:key OR (json_extract(doc,'$.delegate_id')=:d AND json_extract(doc,'$.parent_id')=:key))
            AND {st.VISIBLE_JOB} ORDER BY created DESC LIMIT 100""",
            dict(
                tenant=u["tenant"], p=pid, v=v, a=u["id"], key=key, d=u["delegate_id"]
            ),
        )
        return dict(items=[brief(load(r[0])) for r in rows])
    if tool in ("replay_run", "replay_optimize"):
        if arguments.get("template_id") != key:
            raise HTTPException(403, "超出模板授权。")
        row = _own(db, u, pid, v, key)
        try:
            action = st.Action(operation=arguments["operation"])
        except (KeyError, ValidationError):
            raise HTTPException(422, "请提供操作编号。") from None
        doc = st.restart(
            db,
            principal,
            row,
            action,
            source="agent",
            optimize=tool == "replay_optimize",
            delegate_id=u["delegate_id"],
        )
        return brief(doc)
    row = _own(db, u, pid, v, arguments.get("id", ""))
    doc = load(row["doc"])
    child = doc.get("delegate_id") == u["delegate_id"] and doc["parent_id"] == key
    if not child and doc["id"] != key:
        raise HTTPException(404, st.MISSING)
    if tool == "replay_cancel":
        if not child:
            raise HTTPException(403, "不可停止原模板。")
        return brief(st.cancel(db, principal, row))
    result = brief(doc)
    if doc["status"] == "completed":
        result["summary"] = doc["summary"]
        if tool == "replay_report":
            result["report"] = replay_engine.report(doc)
    return result
