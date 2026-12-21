"""Cross-stage acceptance of the durable queue, frozen tree and privacy boundary."""

from types import SimpleNamespace

import pytest

from fdg import replay_engine as engine, replay_sandbox
from tests.support import client_for, fresh_app
from tests.test_voice_cycles import project, cycles, call, ok
from tests.test_voice_quality import edit, save, conflict


@pytest.fixture
def suite(monkeypatch):
    monkeypatch.delenv("FDG_REPLAY_CHANNELS_FILE", raising=False)
    app = fresh_app()
    c = client_for(app)
    try:
        contract = project(c)
        base = cycles(contract).removesuffix("/cycles")
        yield SimpleNamespace(
            c=c,
            app=app,
            db=app.state.connect,
            contract=contract,
            base=base,
            url=base + "/replays",
        )
    finally:
        c.close()
        app.state.tmpdir.cleanup()


def run(s, op="operation-001", **kwargs):
    return ok(s.c.post(s.url, json=dict(name="内部回放样本", operation=op, **kwargs)))[
        "id"
    ]


def finish(s, job):
    for _ in range(35):
        if not engine.run_once(s.db):
            break
    result = ok(s.c.get(s.url + "/" + job))["task"]
    assert result["status"] == "completed", result["error"]
    return result


def test_real_qa_ordered_batches_and_kpi(suite):
    s = suite
    qa = ok(s.c.post("/api/voice/projects/demo/qa", json={}))
    s.url = cycles(qa).removesuffix("/cycles") + "/replays"
    cfg = dict(
        checks=["timing", "intent"],
        auto_optimize=True,
        batch_size=3,
        max_risk_rate=60,
        channels=["preview-email"],
    )
    job = run(s, **cfg)
    assert run(s, **cfg) == job
    assert (
        s.c.post(
            s.url, json=dict(name="另一个任务", operation="operation-001")
        ).status_code
        == 409
    )
    assert ok(s.c.get(s.url + "/tree"))["tasks"][0]["id"] == job
    path = s.url + "/" + job
    assert engine.run_once(s.db)
    assert ok(s.c.get(path))["total"] == 0
    d = finish(s, job)
    assert [v["key"] for v in d["steps"]] == [
        "freeze",
        "optimize",
        "timing",
        "intent",
        "score",
        "report",
    ]
    assert all(v["status"] == "completed" for v in d["steps"])
    assert d["processed"] == 8 and d["verdict"] == "fail"
    stats = d["summary"]
    assert (stats["turns"], stats["known"], stats["correct"], stats["risk_calls"]) == (
        9,
        4,
        4,
        5,
    )
    assert stats["risk_rate"] == 62.5 and stats["north_star"]["value"] == 4200
    assert ok(s.c.get(path + "?scope=risk&limit=2"))["total"] == 5
    assert ok(s.c.get(path + "?scope=wrong"))["total"] == 0
    assert engine.deliver_once(s.db)
    assert not engine.deliver_once(s.db)
    assert len(ok(s.c.get(path))["deliveries"]) == 1
    with s.db() as db:
        assert all(
            '"text"' not in m[0]
            for m in db.execute("SELECT output FROM replay_members WHERE job=?", (job,))
        )
    board = ok(s.c.post(path + "/share", json=dict(days=2, include_breakdown=False)))
    url = s.url + "/shared/" + board["id"]
    shared = ok(s.c.get(url))
    assert "issues" not in shared["summary"]
    assert all(
        k not in str(shared)
        for k in [job, "内部回放样本", "preview-email", '"text"', "suggested_rules"]
    )
    other = client_for(s.app, tenant="hl")
    try:
        assert other.get(url).status_code == 404
    finally:
        other.close()
    ok(s.c.post(path + "/unshare", json={}))
    assert s.c.get(url).status_code == 404


