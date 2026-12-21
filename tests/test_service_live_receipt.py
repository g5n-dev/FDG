"""A receipt is immutable. A customer's current progress requires a live, matching case."""

import pytest
from fastapi.testclient import TestClient

from tests.support import client_for, fresh_app
from tests.test_service_closure import form, go, issue, ok


@pytest.fixture
def service():
    app = fresh_app()
    try:
        with client_for(app) as operator, TestClient(app) as visitor:
            yield app, operator, visitor
    finally:
        app.state.tmpdir.cleanup()


@pytest.mark.parametrize("fault", ["missing", "sample", "unknown"])
def test_service_reopens_with_original_receipt_but_never_invents_live_progress(
    service, fault
):
    app, operator, customer = service
    link = issue(operator)
    receipt = ok(customer.post(link, json=form()))
    assert receipt["initial_progress"] == "待核实"
    [case] = ok(operator.get("/api/cases"))
    ok(go(operator, case["id"], 1, "diagnosis"))
    assert ok(customer.get(link))["progress"] == "核实中"
    with app.state.connect(write=True) as db:
        db.execute(
            {
                "missing": "DELETE FROM service_followups",
                "sample": "UPDATE cases SET sample_id='MC-02'",
                "unknown": "UPDATE cases SET state='unknown'",
            }[fault]
        )
    result = ok(
        customer.get(link, headers={"X-FDG-Feedback-Operation": form()["operation"]})
    )
    assert result["receipt"] == receipt and result["submission"] == "matched"
    assert (
        "暂时无法核实" in result.get("progress", "")
        and "勿重复提交" in result["progress"]
    )
    assert ok(customer.post(link, json=form())) == receipt
    assert (
        customer.post(link, json=form(operation="another-request")).status_code == 409
    )
    with app.state.connect(write=True) as db:
        if fault == "missing":
            db.execute(
                "INSERT INTO service_followups VALUES('jc',?,?,0)",
                (receipt["receipt"], case["id"]),
            )
        db.execute("UPDATE cases SET state='diagnosis',sample_id='MC-01'")
        assert db.execute("SELECT count(*) FROM feedback").fetchone()[0] == 1
    assert ok(customer.get(link))["progress"] == "核实中"


@pytest.mark.parametrize(
    "fault", ["sample", "receipt", "flag", "broken", "other_fields"]
)
def test_customer_receipt_checks_the_same_origin_as_the_staff_lookup(service, fault):
    app, operator, customer = service
    link = issue(operator)
    receipt = ok(customer.post(link, json=form()))
    with app.state.connect(write=True) as db:
        db.execute(
            {
                "sample": "UPDATE feedback SET sample_id='MC-02'",
                "receipt": "UPDATE service_receipts SET result=json_set(result,'$.receipt','fb_unrelated')",
                "flag": "UPDATE feedback SET followup=0",
                "broken": "UPDATE service_receipts SET result='not-json'",
                "other_fields": "UPDATE service_receipts SET result=json_set(result,'$.comment','不应公开的内部备注')",
            }[fault]
        )
    for response in [customer.get(link), customer.post(link, json=form())]:
        if fault == "other_fields":
            assert response.status_code == 200 and "内部备注" not in response.text
            assert response.json().get("receipt") in (receipt, receipt["receipt"])
        else:
            assert response.status_code == 409 and "核实" in response.json()["detail"]
            assert "fb_" not in response.text
    with app.state.connect() as db:
        for table in ("feedback", "service_receipts", "service_followups", "cases"):
            assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 1


@pytest.mark.parametrize("has_primary", [False, True])
def test_reissued_link_never_continues_an_unlinked_separate_request(
    service, has_primary
):
    app, operator, customer = service
    if has_primary:
        ok(customer.post(issue(operator), json=form()))
        [original] = ok(operator.get("/api/cases"))
    separate = ok(customer.post(issue(operator), json=form(separate=True)))["receipt"]
    [distinct] = ok(operator.get("/api/cases", params={"q": separate}))
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "DELETE FROM service_followups WHERE feedback_id=?", (separate,)
            ).rowcount
            == 1
        )
    renewed = issue(operator)
    result = customer.post(renewed, json=form(comment="继续原事项"))
    if not has_primary:
        assert result.status_code == 422 and "未登记" in result.json()["detail"]
        assert ok(customer.get(renewed))["receipt"] is None
        with app.state.connect(write=True) as db:
            for table in ("service_receipts", "feedback", "cases", "case_updates"):
                assert db.execute("SELECT count(*) FROM " + table).fetchone()[0] == 1
            db.execute(
                "INSERT INTO service_followups VALUES('jc',?,?,1)",
                (separate, distinct["id"]),
            )
        result = customer.post(renewed, json=form(comment="继续原事项"))
    [target] = ok(operator.get("/api/cases", params={"q": ok(result)["receipt"]}))
    assert target["id"] != distinct["id"]
    assert target["version"] == (2 if has_primary else 1)
    if has_primary:
        assert target["id"] == original["id"]
    [unchanged] = ok(operator.get("/api/cases", params={"id": distinct["id"]}))
    assert unchanged["version"] == 1
