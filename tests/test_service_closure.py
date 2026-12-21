"""Customer follow-up continuity, current evidence and closure boundaries."""

import pytest
from fastapi.testclient import TestClient

from tests.support import fresh_app, client_for
from tests.test_workbench import ok


@pytest.fixture
def service():
    app = fresh_app()
    try:
        yield app, client_for(app), TestClient(app)
    finally:
        app.state.tmpdir.cleanup()


def issue(client, sid="MC-01"):
    return (
        "/api/service/" + ok(client.post(f"/api/samples/{sid}/service-link"))["token"]
    )


def form(**values):
    return {
        "effort": "跳过",
        "comment": "请继续跟进预约。",
        "followup": True,
        "operation": "request-test-001",
        **values,
    }


@pytest.mark.parametrize("followup", [True, False])
def test_hidden_family_invalidates_feedback_even_without_case(service, followup):
    app, fde, customer = service
    url = issue(fde)
    assert customer.get(url).status_code == 200
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    assert customer.get(url).status_code == 404
    assert customer.post(url, json=form(followup=followup)).status_code == 404
    with app.state.connect() as db:
        for table in ("cases", "feedback", "service_receipts"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 0


def test_reissued_link_updates_the_original_customer_issue_and_preserves_staff_cases(
    service,
):
    app, fde, customer = service
    staff = ok(
        fde.post(
            "/api/cases",
            json={
                "sample_id": "MC-01",
                "title": "独立复核",
                "reason": "跟进另一个偏差",
            },
        )
    )
    old = issue(fde)
    a = ok(customer.post(old, json=form()))
    b_url = issue(fde)
    assert customer.get(old).status_code == 404
    more = form(comment="还是没有收到预约结果。")
    b = ok(customer.post(b_url, json=more))
    assert a["receipt"] != b["receipt"]
    assert ok(customer.post(b_url, json=more)) == b
    cases = ok(fde.get("/api/cases"))
    assert len(cases) == 2
    follow = next(c for c in cases if c["id"] != staff["id"])
    assert follow["owner"] == "fde"
    assert follow["version"] == 2 and follow["history"][0]["note"] == more["comment"]
    view = ok(customer.get(b_url))
    assert view["progress"] == "待核实"
    assert follow["id"] not in str(view) and "fde" not in str(view)
    ok(
        fde.post(
            "/api/cases/" + follow["id"],
            json={"version": 2, "state": "diagnosis", "note": "内部核对记录"},
        )
    )
    updated = ok(customer.get(b_url))
    assert updated["progress"] == "核实中" and "内部核对记录" not in str(updated)
    assert ok(customer.get(b_url))["receipt"] == b
    ok(customer.post(issue(fde), json=form(separate=True, comment="另有一笔退款")))
    assert len(ok(fde.get("/api/cases"))) == 3
    assert not ok(client_for(app, "fde", "hl").get("/api/cases"))


def test_contact_details_redacted_in_feedback_and_case_history_including_old_rows(
    service,
):
    app, fde, customer = service
    phone, mail = "13800001234", "sample@example.invalid"
    note = f"请跟进 {phone} 或 {mail}"
    url = issue(fde)
    ok(customer.post(url, json=form(comment=note)))

    def verify():
        for path in ("/api/cases", "/api/insights"):
            payload = ok(fde.get(path))
            assert phone not in str(payload) and mail not in str(payload)
            assert "请跟进" in str(payload)

    verify()
    with app.state.connect(write=True) as db:
        assert phone not in db.execute("select comment from feedback").fetchone()[0]
        db.execute("UPDATE feedback SET comment=?", (note,))
        db.execute("UPDATE cases SET reason=?", (note,))
        db.execute("UPDATE case_updates SET note=?", (note,))
    verify()


def go(client, cid, version, state):
    return client.post(
        "/api/cases/" + cid,
        json={"version": version, "state": state, "note": "重核客户问题"},
    )


def passing(service):
    app, fde, customer = service
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET trace=replace(trace,'周六','周日'), meta=replace(meta,'周六','周日') WHERE tenant='jc' AND id='MC-01'"
        )
    ok(customer.post(issue(fde), json=form()))
    cid = ok(fde.get("/api/cases"))[0]["id"]
    ok(go(fde, cid, 1, "diagnosis"))
    ok(go(fde, cid, 2, "verification"))
    refresh(fde)
    return cid


