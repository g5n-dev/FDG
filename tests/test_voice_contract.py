"""Contract-level behavior through public APIs against disposable workspaces."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_voice_calls import segment
from tests.test_voice_cycles import call, ok

PROJECTS = "/api/voice/projects"
DEMO = PROJECTS + "/demo"


def goal(key, threshold):
    return {"key": key, "threshold": threshold}


def body(**changes):
    return {
        "name": "家电服务台",
        "contract_no": "FDG-01",
        "clause": "按签收回执核验自主解决率",
        "start_date": "2026-01-01",
        "end_date": "2026-12-31",
        "north_star": goal("autonomous_rate", 80),
        "guards": [],
        "min_calls": 1,
        "min_coverage": 80,
        "operation": "contract-creation-1",
        **changes,
    }


def path(doc):
    return f"{PROJECTS}/{doc['project_id']}/contracts/{doc['version']}"


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        yield app, client_for(app)
    finally:
        app.state.tmpdir.cleanup()


def test_contract_requires_fde_membership_and_matching_workspace_and_csrf(setup):
    app, c = setup
    doc = ok(c.post(PROJECTS, json=body()))
    url = path(doc)
    for other, status in [
        (TestClient(app), 401),
        (client_for(app, "admin"), 403),
        (client_for(app, "expert1"), 403),
        (client_for(app, "auditor"), 403),
    ]:
        for route in [PROJECTS, url, url + "/calls"]:
            denied = other.get(route)
            assert denied.status_code == status and doc["clause"] not in denied.text
        for route in [PROJECTS, DEMO, url.rsplit("/", 1)[0]]:
            assert other.post(route, json=body()).status_code == status
    limited = client_for(app, "fde", "hl")
    assert ok(limited.get(PROJECTS))["items"] == []
    assert limited.get(url).status_code == 404
    assert limited.get(url + "/calls").status_code == 404
    foreign = body(previous=1, north_star=goal("transfer_rate", 20))
    assert limited.post(url.rsplit("/", 1)[0], json=foreign).status_code == 404
    assert c.get(url, headers={"X-Tenant": "hl"}).status_code == 409
    assert c.post(DEMO, headers={"X-CSRF-Token": "bad"}).status_code == 403
    for version in (0, -1, 2, 2**80):
        assert c.get(path(doc | {"version": version})).status_code == 404


def test_full_metric_menu_and_io_do_not_offer_unobservable_outcomes(setup):
    app, c = setup
    metrics = ok(c.get(PROJECTS))["metrics"]
    expected = {
        "autonomous_rate": ("%", "gte"),
        "resolution_rate": ("%", "gte"),
        "transfer_rate": ("%", "lte"),
        "interruption_rate": ("%", "lte"),
        "response_p95_ms": ("ms", "lte"),
        "silence_p95_ms": ("ms", "lte"),
    }
    assert {m["key"]: (m["unit"], m["op"]) for m in metrics} == expected
    assert all(m["label"] and m["definition"] for m in metrics)
    limited = client_for(app, "fde", "hl")
    receipt_metrics = {"autonomous_rate", "resolution_rate"}
    assert {m["key"] for m in ok(limited.get(PROJECTS))["metrics"]} == set(
        expected
    ) - receipt_metrics
    for key in receipt_metrics:
        for data in [
            body(north_star=goal(key, 80)),
            body(north_star=goal("response_p95_ms", 1200), guards=[goal(key, 90)]),
        ]:
            assert limited.post(PROJECTS, json=data).status_code == 403
    # Identical local references and retry keys must remain independent across tenants.
    full = ok(c.post(PROJECTS, json=body(guards=[goal("resolution_rate", 90)])))
    observed = body(
        north_star=goal("response_p95_ms", 1200), guards=[goal("transfer_rate", 20)]
    )
    own = ok(limited.post(PROJECTS, json=observed))
    assert own["project_id"] != full["project_id"]
    assert c.get(path(own)).status_code == 404
    rev = path(own).rsplit("/", 1)[0]
    for change in [
        {"north_star": goal("autonomous_rate", 80)},
        {"guards": [goal("resolution_rate", 90)]},
    ]:
        data = observed | change | {"previous": 1, "operation": "io-revise-1"}
        assert limited.post(rev, json=data).status_code == 403
    assert (
        ok(
            limited.post(
                rev, json=observed | {"previous": 1, "operation": "io-revise-1"}
            )
        )["version"]
        == 2
    )
    sample = ok(limited.post(DEMO, json={}))
    report = ok(limited.get(path(sample)))["report"]
    assert report["north_star"]["key"] == "response_p95_ms"
    assert report["total"] == 6
    page = ok(limited.get(path(sample) + "/calls"))
    assert all(
        row["resolved"] is None and "receipt" not in row for row in page["items"]
    )


def test_invalid_contracts_never_create_a_project_or_reserve_an_operation(setup):
    _, c = setup
    for change in [
        {"previous": 1},
        {"tenant": "jc"},
        {"name": " "},
        {"contract_no": " "},
        {"clause": " "},
        {"start_date": "2026-02-29"},
        {"end_date": "2025-12-31"},
        {"start_date": "01/01/2026"},
        {"north_star": goal("resolution_rate", 100.01)},
        {"north_star": goal("transfer_rate", -1)},
        {"north_star": goal("autonomous_rate", 80.001)},
        {"north_star": goal("resolution_rate", "90")},
        {"north_star": goal("resolution_rate", True)},
        {"north_star": goal("made_up_rate", 70)},
        {"guards": [goal("autonomous_rate", 80)]},
        {"guards": [goal("transfer_rate", 10), goal("transfer_rate", 20)]},
        {"min_calls": 0},
        {"min_coverage": 101},
        {"min_calls": True},
        {"operation": "retry"},
        {"response_limit_ms": 0},
        {"silence_limit_ms": 7_200_001},
        {"interruption_limit": -1},
    ]:
        assert c.post(PROJECTS, json=body(**change)).status_code == 422, change
    assert not ok(c.get(PROJECTS))["items"]
    assert ok(c.post(PROJECTS, json=body()))["version"] == 1


def test_retry_and_concurrent_revision_freeze_each_version_and_cohort(setup):
    app, c = setup
    first = ok(c.post(PROJECTS, json=body()))
    assert ok(c.post(PROJECTS, json=body())) == first
    assert c.post(PROJECTS, json=body(clause="不同内容")).status_code == 409
    assert c.post(PROJECTS, json=body(operation="different-project")).status_code == 409
    url = path(first)
    item = call(c, first, "first-record", False)
    before = ok(c.get(url))["report"]
    assert before["total"] == 1 and before["verdict"] == "fail"
    endpoint = url.rsplit("/", 1)[0]
    proposals = [
        body(
            operation=f"revision-{i}",
            previous=1,
            clause=f"修订条款 {i}",
            contract_no=f"FDG-02-{i}",
        )
        for i in range(2)
    ]
    with ThreadPoolExecutor(max_workers=2) as pool:
        replies = list(
            pool.map(
                lambda client, data: client.post(endpoint, json=data),
                [c, client_for(app)],
                proposals,
            )
        )
    assert sorted(r.status_code for r in replies) == [200, 409]
    winner = next(i for i, r in enumerate(replies) if r.status_code == 200)
    second = ok(replies[winner])
    assert second["version"] == 2 and second["project_id"] == first["project_id"]
    assert ok(c.post(endpoint, json=proposals[winner])) == second
    assert ok(c.post(PROJECTS, json=body())) == first
    assert (
        c.post(PROJECTS, json=body(operation="new-project-original-number")).status_code
        == 409
    )
    assert (
        c.post(
            "/api/voice/calls",
            json={
                "project_id": second["project_id"],
                "contract_version": 2,
                **{
                    k: item[k]
                    for k in (
                        "external_id",
                        "title",
                        "started_at",
                        "duration_ms",
                        "segments",
                        "resolved",
                        "receipt",
                        "transferred",
                    )
                },
            },
        ).status_code
        == 409
    )
    version_two = ok(c.get(path(second)))
    assert (
        version_two["report"]["total"] == 0
        and version_two["report"]["verdict"] == "unknown"
    )
    assert version_two["report"]["north_star"]["value"] is None
    call(c, second, "second-record", True)
    assert ok(c.get(path(second)))["report"]["verdict"] == "pass"
    old = ok(c.get(url))
    assert old["contract"] == first and old["report"] == before
    assert [i["version"] for i in old["versions"]] == [2, 1]
    listed = ok(c.get(PROJECTS))["items"]
    assert (
        len(listed) == 1
        and listed[0]["contract_no"] == second["contract_no"]
        and listed[0]["version"] == 2
    )
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='voice.contract.publish' AND resource=?",
                (first["project_id"],),
            ).fetchone()[0]
            == 2
        )


def test_demo_receipt_denominator_is_idempotent_and_actionable(setup):
    _, c = setup
    demo = ok(c.post(DEMO, json={}))
    assert demo["demo"] and ok(c.post(DEMO, json={})) == demo
    url = path(demo)
    report = ok(c.get(url))["report"]
    main = report["north_star"]
    assert (
        main["total"],
        main["known"],
        main["numerator"],
        main["value"],
        main["gap"],
    ) == (6, 5, 3, 60, 20)
    assert main["status"] == report["verdict"] == "fail"
    guards = {g["key"]: g for g in report["guards"]}
    assert guards["transfer_rate"]["value"] == pytest.approx(100 / 3)
    assert guards["interruption_rate"]["value"] == pytest.approx(100 / 6)
    assert guards["response_p95_ms"]["value"] == 3400
    assert guards["silence_p95_ms"]["value"] == 3400
    unknown = ok(c.get(url + "/calls", params={"scope": "unknown"}))
    assert unknown["total"] == 1 and unknown["items"][0]["external_id"] == "DEMO-04"
    miss = ok(c.get(url + "/calls", params={"scope": "miss"}))
    assert {i["external_id"] for i in miss["items"]} == {"DEMO-05", "DEMO-06"}
    assert all(
        i["signal"] == "miss" and "segments" not in i and "receipt" not in i
        for i in miss["items"]
    )


def test_each_metric_uses_its_own_coverage_and_compares_unrounded_values(setup):
    _, c = setup
    contract = ok(
        c.post(
            PROJECTS,
            json=body(
                north_star=goal("autonomous_rate", 50),
                guards=[goal("resolution_rate", 66.67), goal("transfer_rate", 33.34)],
                min_calls=2,
                min_coverage=75,
            ),
        )
    )
    url = path(contract)
    call(c, contract, "solved", True)
    first = ok(c.get(url))["report"]
    assert first["verdict"] == "unknown" and first["north_star"]["value"] == 100
    call(c, contract, "no-transfer-data", True, transferred=None)
    call(c, contract, "unsolved", False, transferred=True)
    call(c, contract, "no-receipt", None)
    report = ok(c.get(url))["report"]
    primary = report["north_star"]
    assert (primary["known"], primary["value"], primary["status"]) == (2, 50, "unknown")
    resolved, transfer = report["guards"]
    assert (resolved["known"], resolved["numerator"], resolved["status"]) == (
        3,
        2,
        "fail",
    )
    assert resolved["value"] == pytest.approx(200 / 3)
    assert resolved["gap"] == pytest.approx(66.67 - 200 / 3)
    assert (
        transfer["known"],
        transfer["numerator"],
        transfer["status"],
        transfer["gap"],
    ) == (3, 1, "pass", 0)
    assert report["verdict"] == "fail"
    for key, expected in [
        ("autonomous_rate", {"no-transfer-data", "no-receipt"}),
        ("resolution_rate", {"no-receipt"}),
        ("transfer_rate", {"no-transfer-data"}),
    ]:
        missing = ok(c.get(url + "/calls", params={"metric": key, "scope": "unknown"}))
        assert {i["external_id"] for i in missing["items"]} == expected


def test_nearest_rank_p95_uses_milliseconds_and_omits_unanswered_calls(setup):
    _, c = setup
    doc = ok(
        c.post(
            PROJECTS,
            json=body(
                north_star=goal("response_p95_ms", 1900),
                guards=[goal("silence_p95_ms", 1850)],
                min_calls=20,
                min_coverage=95,
            ),
        )
    )
    for delay in [i * 100 for i in range(1, 20)] + [4700]:
        call(
            c,
            doc,
            f"delay-{delay}",
            duration_ms=5000,
            segments=[segment("customer", 0, 100), segment("agent", 100 + delay, 5000)],
        )
    call(
        c, doc, "unanswered", duration_ms=5000, segments=[segment("customer", 0, 5000)]
    )
    url = path(doc)
    report = ok(c.get(url))["report"]
    response, silence = report["north_star"], report["guards"][0]
    assert (
        response["unit"],
        response["value"],
        response["known"],
        response["status"],
    ) == ("ms", 1900, 20, "pass")
    assert (silence["unit"], silence["value"], silence["known"], silence["gap"]) == (
        "ms",
        1900,
        21,
        50,
    )
    assert (
        response["numerator"] is None
        and silence["status"] == report["verdict"] == "fail"
    )
    assert [
        r["external_id"] for r in ok(c.get(url + "/calls?scope=miss"))["items"]
    ] == ["delay-4700"]
    assert [
        r["external_id"] for r in ok(c.get(url + "/calls?scope=unknown"))["items"]
    ] == ["unanswered"]


def test_filter_before_paging_and_remove_holdouts_from_lists_and_aggregate(setup):
    app, c = setup
    doc = ok(c.post(PROJECTS, json=body()))
    url = path(doc)
    calls = url + "/calls"
    items = [call(c, doc, f"FDG-A{i}", title=f"咨询 {i}") for i in range(5)]
    call(c, doc, "different", title="保修期")
    expected = sorted(i["id"] for i in items)
    pages = [
        ok(c.get(calls, params={"q": "fdg-a", "limit": 2, "offset": offset}))
        for offset in (0, 2, 4, 6)
    ]
    assert [i["id"] for page in pages for i in page["items"]] == expected
    assert all(page["total"] == 5 for page in pages)
    assert (
        ok(c.get(calls, params={"q": " 咨询 3 "}))["items"][0]["id"] == items[3]["id"]
    )
    assert ok(c.get(calls, params={"q": "%"})) == {"items": [], "total": 0}
    for params in [
        {"metric": "transfer_rate"},
        {"scope": "arbitrary"},
        {"limit": 101},
        {"limit": 0},
        {"offset": -1},
    ]:
        assert c.get(calls, params=params).status_code == 422
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (items[0]["sample_id"],),
        )
    visible = ok(c.get(calls, params={"q": "fdg-a"}))
    assert visible["total"] == 4 and items[0]["id"] not in {
        r["id"] for r in visible["items"]
    }
    assert ok(c.get(url))["report"]["total"] == 5


def test_contract_intent_breakdown_tracks_distinct_calls_and_missing_evidence(setup):
    app, c = setup
    contract = ok(c.post(DEMO, json={}))
    url = path(contract)
    endpoint = url + "/intent-breakdown"
    initial = ok(c.get(endpoint))
    assert initial["metric"] == "autonomous_rate"
    items = {item["intent"]: item for item in initial["items"]}
    # Two turns with the same machine intent count as one phone call.
    assert items["预约改期"]["total"] == 1
    assert items["进度查询"] == {
        "intent": "进度查询",
        "total": 2,
        "miss": 1,
        "unknown": 0,
        "risk": 1,
    }
    assert items["退费退款"]["unknown"] == 1
    for metric in ["autonomous_rate", "response_p95_ms", "transfer_rate"]:
        for item in ok(c.get(endpoint, params={"metric": metric}))["items"]:
            for scope in ["miss", "unknown", "risk"]:
                filtered = ok(
                    c.get(
                        url + "/calls",
                        params={
                            "intent": item["intent"],
                            "metric": metric,
                            "scope": scope,
                        },
                    )
                )
                assert filtered["total"] == item[scope]
    assert c.get(endpoint, params={"metric": "resolution_rate"}).status_code == 422
    assert client_for(app, "expert1").get(endpoint).status_code == 403
    assert client_for(app, "fde", "hl").get(endpoint).status_code == 404
    call(c, contract, "no-intent", segments=[segment("customer", 100, 700, "你好")])
    no_match = ok(c.get(url + "/calls", params={"unmatched": True}))
    assert no_match["total"] == 1 and no_match["items"][0]["external_id"] == "no-intent"
    assert any(
        r["intent"] is None and r["total"] == 1 for r in ok(c.get(endpoint))["items"]
    )
