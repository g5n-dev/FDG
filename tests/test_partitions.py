"""A change of evaluation partition must not surface old evidence through secondary views."""

import json
import pytest
from fastapi.testclient import TestClient
from fdg.core import digest, dump
from tests.support import client_for, fresh_app


@pytest.fixture
def app():
    a = fresh_app()
    yield a
    a.state.tmpdir.cleanup()


def ok(r):
    assert r.status_code == 200, r.text
    return r.json()


def issue():
    return {"sample_id": "MC-01", "title": "日期不匹配", "reason": "检查第二轮状态"}


def run(c):
    return ok(
        c.post(
            "/api/samples/MC-01/evaluate",
            json={"sample_revision": 1, "gold_version": 1},
        )
    )


def test_partition_change_hides_old_references_and_audits_without_leaking(app):
    c = client_for(app)
    run(c)
    case = ok(c.post("/api/cases", json=issue()))
    ok(
        c.post(
            "/api/agent/invoke",
            json={
                "operation_id": "proposal_1",
                "tool": "surface.propose",
                "arguments": {"sample_id": "MC-01"},
            },
        )
    )
    assert len(ok(c.get("/api/insights"))["gold"]) == 1
    with app.state.connect(write=True) as db:
        db.execute("""INSERT INTO samples SELECT tenant,'shadow',title,turns,score,uncertainty,tags,chat,outputs,trace,
          json_set(meta,'$.holdout',1),revision,created_at FROM samples WHERE tenant='jc' AND id='MC-01'""")
    assert c.get("/api/samples/MC-01").status_code == 404
    assert c.get("/api/samples/shadow").status_code == 404
    assert c.get("/api/samples/nothing").status_code == 404
    assert ok(c.get("/api/cases")) == []
    assert (
        c.post(
            "/api/cases/" + case["id"],
            json={"version": 1, "state": "diagnosis", "note": "尝试读取"},
        ).status_code
        == 404
    )
    assert ok(c.get("/api/delegates"))["surfaces"] == []
    expected = ok(c.get("/api/insights"))
    for k in ("states", "runs", "gold", "feedback"):
        assert expected[k] == []
    board = ok(c.get("/api/dashboard"))
    assert board["cases"] == []
    item = next(x for x in board["portfolio"] if x["id"] == "jc")
    assert (
        item["samples"] == 3
        and item["gold"] == item["evaluations"] == item["open"] == 0
    )
    with app.state.connect() as db:
        rows = db.execute(
            "SELECT detail FROM events WHERE tenant='jc' AND action='access.denied' ORDER BY id"
        ).fetchall()
        partitions = [json.loads(row[0])["partition"] for row in rows]
        assert (
            partitions[0]
            == partitions[1]
            == {
                "family": digest(dump(["jc", "MC-01"])),
                "reason": "holdout_family",
                "scope": "source_family",
                "resolution": "deny",
            }
        )
        assert partitions[2] is None
        assert "shadow" not in str(partitions)
    assert len(ok(client_for(app, tenant="hl").get("/api/insights"))["gold"]) == 1


def test_incomplete_sampling_never_returns_population_estimate(app):
    c = client_for(app)
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.selection','random','$.probability',0.1) WHERE tenant='jc' AND id='MC-01'"""
        )
        db.execute("""INSERT INTO samples SELECT tenant,'badcase',title,turns,score,uncertainty,tags,chat,outputs,trace,
            json_set(json_remove(meta,'$.probability'),'$.selection','targeted','$.family','badcase'),revision,created_at FROM samples WHERE tenant='jc' AND id='MC-01'""")
        db.execute(
            """INSERT INTO gold SELECT 'target-gold',tenant,'badcase',revision,expectation,evidence,source,created_at FROM gold WHERE tenant='jc' AND sample_id='MC-01'"""
        )
    run(c)
    ok(
        c.post(
            "/api/samples/badcase/evaluate",
            json={"sample_revision": 1, "gold_version": 1},
        )
    )
    d = ok(c.get("/api/insights"))
    assert {x["sample_id"] for x in d["runs"]} == {"MC-01", "badcase"}
    assert d["inference"]["scope"] == "observed_only"
    assert (
        d["inference"]["population_rate"] is None
        and "不能推断" in d["inference"]["reason"]
    )


def test_batch_atomicity_export_denial_and_audit(app):
    c = client_for(app)
    grant = ok(
        c.post(
            "/api/delegates",
            json={"name": "受限诊断", "scopes": ["case.create"], "hours": 1},
        )
    )
    bot = TestClient(app, headers={"Authorization": "Bearer " + grant["key"]})
    first = {"operation_id": "batch_first", "tool": "case.create", "arguments": issue()}
    for other, status in [
        (
            {"operation_id": "batch_second", "tool": "sample.export", "arguments": {}},
            403,
        ),
        (
            {
                "operation_id": "batch_second",
                "tool": "case.create",
                "arguments": {**issue(), "tenant": "hl"},
            },
            422,
        ),
        (first, 422),
    ]:
        assert (
            bot.post(
                "/api/agent/batch", json={"operations": [first, other]}
            ).status_code
            == status
        )
        assert ok(c.get("/api/cases")) == []
    with app.state.connect() as db:
        logs = db.execute(
            "SELECT actor,detail FROM events WHERE tenant='jc' AND action='access.denied' AND resource=? ORDER BY id",
            (grant["id"],),
        ).fetchall()
        assert len(logs) == 3 and all(x["actor"] == "fde" for x in logs)
        assert [json.loads(x["detail"])["reason"] for x in logs[:2]] == [
            "unregistered_tool",
            "invalid_arguments_or_state",
        ]
        assert (
            db.execute(
                "SELECT count(*) FROM agent_ops WHERE caller=?", (grant["id"],)
            ).fetchone()[0]
            == 0
        )
    body = {"operations": [first, {**first, "operation_id": "batch_second"}]}
    reply = ok(bot.post("/api/agent/batch", json=body))
    assert ok(bot.post("/api/agent/batch", json=body)) == reply
    assert len(ok(c.get("/api/cases"))) == 2
