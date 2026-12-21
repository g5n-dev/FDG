"""R-07: a rejected batch must not even enter its first business operation."""

import json
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from fdg import assistant_api
from fdg.main import create_app
from tests.support import client_for


def command(tool, op, **args):
    return {"tool": tool, "operation_id": op, "arguments": args}


ISSUE = {"sample_id": "MC-01", "title": "独立复查", "reason": "第二轮缺少回执"}
FIRST = command("case.create", "first_request", **ISSUE)
EVAL = {"sample_id": "MC-01", "sample_revision": 1, "gold_version": 1}


@pytest.fixture
def clients(tmp_path):
    app = create_app(tmp_path / "check.sqlite3", testing=True)
    fde = client_for(app)
    response = fde.post(
        "/api/delegates",
        json={
            "name": "整批预检",
            "hours": 1,
            "scopes": ["case.create", "evaluation.run", "surface.propose"],
        },
    )
    assert response.status_code == 200
    grant = response.json()
    bot = TestClient(app, headers={"Authorization": "Bearer " + grant["key"]})
    return app, fde, bot, grant


@pytest.mark.parametrize(
    "second,status,reason",
    [
        (command("sample.export", "invalid_export"), 403, "unregistered_tool"),
        (command("summary.read", "not_granted"), 403, "missing_scope"),
        (
            command("case.create", "extra_fields", **ISSUE, tenant="another"),
            422,
            "invalid_arguments_or_state",
        ),
        (
            command(
                "case.create", "not_visible", **{**ISSUE, "sample_id": "not-visible"}
            ),
            404,
            "invalid_arguments_or_state",
        ),
        (
            command(
                "surface.propose",
                "blocked_field",
                sample_id="MC-01",
                fields=["/gold/hidden"],
            ),
            422,
            "invalid_arguments_or_state",
        ),
        (
            command(
                "evaluation.run", "wrong_fields", **EVAL, fields=["日期", "未授权字段"]
            ),
            422,
            "invalid_arguments_or_state",
        ),
        (
            command(
                "evaluation.run", "stale_revision", **{**EVAL, "sample_revision": 50}
            ),
            409,
            "invalid_arguments_or_state",
        ),
        (
            command("evaluation.run", "missing_gold", **{**EVAL, "gold_version": 2}),
            404,
            "invalid_arguments_or_state",
        ),
    ],
)
def test_bad_later_item_prevents_first_call_and_only_records_denial(
    clients, second, status, reason
):
    app, fde, bot, grant = clients
    with patch.object(
        assistant_api, "create_case", wraps=assistant_api.create_case
    ) as create:
        response = bot.post("/api/agent/batch", json={"operations": [FIRST, second]})
        assert response.status_code == status
        create.assert_not_called()
    assert (
        second["operation_id"] not in response.text
        and second["tool"] not in response.text
    )
    assert fde.get("/api/cases").json() == []
    with app.state.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM agent_ops").fetchone()[0] == 0
        logs = db.execute(
            "SELECT resource,detail FROM events WHERE action='access.denied'"
        ).fetchall()
        assert len(logs) == 1 and logs[0]["resource"] == grant["id"]
        assert json.loads(logs[0]["detail"])["reason"] == reason
        assert all(
            word not in logs[0]["detail"]
            for word in [grant["key"], "未授权字段", "not-visible", "第二轮缺少回执"]
        )


def test_preflight_idempotency_conflict_and_replay(clients):
    app, fde, bot, grant = clients
    second = command("evaluation.run", "evaluate_request", **EVAL)
    payload = {"operations": [FIRST, second]}
    with patch.object(
        assistant_api, "create_case", wraps=assistant_api.create_case
    ) as create:
        original = bot.post("/api/agent/batch", json=payload)
        assert original.status_code == 200
        assert bot.post("/api/agent/batch", json=payload).json() == original.json()
        create.assert_called_once()
        create.reset_mock()
        conflict = command("evaluation.run", "evaluate_request", **EVAL, mode="io")
        body = {"operations": [{**FIRST, "operation_id": "other_case"}, conflict]}
        assert bot.post("/api/agent/batch", json=body).status_code == 409
        create.assert_not_called()
    assert len(fde.get("/api/cases").json()) == 1
    assert len(fde.get("/api/samples/MC-01").json()["history"]) == 1


def test_nested_evaluation_conflict_detected_before_writes(clients):
    _, _, bot, _ = clients
    one = command(
        "evaluation.run", "outer_one", **EVAL, operation_id="shared_evaluation"
    )
    two = command(
        "evaluation.run",
        "outer_two",
        **EVAL,
        operation_id="shared_evaluation",
        mode="io",
    )
    with (
        patch.object(
            assistant_api, "create_case", wraps=assistant_api.create_case
        ) as create,
        patch.object(
            assistant_api, "run_eval", wraps=assistant_api.run_eval
        ) as evaluate,
    ):
        assert (
            bot.post(
                "/api/agent/batch", json={"operations": [FIRST, one, two]}
            ).status_code
            == 409
        )
        create.assert_not_called()
        evaluate.assert_not_called()


def test_malformed_envelope_hides_item_index_and_is_audited(clients):
    app, _, bot, grant = clients
    unsafe = {
        **FIRST,
        "operation_id": "second_request",
        "extra_field": "不要记录这段内容",
    }
    with patch.object(
        assistant_api, "create_case", wraps=assistant_api.create_case
    ) as create:
        responses = [
            bot.post("/api/agent/batch", json={"operations": items})
            for items in ([FIRST, unsafe], [unsafe, FIRST])
        ]
        create.assert_not_called()
    assert [r.status_code for r in responses] == [422, 422]
    assert responses[0].json() == responses[1].json()
    assert "extra_field" not in responses[0].text
    with app.state.connect() as db:
        denials = db.execute(
            "SELECT detail FROM events WHERE action='access.denied' AND resource=?",
            (grant["id"],),
        ).fetchall()
        assert len(denials) == 2
        for row in denials:
            assert json.loads(row[0])["reason"] == "invalid_arguments_or_state"
            assert "不要记录这段内容" not in row[0]