def refresh(fde, preview=False):
    path = "/api/samples/MC-01/evaluate" + ("/preview" if preview else "")
    assert (
        ok(fde.post(path, json={"sample_revision": 1, "gold_version": 1}))["report"][
            "passed"
        ]
        == 3
    )


def test_rule_change_requires_persisted_recheck_for_affected_field_only(service):
    app, fde, _ = service
    cid = passing(service)
    owner = client_for(app, "owner")

    def publish(field):
        ok(
            owner.post(
                "/api/rubrics",
                json={
                    "field": field,
                    "method": "normalize",
                    "previous": 0,
                    "rationale": "核对当前业务口径",
                },
            )
        )

    publish("日期")
    refresh(fde, preview=True)
    assert go(fde, cid, 3, "closed").status_code == 409
    refresh(fde)
    publish("不相关字段")
    ok(go(fde, cid, 3, "closed"))


def test_reopened_issue_cannot_reuse_prior_report(service):
    _, fde, customer = service
    cid = passing(service)
    ok(go(fde, cid, 3, "closed"))
    ok(go(fde, cid, 4, "diagnosis"))
    ok(go(fde, cid, 5, "verification"))
    assert go(fde, cid, 6, "closed").status_code == 409
    refresh(fde)
    ok(go(fde, cid, 6, "closed"))
    ok(customer.post(issue(fde), json=form(comment="还是需要帮助")))
    cases = ok(fde.get("/api/cases"))
    assert (
        len(cases) == 1 and cases[0]["id"] == cid and cases[0]["state"] == "diagnosis"
    )
    ok(go(fde, cid, 8, "verification"))
    assert go(fde, cid, 9, "closed").status_code == 409


@pytest.mark.parametrize(
    "change",
    ["different_request", "earlier_context", "changed_family", "missing_cutoff"],
)
def test_frozen_label_requires_same_input_but_allows_a_new_output(service, change):
    from tests.test_reviews import ROOT, first_task, publish, submit_all

    app, fde, _ = service
    campaign = publish(fde)
    submit_all(app, campaign)
    owner = client_for(app, "owner")
    item = first_task(owner)
    ok(
        owner.post(
            ROOT + "/items/" + item["id"] + "/decision", json={"action": "freeze"}
        )
    )
    case = ok(
        fde.post(
            "/api/cases",
            json={"sample_id": "MC-01", "title": "确认日期", "reason": "复核原始诉求"},
        )
    )
    cid = case["id"]
    ok(go(fde, cid, 1, "diagnosis"))
    ok(go(fde, cid, 2, "verification"))
    with app.state.connect(write=True) as db:
        db.execute("""UPDATE samples SET revision=2, trace=replace(trace,'周六','周日'),
            meta=replace(meta,'周六','周日'),chat=json_set(chat,'$[5].text','改为周日。')
            WHERE tenant='jc' AND id='MC-01'""")
    body = {"sample_revision": 2, "gold_version": 2}
    url = "/api/samples/MC-01/evaluate"
    saved = ok(fde.post(url, json=body))
    assert saved["report"]["passed"] == 3
    # Model an upstream correction without relying on a changed revision counter.
    with app.state.connect(write=True) as db:
        if change == "missing_cutoff":
            db.execute(
                "UPDATE samples SET meta=json_remove(meta,'$.cutoff') WHERE tenant='jc' AND id='MC-01'"
            )
        elif change == "changed_family":
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.family','new-origin') WHERE tenant='jc' AND id='MC-01'"
            )
        else:
            key = 2 if change == "different_request" else 0
            db.execute(
                "UPDATE samples SET chat=json_set(chat,?,'改到周一。') WHERE tenant='jc' AND id='MC-01'",
                (f"$[{key}].text",),
            )
    for path in (url, url + "/preview"):
        assert fde.post(path, json=body).status_code == 409
    assert go(fde, cid, 3, "closed").status_code == 409
    assert [r["id"] for r in ok(fde.get("/api/insights"))["runs"]] == [saved["id"]]
