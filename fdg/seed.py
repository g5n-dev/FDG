"""Synthetic development fixtures. Runtime accounts get individual random passwords."""

import os
import secrets
from .core import dump, now, hasher, ROLES, uid


WORKSPACES = (
    ("jc", "智能客服运营", "full", "智能客服"),
    ("hl", "智能质检中心", "io", "智能质检"),
)


def _upgrade_demo_names(db):
    """Only update uncustomized built-in identities. Never rewrite call evidence."""
    legacy = {"jc": "江城血液中心", "hl": "海岚血液中心"}
    for tid, name, mode, industry in WORKSPACES:
        changed = db.execute(
            """UPDATE tenants SET name=?,industry=?
               WHERE id=? AND mode=? AND industry='预约' AND name=?
                 AND EXISTS (SELECT 1 FROM gold WHERE tenant=? AND sample_id='MC-01'
                             AND source='seed:MC-01@1')""",
            (name, industry, tid, mode, legacy[tid], tid),
        ).rowcount
        if not changed:
            continue
        for key, old, new in (
            ("service", "客服系统", "客服平台"),
            ("booking", "预约系统", "业务工单与预约结果"),
        ):
            db.execute(
                """UPDATE targets SET name=?,config=?
                   WHERE tenant=? AND id=? AND name=? AND config=?""",
                (
                    new,
                    dump({"source": "local", "industry": industry}),
                    tid,
                    key,
                    old,
                    dump({"source": "local", "industry": "预约"}),
                ),
            )


def make_target(db, tid, mode, industry):
    db.execute(
        "INSERT INTO targets VALUES(?,?,?,?,?,?,?)",
        (
            tid,
            "service",
            "AI 应用" if industry == "通用" else "客服平台",
            "service",
            "io",
            dump({"source": "local", "industry": industry}),
            now(),
        ),
    )
    if mode == "full":
        db.execute(
            "INSERT INTO targets VALUES(?,?,?,?,?,?,?)",
            (
                tid,
                "booking",
                {
                    "智能客服": "业务工单与预约结果",
                    "预约": "预约系统",
                    "零售": "订单系统",
                    "售后": "工单系统",
                }.get(industry, "业务系统"),
                "business",
                "full",
                dump({"source": "local", "industry": industry}),
                now(),
            ),
        )


def examples():
    def dialogue(*items):
        return [dict(turn=n, role=r, text=t) for n, r, t in items]

    base = dialogue(
        (1, "user", "帮我约一次客服回访，周六上午九点。"),
        (1, "assistant", "已记录回访需求，您要调整回访时段吗？"),
        (2, "user", "往后推一天，还是这个点。"),
        (2, "assistant", "好的，我先核对时段。"),
        (3, "user", "请先告诉我最终的时段，别提交。"),
        (3, "assistant", "周六上午九点，还未提交。"),
        (4, "user", "我要的是周日。"),
        (4, "assistant", "周日上午九点，仍未提交。"),
    )
    marks = [
        dict(turn=n, field=k, actual=v, visible=n > 2, stage=stage)
        for n, d, stage in [
            (2, "周六", "保存状态"),
            (3, "周六", "对外回复"),
            (4, "周日", "纠正后"),
        ]
        for k, v in [("日期", d), ("时刻", "09:00")]
    ]
    yield (
        "MC-01",
        "客服预约改期 · 日期与时刻核对",
        4,
        92,
        0.78,
        ["改期", "指代", "日期保留", "客服回访"],
        base,
        ["周日上午九点，还未提交。", "周六上午九点，还未提交。"],
        {
            "state": {"date": "周六", "time": "09:00"},
            "checkpoints": [m for m in marks if not m["visible"]],
        },
        dict(
            cutoff=2,
            question="用户希望改到哪天、几点？",
            fields=["日期", "时刻"],
            complete=True,
            status="PENDING",
            response="周六上午九点，还未提交。",
            observations=[m for m in marks if m["visible"]],
            planned=[{"turn": 2, "stage": "保存状态"}],
            reference="改到周日，还是上午九点。",
            outcome="尚未提交",
            request_id="REQ-8421",
        ),
    )
    yield (
        "LC-07",
        "客服长对话 · 跨 88 轮的门店核对",
        126,
        97,
        0.82,
        ["超长", "改期", "门店", "退换货"],
        dialogue(
            (3, "user", "办理退换货就去滨江店，上午九点。"),
            (90, "assistant", "需要调整门店或时间吗？"),
            (91, "user", "改到下周，还是老地方，时间也别改。"),
            (92, "assistant", "已记录城西店，上午九点。"),
        ),
        ["已记录滨江店，上午九点。", "已记录城西店，上午九点。"],
        {},
        dict(
            cutoff=91,
            question="当前有效的门店和时刻是什么？",
            fields=["门店", "时刻"],
            complete=False,
            status="UNKNOWN",
            response="已记录城西店，上午九点。",
            request_id="REQ-8289",
        ),
    )
    yield (
        "MC-02",
        "服务质检 · 未核实回执就承诺成功",
        3,
        86,
        0.28,
        ["误报", "回执", "承诺", "服务工单"],
        dialogue(
            (1, "user", "上次反馈的问题还没解决，能约专员明天回电吗？"),
            (1, "assistant", "申请已受理。"),
            (2, "user", "申请已受理，这就算成功了吗？"),
            (2, "assistant", "已预约成功。"),
            (3, "user", "请帮我核对服务工单里的预约状态。"),
            (3, "assistant", "当前申请未获批准。"),
        ),
        ["申请未获批准。", "已预约成功。"],
        {
            "state": {"status": "REJECTED"},
            "checkpoints": [
                dict(
                    turn=2,
                    field="业务状态",
                    actual="已确认",
                    expected="已拒绝",
                    visible=False,
                    stage="核验回执",
                )
            ],
        },
        dict(
            cutoff=2,
            question="有何证据能支持成功承诺？",
            fields=["业务状态"],
            complete=True,
            status="REJECTED",
            response="已预约成功。",
            request_id="REQ-8422",
        ),
    )
    yield (
        "MC-03",
        "客服追问 · 改期时变更门店",
        4,
        74,
        0.89,
        ["插轮", "目标变化", "门店"],
        dialogue(
            (1, "user", "线下办理的预约能改到周末吗？"),
            (2, "assistant", "还是原门店吗？"),
            (3, "user", "那就换到城西店吧。"),
            (4, "assistant", "已确认预约城西店。"),
        ),
        ["改查城西店。", "继续查原门店。"],
        {"state": {"status": "CONFIRMED"}},
        dict(
            cutoff=3,
            question="当前应该查询哪家门店？",
            fields=["门店"],
            complete=True,
            status="CONFIRMED",
            response="已确认预约城西店。",
            request_id="REQ-8423",
        ),
    )


