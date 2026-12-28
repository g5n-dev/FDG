"""Date repair is independent from booking policy replay and never edits raw conversations."""

from fdg import date_acceptance, date_rules
from tests.test_delivery_contracts import API, post
from tests.test_delivery_contracts import team as team
from tests.test_optimization import URL, ok, start


def test_specialized_dates_replay_approve_revoke(team):
    app, c, ap = team
    run = start(c, sample_ids=["MC-01"], objective="dialogue.date")
    path = API + "/dates/" + run["id"]
    assert ok(c.get(path))["status"] == "handoff"
    submit = dict(action="submit", note="按用户本轮话语继承")
    first = post(c, path, revision=0, version="rev-a", **submit)
    assert first["status"] == "handoff" and not first.get("gate")
    assert first["report"]["fixed"] == 2 and first["report"]["total"] == 6
    assert first["report"]["regressed"] == first["report"]["unknown"] == 0
    reviewed = post(
        c, path, revision=1, version="rev-b", acceptance="date-boundaries@1", **submit
    )
    assert reviewed["status"] == "pending" and reviewed["valid"]
    assert "checks" not in ok(ap.get(path))["report"]
    post(c, path, 403, revision=2, action="accept", note="禁止自审")
    closed = post(ap, path, revision=2, action="accept", note="核对修订及原检查点")
    assert closed["status"] == "accepted" and closed["gate"]["passed"]
    assert closed["gate"]["revision"] == date_acceptance.REVISION
    assert closed["gate"]["total"] >= 10 and "answers" not in closed["gate"]
    assert ok(c.get(URL + "/" + run["id"])) == run
    with app.state.connect(write=True) as db:
        assert not db.execute("SELECT count(*) FROM opt_gates").fetchone()[0]
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    assert not ok(c.get(path))["valid"]
    withdrawn = post(c, path, revision=3, action="withdraw", note="样本换版")
    assert withdrawn["status"] == "withdrawn"
    post(c, path, 409, revision=4, version="rev-c", **submit)


def test_date_inheritance_keeps_unknowns_and_only_uses_past_turns():
    def state(*texts, **kw):
        return date_rules.replay(
            [dict(turn=i, role="user", text=x) for i, x in enumerate(texts, 1)], **kw
        )

    assert state("周二23:50", "推迟三十分钟", "改为周六") == {
        1: ("周二", "23:50"),
        2: ("周三", "00:20"),
        3: ("周六", "00:20"),
    }
    assert state("明天九点", anchor="2023-03-01T09:00:00+08:00")[1] == (None, None)
    assert state("明天九点", anchor="2023-03-01T23:00:00Z", zone="Asia/Shanghai")[
        1
    ] == ("2023-03-03", "09:00")
    assert state("2024-12-31下午两点", "顺延一天")[2] == ("2025-01-01", "14:00")
    assert state("周三下午两点", "周六或周日")[2] == (None, None)
    assert date_acceptance.assess()["passed"]


def test_dates_do_not_guess_unsupported_or_refused_times():
    def replay(*turns):
        return date_rules.replay(
            [dict(role="user", turn=i, text=text) for i, text in enumerate(turns)],
            "2025-01-01T08:00:00Z",
            "Asia/Shanghai",
        )[len(turns) - 1]

    assert replay("周一下午两点，改成周三") == ("周三", "14:00")
    assert replay("周二上午9点，改成下午三点") == ("周二", "15:00")
    assert replay("周二9点", "不是周三，是周四") == ("周四", "09:00")
    assert replay("明天9点", "后天下午") == ("2025-01-03", None)
    for x in (
        "周三不行",
        "明天？",
        "后天25:20",
        "今天123:45",
        "今晚九点一刻",
        "不确定",
        "顺延半小时",
        "改天",
        "周三或周四",
        "大后天",
        "改成晚上25点",
    ):
        assert replay("周三9点", x) == (None, None), x


def test_date_approval_reopens_once_after_reviewer_changes(team):
    from fdg import delivery
    from tests.test_delivery_work import items

    app, c, ap = team
    run = start(c, sample_ids=["MC-01"], objective="dialogue.date")
    path = API + "/dates/" + run["id"]
    post(
        c,
        path,
        revision=0,
        version="r1",
        action="submit",
        note="核对独立验收",
        acceptance="date-boundaries@1",
    )
    accepted = post(ap, path, revision=1, action="accept", note="独立通过")
    assert items(c, "date")[0]["status"] == "resolved"
    with app.state.connect(write=True) as db:
        delivery.reconcile(db)
        db.execute(
            "DELETE FROM memberships WHERE user_id=? AND tenant='jc'",
            (accepted["reviewer"],),
        )
        delivery.reconcile(db)
        delivery.reconcile(db)
    stale = ok(c.get(path))
    assert stale["revision"] == 3 and stale["status"] == "stale"
    assert [e["action"] for e in stale["events"]].count("invalidate") == 1
    assert items(c, "date")[0]["status"] == "open"
    assert (
        post(
            c,
            path,
            revision=3,
            version="r2",
            action="submit",
            note="重新送验",
            acceptance="date-boundaries@1",
        )["status"]
        == "pending"
    )
