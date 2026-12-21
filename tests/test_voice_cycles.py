"""Contract observation cohorts, receipt replay and live evidence boundaries."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app


def ok(response):
    assert response.status_code == 200, response.text[:500]
    return response.json()


def project(client, name="复测项目", **overrides):
    return ok(
        client.post(
            "/api/voice/projects",
            json={
                "name": name,
                "contract_no": "VC-01",
                "clause": "自主解决率至少为百分之八十",
                "start_date": "2026-01-01",
                "end_date": "2026-12-31",
                "north_star": {"key": "autonomous_rate", "threshold": 80},
                "guards": [],
                "min_calls": 1,
                "min_coverage": 80,
                "operation": "contract-test-01",
                **overrides,
            },
        )
    )


def cycles(contract):
    return f"/api/voice/projects/{contract['project_id']}/contracts/{contract['version']}/cycles"


def close(cycle):
    return "/api/voice/cycles/" + cycle["id"] + "/close"


def proposal(**values):
    return dict(
        {
            "operation": "cycle-test-01",
            "action": "先核验签收回执，再向客户解释配送状态。",
            "min_new_calls": 2,
        },
        **values,
    )


def call(client, contract, name, resolved=True, **overrides):
    return ok(
        client.post(
            "/api/voice/calls",
            json={
                "project_id": contract["project_id"],
                "contract_version": contract["version"],
                "external_id": name,
                "title": "物流咨询",
                "started_at": "2026-05-12T08:00:00+08:00",
                "duration_ms": 6000,
                "segments": [
                    {
                        "speaker": "customer",
                        "start_ms": 0,
                        "end_ms": 1000,
                        "text": "到哪了",
                    },
                    {
                        "speaker": "agent",
                        "start_ms": 1500,
                        "end_ms": 5400,
                        "text": "已送达前台",
                    },
                ],
                "resolved": resolved,
                "receipt": "" if resolved is None else "签收单 R-11",
                "transferred": False,
                **overrides,
            },
        )
    )


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        client = client_for(app)
        contract = project(client)
        yield app, client, contract, cycles(contract)
    finally:
        app.state.tmpdir.cleanup()


def test_frozen_baseline_live_observation_and_manual_close_survive_restart(setup):
    app, client, contract, url = setup
    call(client, contract, "baseline", False)
    started = ok(client.post(url, json=proposal()))
    assert started["baseline"]["verdict"] == "fail"
    assert started["baseline"]["total"] == 1
    assert started["observation"]["total"] == 0
    assert started["status"] == "collecting" and started["active"]
    assert started["closed_at"] is None and not started["restricted"]

    # Same timestamp, new import. Re-delivery of the same call is not progress.
    call(client, contract, "new-1")
    one = ok(client.get(url))["items"][0]
    assert one["observation"]["total"] == 1 and one["status"] == "collecting"
    call(client, contract, "new-1")
    assert ok(client.get(url))["items"] == [one]
    call(client, contract, "new-2")
    two = ok(client.get(url))["items"][0]
    assert two["status"] == "pass" and two["active"]
    assert two["observation"]["north_star"]["known"] == 2
    assert two["baseline"] == started["baseline"]
    call(client, contract, "new-3", False)
    three = ok(client.get(url))["items"][0]
    assert three["status"] == "fail" and three["active"]
    assert three["observation"]["total"] == 3
    assert three["baseline"] == started["baseline"]
    closed = ok(client.post(close(started), json={}))
    assert not closed["active"] and closed["closed_at"]
    assert closed["observation"] == three["observation"]
    assert ok(client.post(close(started))) == closed
    call(client, contract, "after-close")
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    other = client_for(restarted)
    assert ok(other.get(url))["items"] == [closed]
    assert ok(other.post(url, json=proposal())) == closed
    new = ok(other.post(url, json=proposal(operation="cycle-test-02")))
    assert new["baseline"]["total"] == 5
    assert ok(other.get(url))["items"] == [new, closed]
    with app.state.connect() as db:
        events = db.execute(
            "SELECT action,detail FROM events WHERE tenant='jc' AND resource=? ORDER BY rowid",
            (started["id"],),
        ).fetchall()
        assert [row[0] for row in events] == [
            "voice.cycle.start",
            "voice.cycle.observe",
            "voice.cycle.observe",
            "voice.cycle.observe",
            "voice.cycle.close",
        ]
        assert all("签收" not in row[1] for row in events)


def test_known_calls_and_contract_coverage_both_apply(setup):
    _, client, contract, url = setup
    cycle = ok(client.post(url, json=proposal()))
    assert cycle["baseline"]["total"] == 0
    call(client, contract, "unknown-1", None)
    call(client, contract, "known-1")
    data = ok(client.get(url))["items"][0]
    assert data["observation"]["north_star"]["known"] == 1
    assert data["status"] == "unknown"
    call(client, contract, "known-2")
    assert ok(client.get(url))["items"][0]["status"] == "unknown"
    call(client, contract, "known-3")
    call(client, contract, "known-4")
    assert ok(client.get(url))["items"][0]["status"] == "pass"


def test_contract_minimum_and_guard_cannot_be_relaxed_by_cycle(setup):
    _, client, default, original_url = setup
    first = ok(client.post(original_url, json=proposal()))
    guarded = project(
        client,
        "首响护栏",
        operation="contract-test-02",
        contract_no="VC-02",
        min_calls=2,
        guards=[{"key": "response_p95_ms", "threshold": 300}],
    )
    url = cycles(guarded)
    ok(client.post(url, json=proposal(operation="cycle-test-02", min_new_calls=1)))
    call(client, guarded, "slow-1")
    assert ok(client.get(url))["items"][0]["status"] == "unknown"
    call(client, guarded, "slow-2")
    data = ok(client.get(url))["items"][0]
    assert data["observation"]["north_star"]["status"] == "pass"
    assert data["observation"]["guards"][0]["status"] == "fail"
    assert data["status"] == "fail"
    assert ok(client.get(original_url))["items"] == [first]
    call(client, default, "local-1")
    assert ok(client.get(url))["items"] == [data]


def test_concurrent_create_receipt_conflicts_and_role_isolation(setup):
    app, client, contract, url = setup
    second = client_for(app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        items = list(
            pool.map(lambda c: ok(c.post(url, json=proposal())), [client, second])
        )
    assert items[0] == items[1] and len(ok(client.get(url))["items"]) == 1
    assert client.post(url, json=proposal(min_new_calls=3)).status_code == 409
    assert client.post(url, json=proposal(operation="new-key-02")).status_code == 409
    for args in (
        {"min_new_calls": True},
        {"min_new_calls": 0},
        {"action": "  "},
        {"operation": "x"},
        {"tenant": "jc"},
    ):
        assert client.post(url, json=proposal(**args)).status_code == 422
    for peer, status in (
        (client_for(app, "expert1"), 403),
        (client_for(app, "fde", "hl"), 404),
    ):
        assert peer.get(url).status_code == status
        assert peer.post(url, json=proposal()).status_code == status
        assert peer.post(close(items[0])).status_code == status
    assert client.post(close(items[0]), headers={"X-CSRF-Token": ""}).status_code == 403
    assert client.get(cycles({**contract, "version": 999})).status_code == 404


@pytest.mark.parametrize("position", ["baseline", "observation"])
def test_holdout_family_masks_frozen_values_on_every_path(setup, position):
    app, client, contract, url = setup
    before = call(client, contract, "before")
    cycle = ok(client.post(url, json=proposal(min_new_calls=1)))
    after = call(client, contract, "after")
    chosen = before if position == "baseline" else after
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.family','reserved-family')
               WHERE tenant='jc' AND id=?""",
            (chosen["sample_id"],),
        )
        db.execute(
            """UPDATE samples SET meta=json_set(meta,'$.family','reserved-family','$.holdout',1)
               WHERE tenant='jc' AND id='MC-01'"""
        )
    call(client, contract, "later")
    for item in [
        ok(client.get(url))["items"][0],
        ok(client.post(url, json=proposal(min_new_calls=1))),
        ok(client.post(close(cycle))),
    ]:
        assert item["restricted"] and item["status"] == "unknown"
        assert item["baseline"] is None and item["observation"] is None
        assert chosen["sample_id"] not in str(item)
    new = ok(client.post(url, json=proposal(operation="next-cycle-02")))
    assert not new["restricted"] and new["baseline"]["total"] == 2
    assert ok(client.get(url))["items"][1]["restricted"]


