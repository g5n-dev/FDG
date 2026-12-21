"""A read retry must honour today's partition without repeating neighbouring writes."""

import json

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        yield app
    finally:
        app.state.tmpdir.cleanup()


def delegate(app, owner):
    reply = owner.post(
        "/api/delegates",
        json={
            "name": "隔离复核",
            "hours": 1,
            "scopes": ["sample.list", "summary.read", "case.create"],
        },
    )
    assert reply.status_code == 200
    grant = reply.json()
    return grant["id"], TestClient(
        app, headers={"Authorization": "Bearer " + grant["key"]}
    )


LIST = {"tool": "sample.list", "operation_id": "retry_list"}
SUMMARY = {"tool": "summary.read", "operation_id": "retry_summary"}
ISSUE = {
    "tool": "case.create",
    "operation_id": "retry_case",
    "arguments": {
        "sample_id": "MC-02",
        "title": "合成复查",
        "reason": "单独核对业务结果",
    },
}


def invoke(bot, op):
    return bot.post("/api/agent/invoke", json=op)


def batch(bot, *ops):
    return bot.post("/api/agent/batch", json={"operations": ops})


def restrict(app, sibling):
    with app.state.connect(write=True) as db:
        changed = db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.family','MC-01','$.holdout',1)
               WHERE tenant='jc' AND id=?""",
            ("LC-07" if sibling else "MC-01",),
        )
        assert changed.rowcount == 1


def ids(data):
    return {row["id"] for row in data["items"]}


@pytest.mark.parametrize("sibling", [False, True])
@pytest.mark.parametrize("single", [False, True])
def test_delegate_read_replay_uses_current_visibility(workspace, sibling, single):
    app = workspace
    with client_for(app) as owner:
        ident, bot = delegate(app, owner)
        with bot:
            before = batch(bot, LIST, SUMMARY)
            assert before.status_code == 200
            items, totals = before.json()["results"]
            assert "MC-01" in ids(items) and totals["samples"] == len(ids(items)) == 4
            restrict(app, sibling)
            fresh = batch(
                bot,
                dict(LIST, operation_id="fresh_list"),
                dict(SUMMARY, operation_id="fresh_summary"),
            )
            assert fresh.status_code == 200
            current, stats = fresh.json()["results"]
            assert "MC-01" not in ids(current)
            assert stats["samples"] == len(ids(current)) == (2 if sibling else 3)
            if single:
                retries = [invoke(bot, op) for op in (LIST, SUMMARY)]
                assert [r.status_code for r in retries] == [200, 200]
                results = [r.json() for r in retries]
            else:
                retry = batch(bot, LIST, SUMMARY)
                assert retry.status_code == 200
                results = retry.json()["results"]
            assert results == [current, stats]
            assert invoke(bot, dict(LIST, tool="summary.read")).status_code == 409
            assert owner.delete("/api/delegates/" + ident).status_code == 200
            assert batch(bot, LIST, SUMMARY).status_code == 401
            assert invoke(bot, LIST).status_code == 401


def test_mixed_replay_rechecks_reads_but_preserves_writes_and_preflight(workspace):
    app = workspace
    with client_for(app) as owner:
        _, bot = delegate(app, owner)
        with bot:
            original = batch(bot, ISSUE, LIST, SUMMARY)
            assert original.status_code == 200
            receipt, items, totals = original.json()["results"]
            assert "MC-01" in ids(items) and totals["open"] == 1
            restrict(app, False)
            retry = batch(bot, ISSUE, LIST, SUMMARY)
            assert retry.status_code == 200
            same, items, totals = retry.json()["results"]
            assert same == receipt
            assert "MC-01" not in ids(items)
            assert totals["open"] == 1 and totals["samples"] == 3
            # A read id still cannot be recycled for another payload.
            other = dict(ISSUE, operation_id="another_case")
            conflict = batch(
                bot, other, dict(SUMMARY, operation_id=LIST["operation_id"])
            )
            assert conflict.status_code == 409
            assert len(owner.get("/api/cases").json()) == 1
            with app.state.connect() as db:
                assert db.execute("SELECT count(*) FROM agent_ops").fetchone()[0] == 3
                assert db.execute("SELECT count(*) FROM cases").fetchone()[0] == 1


def test_identical_read_keys_on_two_tenants_do_not_share_scope(workspace):
    app = workspace
    with client_for(app) as owner, client_for(app, tenant="hl") as other:
        _, first = delegate(app, owner)
        _, second = delegate(app, other)
        with first, second:
            initial = batch(first, LIST, SUMMARY).json()["results"]
            separate = batch(second, LIST, SUMMARY).json()["results"]
            assert "MC-01" in ids(initial[0]) and "MC-01" in ids(separate[0])
            restrict(app, False)
            assert batch(second, LIST, SUMMARY).json()["results"] == separate
            assert "MC-01" not in ids(batch(first, LIST, SUMMARY).json()["results"][0])


def test_pre_upgrade_read_receipts_cannot_restore_hidden_data(workspace):
    app = workspace
    with client_for(app) as owner:
        ident, bot = delegate(app, owner)
        with bot:
            original = batch(bot, LIST, SUMMARY).json()["results"]
            assert "MC-01" in ids(original[0])
            with app.state.connect(write=True) as db:
                for op, snapshot in zip((LIST, SUMMARY), original):
                    key = (ident, op["operation_id"])
                    cached = db.execute(
                        "SELECT result FROM agent_ops WHERE tenant='jc' AND caller=? AND op=?",
                        key,
                    ).fetchone()[0]
                    assert "MC-01" not in cached and "samples" not in cached
                    # Earlier versions saved the entire response under the same key.
                    db.execute(
                        "UPDATE agent_ops SET result=? WHERE tenant='jc' AND caller=? AND op=?",
                        (json.dumps(snapshot), *key),
                    )
            restrict(app, True)
            retry = batch(bot, LIST, SUMMARY)
            assert retry.status_code == 200
            items, totals = retry.json()["results"]
            assert ids(items) == {"MC-02", "MC-03"}
            assert totals["samples"] == 2