def test_pinned_turns_and_ordered_search(suite):
    s = suite
    first = call(s.c, s.contract, "DEMO-input")
    second = call(s.c, s.contract, "DEMO-reply")
    label = edit(s.c, second)
    label["segments"][0]["text"] = "第一次复核"
    save(s.c, second, label)
    job = run(s, checks=["intent"], auto_report=False)
    path = s.url + "/" + job
    label = edit(s.c, second)
    label["segments"][0]["text"] = "第二次复核"
    save(s.c, second, label)
    d = finish(s, job)
    assert d["stale"] and not d["report"] and d["verdict"] == "unknown"
    assert "标注量不足" in ok(s.c.post(path + "/report", json={}))["report"]
    assert ok(s.c.get(path + "?scope=unknown"))["total"] == 2
    tree = path + "/tree"
    ordered = first["id"] + "," + second["id"]
    data = ok(s.c.get(tree, params={"q": "demo-REPLY", "calls": ordered}))
    assert data["total"] == 1 and data["items"][0]["id"] == second["id"]
    a, b = data["selected"]
    assert a["id"] == first["id"] and a["turns"][0]["reply"] == "已送达前台"
    assert b["revision"] == 1 and b["turns"][0]["text"] == "第一次复核"
    assert s.c.get(tree, params={"calls": ordered + ",foreign"}).status_code == 404
    assert (
        s.c.get(tree, params={"calls": ordered + "," + first["id"]}).status_code == 422
    )
    assert s.c.get(tree, params={"calls": "1,2,3,4,5,6,7"}).status_code == 422
    with s.db(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.family','private','$.holdout',1)
                   WHERE tenant='jc' AND id=?""",
            (first["sample_id"],),
        )
    assert s.c.get(tree).status_code == 404
    assert s.c.get(path).status_code == 404
    assert not ok(s.c.get(s.url + "/tree"))["tasks"]


def test_optimization_inherits_candidate_and_does_not_publish(suite):
    s = suite
    conflict(s.c, s.contract, "case-01", "报修进度", "进度查询")
    call(s.c, s.contract, "case-02")
    active = ok(s.c.get(s.base + "/intents"))
    candidate = list(active["rules"])
    candidate[4], candidate[5] = candidate[5], candidate[4]
    job = run(s, checks=["intent"], candidate=candidate, channels=["preview-feishu"])
    path = s.url + "/" + job
    op = dict(operation="branch-one")
    assert s.c.post(path + "/optimize", json=op).status_code == 409
    d = finish(s, job)
    assert d["summary"]["regressed"] == 1 and d["verdict"] == "fail"
    assert ok(s.c.get(path + "/tree"))["changes"][0]["effect"] == "regressed"
    child = ok(s.c.post(path + "/optimize", json=op))
    assert child["parent_id"] == job and child["baseline_source"] == "parent_candidate"
    assert child["plan"]["channels"] == [] and child["plan"]["auto_optimize"]
    assert ok(s.c.post(path + "/optimize", json=op))["id"] == child["id"]
    fixed = finish(s, child["id"])
    assert fixed["summary"]["fixed"] == 1 and fixed["summary"]["regressed"] == 0
    assert fixed["verdict"] == "pass"
    again = s.url + "/" + child["id"]
    assert ok(s.c.get(again + "/tree"))["changes"][0]["effect"] == "fixed"
    grandchild = ok(s.c.post(again + "/optimize", json=dict(operation="branch-two")))
    end = finish(s, grandchild["id"])
    assert (
        end["baseline_source"] == "parent_candidate" and end["summary"]["correct"] == 1
    )
    assert "suggested_rules" not in end
    assert ok(s.c.get(s.base + "/intents")) == active
    assert not ok(s.c.get(again))["deliveries"]


def test_cancel_during_sandbox_and_recover_expired_lease(suite, monkeypatch):
    s = suite
    call(s.c, s.contract, "recover")
    job = run(s, checks=["timing"])
    url = s.url + "/" + job
    real = replay_sandbox.run_batch

    def cancel(batch):
        result = real(batch)
        ok(s.c.post(url + "/cancel", json={"operation": "cancel-now"}))
        return result

    monkeypatch.setattr(replay_sandbox, "run_batch", cancel)
    assert engine.run_once(s.db)
    view = ok(s.c.get(url))
    assert not view["items"] and view["task"]["status"] == "cancelled"
    monkeypatch.setattr(replay_sandbox, "run_batch", real)
    retry = ok(s.c.post(url + "/retry", json={"operation": "retry-now"}))
    assert retry["parent_id"] == job
    assert engine._claim(s.db)
    assert not engine.run_once(s.db)
    with s.db(write=True) as db:
        db.execute(
            "UPDATE replay_jobs SET until_time='2001' WHERE id=?", (retry["id"],)
        )
    assert finish(s, retry["id"])["verdict"] == "pass"


def test_sandbox_rejection_is_terminal_no_unsandboxed_fallback(suite, monkeypatch):
    s = suite
    call(s.c, s.contract, "sandbox")
    job = run(s)

    def reject(batch):
        raise replay_sandbox.SandboxError(replay_sandbox.UNAVAILABLE)

    monkeypatch.setattr(replay_sandbox, "run_batch", reject)
    assert engine.run_once(s.db)
    assert not engine.run_once(s.db)
    view = ok(s.c.get(s.url + "/" + job))
    assert (
        view["task"]["status"] == "failed"
        and view["task"]["error"] == replay_sandbox.UNAVAILABLE
    )
    assert not view["items"]


@pytest.mark.parametrize(
    "changes",
    [
        {"checks": ["timing"], "auto_optimize": True},
        {"checks": ["intent", "intent"]},
        {"min_labeled": 0},
        {"batch_size": 26},
        {"channels": ["https://example.invalid"]},
        {"auto_report": False, "channels": ["preview-email"]},
        {"scope": "labeled"},
        {"intent": "unseen"},
    ],
)
def test_reject_invalid_or_empty_plans(suite, changes):
    s = suite
    call(s.c, s.contract, "validation")
    assert (
        s.c.post(
            s.url, json=dict(name="验证", operation="validation", **changes)
        ).status_code
        == 422
    )
    assert ok(s.c.get(s.url))["total"] == 0


def test_history_pagination_filter_and_visibility_match_single_task(suite):
    s = suite
    raw = call(s.c, s.contract, "history-first")
    original = run(s, "history-start", scope="unlabeled")
    call(s.c, s.contract, "history-new")
    next_task = run(s, "history-second")
    ok(
        s.c.post(
            s.url + "/" + original + "/cancel", json={"operation": "history-cancel"}
        )
    )
    assert ok(s.c.get(s.url + "?limit=1&offset=2"))["total"] == 2
    assert ok(s.c.get(s.url + "?limit=1&offset=2"))["items"] == []
    before = ok(s.c.get(s.url + "/tree"))["tasks"]
    assert [(r["id"], r["stale"]) for r in before] == [
        (next_task, False),
        (original, True),
    ]
    for i, (job, status) in enumerate([(next_task, "queued"), (original, "cancelled")]):
        page = ok(s.c.get(s.url, params={"status": status, "limit": 1}))
        assert page["total"] == 1 and page["items"] == [before[i]]
        assert page["items"][0] == ok(s.c.get(s.url + "/" + job))["task"]
    save(s.c, raw, edit(s.c, raw))
    assert all(r["stale"] for r in ok(s.c.get(s.url))["items"])
    with s.db(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.family','unseen','$.holdout',1)
                   WHERE tenant='jc' AND id=?""",
            (raw["sample_id"],),
        )
    assert (
        ok(s.c.get(s.url))["total"] == 0 and not ok(s.c.get(s.url + "/tree"))["tasks"]
    )
