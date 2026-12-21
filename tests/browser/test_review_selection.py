"""Questionnaire selection stays tied to the intended samples on both workbenches."""

import sqlite3

from playwright.sync_api import expect


def add_candidates(tmp_path, keys):
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        for key in keys:
            db.execute(
                """INSERT INTO samples
                   SELECT tenant, ?, ?, turns, 98, 0.2, tags, chat, outputs, trace,
                          json_set(meta, '$.family', ?, '$.request_id', ?), revision,
                          created_at
                   FROM samples WHERE tenant='jc' AND id='MC-01'""",
                (key, "合成样本 " + key, key, "request-" + key),
            )


def preview_ids(page):
    with page.expect_response("**/api/reviews/preview") as sent:
        page.locator("[data-preview]").click()
    response = sent.value
    assert response.ok, response.text()
    samples = response.request.post_data_json["samples"]
    assert samples == [row["sample"] for row in response.json()["items"]]
    expect(page.locator(".rev-preview summary")).to_have_count(len(samples))
    page.locator(".rev-preview [data-close]").click()
    return samples


def test_detail_selection_keeps_exact_id_at_threshold(logged_page, fdg_url, tmp_path):
    page = logged_page(width=390)
    add_candidates(tmp_path, ["MC-03-A", "MC-03-B", "missing-A"])
    page.goto(fdg_url + "/#samples/MC-03")
    page.get_by_role("link", name="发起问卷评测").first.click()
    expect(page.locator(".rev-case")).to_have_count(3)
    chosen = page.locator("input[name=sample]:checked")
    expect(chosen).to_have_count(0)
    expect(page.locator("[data-preview]")).to_be_disabled()
    expect(page.locator("[data-target-note]")).to_contain_text("MC-03")
    expect(page.locator("[data-target-note]")).to_contain_text("未达阈值")
    page.locator("input[name=threshold]").fill("74")
    page.get_by_role("button", name="筛选", exact=True).click()
    expect(chosen).to_have_count(1)
    assert preview_ids(page) == ["MC-03"]
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    chosen.uncheck()
    with page.expect_response("**/api/reviews/candidates?*"):
        page.get_by_role("button", name="筛选", exact=True).click()
    expect(page.locator("[data-preview]")).to_be_disabled()
    page.reload()
    expect(page.locator("[data-preview]")).to_be_disabled()
    expect(chosen).to_have_count(0)
    page.goto(fdg_url + "/#reviews/missing")
    expect(page.locator("[data-target-note]")).to_contain_text("missing")
    expect(page.locator(".rev-case")).to_have_count(1)
    expect(chosen).to_have_count(0)
    expect(page.locator("[data-preview]")).to_be_disabled()


def test_bulk_selection_blocks_over_limit_and_recovers(logged_page, fdg_url, tmp_path):
    page = logged_page()
    add_candidates(tmp_path, [f"batch-{i:02d}" for i in range(51)])
    page.goto(fdg_url + "/#reviews")
    expect(page.locator("[data-preview]")).to_be_visible()
    page.locator("[name=q]").fill("batch-")
    page.get_by_role("button", name="筛选", exact=True).click()
    expect(page.locator(".rev-case")).to_have_count(51)
    page.locator("[data-all]").click()
    expect(page.locator("input[name=sample]:checked")).to_have_count(51)
    expect(page.locator("[data-preview]")).to_be_disabled()
    expect(page.locator(".rev-tally")).to_contain_text("最多 50 条")
    expect(page.locator(".rev-tally")).to_contain_text("取消 1 条")
    boxes = page.locator("input[name=sample]")
    for excluded in (1, 2):
        boxes.nth(excluded - 1).uncheck()
        assert preview_ids(page) == [f"batch-{i:02d}" for i in range(excluded, 51)]
    page.locator("[data-all]").click()
    expect(page.locator("[data-preview]")).to_be_disabled()
    page.get_by_role("button", name="清空选择", exact=True).click()
    expect(page.locator("input[name=sample]:checked")).to_have_count(0)
    expect(page.locator("[data-preview]")).to_be_disabled()
    assert (
        page.request.get(
            fdg_url + "/api/reviews/campaigns", headers={"X-Tenant": "jc"}
        ).json()["items"]
        == []
    )


def test_preview_and_retry_preserve_exact_selection(logged_page, fdg_url, tmp_path):
    page = logged_page()
    add_candidates(tmp_path, ["MC-01-A"])
    page.goto(fdg_url + "/#reviews/MC-01")
    expect(page.locator("input[name=sample]:checked")).to_have_count(1)
    page.locator("input[name=threshold]").fill("81")
    expect(page.locator("[data-preview]")).to_be_disabled()
    with page.expect_response("**/api/reviews/candidates?*"):
        page.get_by_role("button", name="筛选", exact=True).click()
    with page.expect_response("**/api/reviews/preview") as result:
        page.locator("[data-preview]").click()
    payload = result.value.request.post_data_json
    assert payload["samples"] == ["MC-01"]
    assert payload["threshold"] == 81
    digest = result.value.json()["digest"]
    captured = []

    def simulate_outage(route):
        captured.append(route.request.post_data_json)
        route.fulfill(status=503, json={"detail": "临时不可用"})

    page.route("**/api/reviews/campaigns", simulate_outage)
    for _ in range(2):
        with page.expect_response("**/api/reviews/campaigns") as attempt:
            page.locator("[data-send]").click()
        assert attempt.value.status == 503
        expect(page.locator("[data-send]")).to_be_enabled()
    assert captured[0] == captured[1]
    assert captured[0] == dict(
        payload, digest=digest, operation=captured[0]["operation"]
    )
    assert captured[0]["operation"]
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        assert db.execute("SELECT count(*) FROM rev_campaigns").fetchone()[0] == 0


def test_uncertainty_display_matches_independent_assignments(
    logged_page, fdg_url, tmp_path
):
    page = logged_page()
    add_candidates(tmp_path, ["edge-below", "edge-at"])
    with sqlite3.connect(tmp_path / "browser.sqlite3") as db:
        db.executemany(
            "UPDATE samples SET uncertainty=? WHERE tenant='jc' AND id=?",
            [(0.599, "edge-below"), (0.6, "edge-at")],
        )
    page.goto(fdg_url + "/#reviews")
    below = page.locator(".rev-case").filter(has_text="edge-below")
    exact = page.locator(".rev-case").filter(has_text="edge-at")
    expect(below.locator(".badge")).to_have_text("单人独立判断")
    expect(exact.locator(".badge")).to_have_text("双人独立判断")
    expect(below.locator(".rev-ranking b").last).to_have_text("0.599")
    expect(exact.locator(".rev-ranking b").last).to_have_text("0.60")
    page.goto(fdg_url + "/#dashboard")
    expect(page.get_by_text("0.599", exact=True)).to_be_visible()
    expect(page.get_by_text("0.60", exact=True).first).to_be_visible()