def test_incremental_aggregates_match_full_cohort_and_use_only_new_rows(
    setup, monkeypatch
):
    from fdg import voice
    from fdg.voice_cycles import record_change

    app, client, _, _ = setup
    contract = project(
        client,
        "复测百分位",
        contract_no="VC-P95",
        operation="project-latency-v1",
        guards=[
            {"key": "response_p95_ms", "threshold": 850},
            {"key": "silence_p95_ms", "threshold": 2900},
            {"key": "transfer_rate", "threshold": 20},
        ],
    )
    url = cycles(contract)
    call(client, contract, "excluded-baseline")
    cycle = ok(client.post(url, json=proposal()))
    with app.state.connect() as db:
        cutoff = db.execute("SELECT max(rowid) FROM voice_calls").fetchone()[0]
    original = voice.measure
    slices = []

    def trace(db, tenant, scope, after_rowid=0, through_rowid=None):
        slices.append((after_rowid, through_rowid))
        return original(db, tenant, scope, after_rowid, through_rowid)

    monkeypatch.setattr(voice, "measure", trace)
    # Ties, missing replies, and the exact 20-sample nearest-rank boundary.
    for i in range(22):
        parts = [
            {"speaker": "customer", "start_ms": 0, "end_ms": 1000, "text": "到了吗"}
        ]
        if i:
            parts.append(
                {
                    "speaker": "agent",
                    "start_ms": 1000 + (1300 if i == 2 else (i % 5) * 200),
                    "end_ms": 4500,
                    "text": "正在派送",
                }
            )
        call(
            client,
            contract,
            f"p95-{i}",
            resolved=None if i == 6 else i % 7 != 1,
            transferred=i % 4 == 1,
            segments=parts,
        )
        if i in (0, 1, 2, 18, 19, 20, 21):
            with app.state.connect() as db:
                expected = original(db, "jc", contract, after_rowid=cutoff)
            actual = ok(client.get(url))["items"][0]
            assert actual["observation"] == expected
            assert actual["baseline"] == cycle["baseline"]
    assert len(slices) == 22
    assert [a for a, _ in slices] == [cutoff, *[end for _, end in slices[:-1]]]
    with app.state.connect(write=True) as db:
        record_change(db, "jc", contract["project_id"], contract["version"])
    assert len(slices) == 22


