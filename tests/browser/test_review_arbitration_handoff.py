"""A stale blind screen must not undo a later judgment on a second device."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_dashboard_review_handoff import DEST, MODE
from tests.browser.test_review_browser import claim, fill, fits, launch, seal


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("via_owner", [False, True])
def test_two_question_handoff_preserves_partial_receipts_and_rechecks_before_return(
    logged_page, fdg_url, tmp_path, width, via_owner
):
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews")
    page.locator("[data-clear]").click()
    for sid in ["MC-01", "MC-02"]:
        page.locator(".rev-case").filter(has_text=sid).locator("[name=sample]").check()
    for expert in page.locator("[name=expert]").all()[2:]:
        expert.uncheck()
    page.locator("#rev-title").fill("两题分步退回与核对")
    campaign = launch(page)
    assert [(i["sample"], i["revision"], i["required"]) for i in campaign["items"]] == [
        ("MC-01", 1, 2),
        ("MC-02", 1, 1),
    ]
    first, second = campaign["packets"]
    assert first["count"] == 2 and second["count"] == 1
    snapshots = []
    base = DEST / f"round22-blind-{MODE}{'-owner' if via_owner else ''}"
    base.parent.mkdir(exist_ok=True, parents=True)

    def capture(stage, window):
        fits(window)
        window.screenshot(
            path=f"{base}-{stage}-{width}.png", animations="disabled", full_page=True
        )

    def check(pending, submitted, conflicts, missing):
        result = page.request.get(
            fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
        ).json()["review_work"]
        assert result["focus"] == campaign["id"]
        assert [
            result[k] for k in ("pending", "submitted", "conflicts", "missing_evidence")
        ] == [pending, submitted, conflicts, missing]
        snapshots.append(result)

    a = logged_page(first["expert"], width=width)
    doc = claim(a)
    assert len(doc["questions"]) == 2
    fill(a, "周日")
    a.locator("[data-next]").click()
    expect(a.locator("[data-answer]")).to_have_count(1)
    a.locator("[data-cite]").last.click()
    a.locator("[data-answer]").fill("尚待核实")
    a.locator("[data-reason]").fill("未提供系统回执。")
    seal(a)
    check(1, 2, 0, 0)
    page.reload()
    expect(page.locator(".rev-stats")).to_contain_text("2 / 3")
    expect(page.locator(".rev-checks")).to_contain_text("待复核")
    capture("partial", page)
    owner = logged_page("owner", width=width)
    owner.locator("[data-open]").click()
    owner.locator("[data-comment]").fill("请补充第二题可用的回执。")
    with owner.expect_response("**/decision") as returned:
        owner.locator("[data-return]").click()
    assert returned.value.json()["state"] == "needs_evidence"
    assert campaign["items"][1]["id"] in returned.value.url
    check(1, 2, 0, 1)
    b = logged_page(second["expert"], width=width)
    doc = claim(b)
    assert len(doc["questions"]) == 1 and "周日" not in json.dumps(
        doc, ensure_ascii=False
    )
    fill(b, "周六")
    seal(b)
    check(0, 3, 1, 1)
    old = logged_page("arbiter", width=width)
    current = logged_page("arbiter", width=width)
    for review in (old, current):
        with review.expect_response("**/reviews/items/*") as item:
            review.locator("[data-open]").click()
        assert (
            item.value.json()["id"] == campaign["items"][0]["id"]
            and "answers" not in item.value.json()
        )
    old.locator("[data-comment]").fill("旧页面退回原因")
    fill(current, "周日")
    recorded = []

    def lose_initial_response(route):
        response = route.fetch()
        assert response.ok
        recorded.append(response.json()["state"])
        route.abort("failed")

    current.route("**/decision", lose_initial_response)
    current.locator("[data-confirm]").click()
    expect(current.locator(".rev-error")).to_contain_text("无法确认")
    expect(current.locator("[data-return],[data-confirm]")).to_have_count(0)
    current.locator("[data-reread-review]").click()
    expect(current.locator(".rev-result")).to_have_count(2)
    assert recorded == ["arbitrating"]
    with old.expect_response("**/decision") as stale:
        old.locator("[data-return]").click()
    assert stale.value.status == 409
    assert (
        stale.value.request.post_data_json["review_version"]
        == item.value.json()["review_version"]
    )
    expect(old.locator(".rev-error")).to_contain_text("核对")
    expect(old.locator("[data-return],[data-confirm]")).to_have_count(0)
    check(0, 3, 1, 1)
    capture("stale", old)
    old.route(
        "**/reviews/items/*",
        lambda route: route.fulfill(status=503, json={"detail": "合成核对失败"}),
        times=1,
    )
    retry = old.locator("[data-reread-review]")
    retry.click()
    expect(old.locator(".rev-error")).to_contain_text("合成核对失败")
    retry.click()
    expect(old.locator(".rev-result")).to_have_count(2)
    expect(old.locator("[data-comment]")).to_have_value("")
    rationale = "核对原话，顺延一天且时刻不变。"
    returning = old
    if via_owner:
        old.locator("[data-comment]").fill(rationale)
        with old.expect_response("**/decision") as resolved:
            old.locator("[data-confirm]").click()
        assert resolved.value.json()["state"] == "adjudicated"
        check(0, 3, 0, 1)
        owner.reload()
        owner.locator("[data-open]").click()
        expect(owner.locator(".rev-result").last).to_contain_text(rationale)
        capture("resolution", owner)
        returning = owner
    returning.locator("[data-comment]").fill("核对分歧后仍须补充原始日期。")
    with returning.expect_response("**/decision") as confirmed:
        returning.locator("[data-return]").click()
    assert confirmed.value.json()["state"] == "needs_evidence"
    assert (
        confirmed.value.request.post_data_json["review_version"]
        != stale.value.request.post_data_json["review_version"]
    )
    check(0, 3, 0, 2)
    page.reload()
    expect(page.locator(".rev-stats")).to_contain_text("3 / 3")
    expect(page.locator("[data-resume-review]")).to_have_count(2)
    expect(page.locator(".rev-area")).not_to_contain_text("旧页面退回原因")
    capture("returned", page)
    with connect(tmp_path / "browser.sqlite3") as db:
        events = [
            dict(r)
            for r in db.execute(
                "SELECT action,resource FROM events WHERE tenant='jc' AND action IN ('reviews.independent','reviews.return','reviews.submit','reviews.resolve') ORDER BY rowid"
            )
        ]
        rows = [
            dict(r)
            for r in db.execute(
                "SELECT sample,revision,state,decision_reason FROM rev_items WHERE tenant='jc' AND campaign=? ORDER BY rowid",
                (campaign["id"],),
            )
        ]
        assert [r["action"] for r in events] == [
            "reviews.submit",
            "reviews.return",
            "reviews.submit",
            "reviews.independent",
            *(["reviews.resolve"] if via_owner else []),
            "reviews.return",
        ]
        assert [r["state"] for r in rows] == ["needs_evidence"] * 2
        assert [r["decision_reason"] for r in rows] == [
            rationale if via_owner else "核对分歧后仍须补充原始日期。",
            "请补充第二题可用的回执。",
        ]
        if via_owner:
            for row in rows:
                row["return_reason"] = db.execute(
                    "SELECT return_reason FROM rev_items WHERE tenant='jc' AND campaign=? AND sample=?",
                    (campaign["id"], row["sample"]),
                ).fetchone()[0]
            assert [r["return_reason"] for r in rows] == [
                "核对分歧后仍须补充原始日期。",
                "请补充第二题可用的回执。",
            ]
        assert (
            db.execute(
                "SELECT count(DISTINCT receipt) FROM rev_packets WHERE tenant='jc' AND campaign=?",
                (campaign["id"],),
            ).fetchone()[0]
            == 2
        )
        assert (
            db.execute(
                "SELECT count(*) FROM gold WHERE source=?", (campaign["id"],)
            ).fetchone()[0]
            == 0
        )
    (base.parent / f"{base.name}-returned-{width}.json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "campaign": campaign["id"],
                "items": rows,
                "events": events,
                "receipts": 2,
                "progress": snapshots,
                "lost_initial_receipt": recorded,
                "stale": 409,
                "gold": 0,
            },
            ensure_ascii=False,
            indent=2,
        )
        + "\n"
    )