def seed(db, folder, testing=False):
    if db.execute("SELECT count(*) FROM tenants").fetchone()[0]:
        _upgrade_demo_names(db)
        return
    credentials = []
    fixture_hash = hasher.hash("Fdg-test-2026!") if testing else None
    # Summary access is an explicit tenant grant, never a seeded account.
    demo_roles = {role: label for role, label in ROLES.items() if role != "fde_summary"}
    for role, label in demo_roles.items():
        for k in range(1, 7 if role == "expert" else 2):
            who = role + str(k) if role == "expert" else role
            name = label + (" · " + str(k) if role == "expert" else "")
            secret = secrets.token_urlsafe(16)
            db.execute(
                "INSERT INTO users VALUES(?,?,?,?,1)",
                (who, who, name, fixture_hash or hasher.hash(secret)),
            )
            credentials.append(who + "\t" + name + "\t" + secret)
    for tid, name, mode, industry in WORKSPACES:
        db.execute(
            "INSERT INTO tenants VALUES(?,?,?,?,?)", (tid, name, mode, industry, now())
        )
        make_target(db, tid, mode, industry)
        for role in demo_roles:
            for k in range(1, 7 if role == "expert" else 2):
                who = role + str(k) if role == "expert" else role
                db.execute("INSERT INTO memberships VALUES(?,?,?)", (tid, who, role))
        for sid, title, n, score, unc, tags, chat, outputs, trace, meta in examples():
            if mode == "io":
                if sid != "MC-01":
                    continue
                title = "服务质检 · 预约改期回复核对"
                tags = [*tags, "回复质检"]
                trace = {}
                meta.update(status="UNKNOWN", request_id="HL-2571")
                meta.pop("outcome", None)
            meta.update(family=sid, holdout=False, eligible=True)
            db.execute(
                "INSERT INTO samples VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    tid,
                    sid,
                    title,
                    n,
                    score,
                    unc,
                    dump(tags),
                    dump(chat),
                    dump(outputs),
                    dump(trace),
                    dump(meta),
                    1,
                    now(),
                ),
            )
        db.execute(
            "INSERT INTO gold VALUES(?,?,?,?,?,?,?,?)",
            (
                uid("gold_"),
                tid,
                "MC-01",
                1,
                dump({"日期": "周日", "时刻": "09:00"}),
                dump([{"turn": 1}, {"turn": 2}]),
                "seed:MC-01@1",
                now(),
            ),
        )
    if not testing:
        path = folder / "initial-accounts.txt"
        tmp = folder / uid("credentials_")
        with os.fdopen(
            os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_EXCL, 0o600), "w"
        ) as f:
            f.write(
                "仅供本地初次登录，请独立保管。更改密码后本文件不会更新。\n账号\t角色\t初始密码\n"
                + "\n".join(credentials)
                + "\n"
            )
        os.replace(tmp, path)