def test_scope_mismatch_rolls_back_and_hidden_deliveries_do_not_advance(
    setup, monkeypatch
):
    from fdg import voice_cycles

    app, client, contract, url = setup
    call(client, contract, "baseline")
    with monkeypatch.context() as patch:
        patch.setattr(voice_cycles, "_freeze", lambda *args: 0)
        assert client.post(url, json=proposal()).status_code == 409
    assert ok(client.get(url))["items"] == []
    cycle = ok(client.post(url, json=proposal()))
    with monkeypatch.context() as patch:
        patch.setattr(voice_cycles, "record_change", lambda *args: None)
        item = call(client, contract, "withheld")
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (item["sample_id"],),
        )
        voice_cycles.record_change(
            db, "jc", contract["project_id"], contract["version"]
        )
    assert ok(client.get(url))["items"] == [cycle]
    call(client, contract, "allowed")
    assert ok(client.get(url))["items"][0]["observation"]["total"] == 1


def test_parallel_versions_do_not_share_calls_or_thresholds(setup):
    _, client, contract, url = setup
    first = ok(client.post(url, json=proposal(min_new_calls=1)))
    next_version = {
        key: value
        for key, value in contract.items()
        if key not in {"project_id", "version", "created_at", "actor", "demo"}
    }
    next_version.update(
        previous=1,
        operation="contract-version-02",
        north_star={"key": "transfer_rate", "threshold": 10},
    )
    revised = ok(
        client.post(
            f"/api/voice/projects/{contract['project_id']}/contracts",
            json=next_version,
        )
    )
    second_url = cycles(revised)
    ok(
        client.post(
            second_url, json=proposal(operation="version2-cycle", min_new_calls=1)
        )
    )
    call(client, revised, "v2", transferred=True)
    second = ok(client.get(second_url))["items"][0]
    assert second["status"] == "fail"
    assert second["observation"]["north_star"]["key"] == "transfer_rate"
    assert ok(client.get(url))["items"] == [first]
    call(client, contract, "v1")
    assert ok(client.get(url))["items"][0]["status"] == "pass"
    assert ok(client.get(second_url))["items"] == [second]


def test_inconsistent_new_slice_is_never_exposed_as_an_improvement(setup, monkeypatch):
    from fdg import voice

    _, client, contract, url = setup
    cycle = ok(client.post(url, json=proposal(min_new_calls=1)))
    original = voice.measure

    def diverging(*args, **kwargs):
        report = original(*args, **kwargs)
        return {**report, "total": report["total"] + 1}

    with monkeypatch.context() as patch:
        patch.setattr(voice, "measure", diverging)
        call(client, contract, "unexpected")
    call(client, contract, "subsequent")
    latest = ok(client.get(url))["items"][0]
    assert latest["restricted"] and latest["status"] == "unknown"
    assert latest["observation"] is None and latest["baseline"] is None
    assert not ok(client.post(close(cycle)))["active"]
