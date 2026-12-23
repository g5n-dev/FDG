"""Device handoff must never attribute a different sealed answer to this tab."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_review_browser import claim, fill, fits, launch


def capture(page, tag):
    root = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
    root.mkdir(parents=True, exist_ok=True)
    mode = os.getenv("FDG_TEST_FRONTEND", "native")
    page.screenshot(path=root / f"round11-review-{mode}-{tag}.png", full_page=True)
    fits(page)


def begin(logged_page, fdg_url):
    fde = logged_page()
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    first = logged_page("expert1", width=390)
    claim(first)
    fill(first, "周六")
    first.locator("[data-next]").click()
    expect(first.locator("[data-final]")).to_be_visible()
    return fde, campaign, first


@pytest.mark.parametrize("surface", [False, True])
def test_seal_from_another_device_never_confirms_this_tabs_answers(
    logged_page, fdg_url, tmp_path, surface
):
    fde, campaign, first = begin(logged_page, fdg_url)
    if surface:
        first.locator("[data-inspect-surface]").click()
        first.locator('[data-bound="field0"]').fill("周一")
    second = logged_page("expert1", width=1440)
    second.locator("[data-open]").first.click()
    expect(second.locator("[data-answer='0']")).to_have_value("周六")
    second.locator("[data-answer='0']").fill("周日")
    second.locator("[data-next]").click()
    second.locator("[data-final]").click()
    code = second.locator(".rev-receipt code").inner_text()
    assert code.startswith("R-")
    with first.expect_response(
        "**/surface/actions" if surface else "**/submit"
    ) as reply:
        first.locator("[data-seal-surface]" if surface else "[data-final]").click()
    assert reply.value.status == 409
    expect(first.locator("body")).to_contain_text("本页答案未被采用", timeout=1800)
    expect(first.get_by_text("答卷已封存", exact=True)).to_have_count(0)
    expect(first.locator(".rev-receipt code")).to_have_text(code)
    expect(first.locator("[data-answer],[data-bound],[data-final]")).to_have_count(0)
    capture(first, "surface-conflict-390" if surface else "conflict-390")
    first.reload()
    expect(first.locator(".rev-receipt code")).to_have_text(code)
    fde.locator("[data-refresh]").click()
    expect(fde.locator("tbody")).to_contain_text("1 / 2")
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            """SELECT p.receipt,x.answer FROM rev_packets p JOIN rev_slots x
            ON x.tenant=p.tenant AND x.packet=p.id WHERE p.tenant='jc' AND p.campaign=? AND p.status='submitted'""",
            (campaign["id"],),
        ).fetchall()
        assert len(rows) == 1 and rows[0][0] == code
        assert json.loads(rows[0][1])["expected"]["日期"] == "周日"


@pytest.mark.parametrize("surface", [False, True])
def test_review_seal_rechecks_interrupted_receipt_without_another_write(
    logged_page, fdg_url, surface
):
    _, _, page = begin(logged_page, fdg_url)
    if surface:
        page.locator("[data-inspect-surface]").click()
        page.locator('[data-bound="field0"]').fill("周日")
    written = []
    checks = []

    def interrupt_write(route):
        result = route.fetch()
        assert result.ok
        data = result.json()
        written.append((data["receipt"] if surface else data)["receipt"])
        route.fulfill(status=503, json={"detail": "合成写后中断"})

    def interrupt_read(route):
        checks.append(route.request.post_data_json)
        if len(checks) == 1:
            route.fulfill(status=503, json={"detail": "合成回查中断"})
        else:
            route.continue_()

    page.route("**/surface/actions" if surface else "**/submit", interrupt_write)
    page.route("**/receipt-check", interrupt_read)
    page.locator("[data-seal-surface]" if surface else "[data-final]").click()
    expect(page.locator(".rev-error").first).to_contain_text("核对封存结果")
    expect(page.locator(".rev-receipt code")).to_have_count(0)
    if surface:
        expect(page.locator('[data-bound="field0"]')).to_be_disabled()
    page.get_by_role("button", name="核对封存结果").click()
    expect(page.get_by_text("答卷已封存", exact=True)).to_be_visible()
    expect(page.locator(".rev-receipt code")).to_have_text(written[0])
    assert len(written) == 1 and len(checks) == 2 and checks[0] == checks[1]


def test_saved_sheet_resumes_on_another_device_and_two_reassignments_start_clean(
    logged_page, fdg_url, tmp_path
):
    fde, campaign, first = begin(logged_page, fdg_url)
    token = first.url
    first.close()
    second = logged_page("expert1", width=1440)
    second.goto(token)
    expect(second.locator("[data-answer='0']")).to_have_value("周六")
    expect(second.locator(".rev-citation")).to_have_count(1)
    capture(second, "resumed-1440")
    current = second
    for previous, replacement in [("expert1", "expert3"), ("expert3", "expert4")]:
        index = next(
            i for i, p in enumerate(campaign["packets"]) if p["expert"] == previous
        )
        fde.locator(f"[data-withdraw='{index}']").click()
        fde.locator(".rev-modal [data-confirm]").click()
        expect(fde.locator(".rev-delivery").nth(index)).to_contain_text("已撤回")
        with current.expect_response("**/draft") as stale:
            current.locator("[data-exit]").click()
        assert stale.value.status == 404
        expect(current.locator("body")).to_contain_text("停止访问")
        expect(current.locator("[data-answer],[data-cite]")).to_have_count(0)
        capture(current, f"revoked-{previous}")
        fde.locator(f"[data-move='{index}']").click()
        fde.locator(".rev-modal select").select_option(replacement)
        with fde.expect_response(
            lambda r: r.request.method == "GET" and r.url.endswith("/reviews/campaigns")
        ) as read:
            fde.locator(".rev-modal [data-confirm]").click()
        campaign = read.value.json()["items"][0]
        assert campaign["effective_packets"] == 2 and campaign["received"] == 0
        assert campaign["packets"][index]["status"] == "replaced"
        assert "token" not in campaign["packets"][index]
        current.reload()
        expect(current.locator("body")).to_contain_text("暂时无法打开")
        current = logged_page(replacement, width=390)
        item = claim(current)["questions"][0]
        assert item["draft"] == {}
        expect(current.locator("[data-answer='0']")).to_have_value("")
        expect(current.locator(".rev-citation")).to_have_count(0)
        fill(current, "周日")
        expect(current.locator("[data-status]")).to_have_text("草稿已保存")
    current.locator("[data-next]").click()
    current.locator("[data-final]").click()
    code = current.locator(".rev-receipt code").inner_text()
    current.reload()
    expect(current.locator(".rev-receipt code")).to_have_text(code)
    fde.locator("[data-refresh]").click()
    expect(fde.locator("tbody")).to_contain_text("1 / 2")
    with connect(tmp_path / "browser.sqlite3") as db:
        statuses = {
            r[0]: (r[1], r[2])
            for r in db.execute(
                "SELECT expert,status,receipt FROM rev_packets WHERE tenant='jc'"
            )
        }
        assert statuses == {
            "expert1": ("replaced", None),
            "expert2": ("invited", None),
            "expert3": ("replaced", None),
            "expert4": ("submitted", code),
        }


@pytest.mark.parametrize("surface", [False, True])
def test_review_precommit_failure_keeps_answers_for_explicit_retry(
    logged_page, fdg_url, tmp_path, surface
):
    _, _, page = begin(logged_page, fdg_url)
    if surface:
        page.locator("[data-inspect-surface]").click()
        page.locator('[data-bound="field0"]').fill("周日")
    writes = []

    def interrupt(route):
        writes.append(route.request.post_data_json)
        if len(writes) == 1:
            route.fulfill(status=503, json={"detail": "合成写入前中断"})
        else:
            route.continue_()

    page.route("**/surface/actions" if surface else "**/submit", interrupt)
    button = page.locator("[data-seal-surface]" if surface else "[data-final]")
    with page.expect_response("**/receipt-check") as lookup:
        button.click()
    assert lookup.value.json() == {"submission": "missing"}
    expect(page.locator(".rev-error").first).to_contain_text("合成写入前中断")
    expect(page.locator(".rev-receipt code")).to_have_count(0)
    if surface:
        expect(page.locator('[data-bound="field0"]')).to_have_value("周日")
        expect(page.locator('[data-bound="field0"]')).to_be_enabled()
    else:
        expect(page.locator(".rev-result")).to_contain_text("周六")
    assert len(writes) == 1
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM rev_packets WHERE status='submitted'"
            ).fetchone()[0]
            == 0
        )
    button.click()
    expect(page.get_by_text("答卷已封存", exact=True)).to_be_visible()
    assert len(writes) == 2
    if surface:
        assert writes[0]["action"]["context"] == writes[1]["action"]["context"]
    else:
        assert writes[0] == writes[1]


@pytest.mark.parametrize(
    ("stage", "width"), [("claim", 390), ("resume", 1440), ("surface", 390)]
)
def test_late_review_material_cannot_reopen_an_outdated_sheet(
    logged_page, fdg_url, tmp_path, stage, width
):
    from tests.test_review_evidence_closure import change

    fde = logged_page(width=width)
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    packet = campaign["packets"][0]
    expert = logged_page(packet["expert"], width=width)
    if stage == "claim":
        expert.locator("[data-open]").first.click()
        trigger, url = "[data-claim]", "**/invite/*/claim"
    else:
        claim(expert)
        fill(expert, "周六")
        expert.locator("[data-next]").click()
        expect(expert.locator("[data-final]")).to_be_visible()
        if stage == "resume":
            expert.close()
            expert = logged_page(packet["expert"], width=width)
            trigger, url = "[data-open]", "**/api/reviews/invite/*"
        else:
            trigger, url = "[data-inspect-surface]", "**/invite/*/surface"

    held = []

    def pause(route):
        held.append(route)
        expert.evaluate("document.body.dataset.reviewHeld = 1")

    # Releasing the held response immediately starts a fresh access check.
    # Avoid tearing down interception until the real status read completes.
    expert.route("**/invite/*/status", lambda route: route.fallback())
    expert.route(url, pause, times=1)
    expert.locator(trigger).first.click()
    expect(expert.locator("body")).to_have_attribute("data-review-held", "1")
    (route,) = held
    old = route.fetch()
    assert old.ok
    if stage == "surface":
        assert old.json()["message"]["createSurface"]["components"]
    else:
        assert old.json()["questions"][0]["messages"]
    db_path = tmp_path / "browser.sqlite3"
    if stage == "resume":
        with connect(db_path, write=True) as db:
            change(db)
    else:
        fde.locator('[data-move="0"]').click()
        fde.locator(".rev-modal select").select_option("expert3")
        with fde.expect_response("**/actions") as move:
            fde.locator(".rev-modal [data-confirm]").click()
        assert move.value.json() == {"count": 1}

    expert.evaluate("""() => {
        window.renderedOldSheet = false;
        const stale = '[data-answer], [data-bound], [data-seal-surface]';
        new MutationObserver(records => {
            for (const record of records) for (const node of record.addedNodes) {
                if (node.matches?.(stale) || node.querySelector?.(stale))
                    window.renderedOldSheet = true;
            }
        }).observe(document.body, {subtree:true, childList:true});
    }""")
    route.fulfill(response=old)
    expert.locator("[data-answer],[data-bound],[data-back]").first.wait_for()
    assert not expert.evaluate("window.renderedOldSheet")
    expect(expert.get_by_text("此答卷已停止访问", exact=True)).to_be_visible()
    expect(expert.locator("[data-final],[data-seal-surface],.rev-quote")).to_have_count(
        0
    )
    fits(expert)
    expert.locator("[data-back]").click()
    expect(expert.locator("[data-open]:enabled")).to_have_count(0)
    expect(expert.get_by_role("heading", name="我的问卷", exact=True)).to_be_visible()
    with connect(db_path) as db:
        row = db.execute(
            "SELECT status,receipt FROM rev_packets WHERE tenant='jc' AND id=? AND campaign=?",
            (packet["id"], campaign["id"]),
        ).fetchone()
        assert row[0] == ("started" if stage == "resume" else "replaced")
        assert row[1] is None


def test_claim_check_interrupted_recovers_without_claiming_twice(
    logged_page, fdg_url, tmp_path
):
    fde = logged_page()
    fde.goto(fdg_url + "/#reviews/MC-01")
    campaign = launch(fde)
    packet = campaign["packets"][0]
    expert = logged_page(packet["expert"], width=390)
    expert.locator("[data-open]").first.click()
    expect(expert.locator("[data-claim]")).to_be_enabled()
    calls = []
    expert.on(
        "request",
        lambda r: calls.append(r.method) if r.url.endswith("/claim") else None,
    )
    expert.route(
        "**/invite/*/status",
        lambda r: r.fulfill(status=503, json={"detail": "合成状态回读中断"}),
        times=1,
    )
    with expert.expect_response("**/claim") as original:
        expert.locator("[data-claim]").click()
    assert original.value.ok
    retry = expert.get_by_role("button", name="重新核对问卷", exact=True)
    expect(retry).to_be_visible(timeout=2500)
    expect(expert.locator("[data-answer],[data-claim],.rev-quote")).to_have_count(0)
    retry.click()
    cite = expert.locator("[data-cite]").first
    expect(cite).to_be_visible()
    bounds = cite.bounding_box()
    assert min(bounds["width"], bounds["height"]) >= 40
    fill(expert, "周日")
    expert.locator("[data-next]").click()
    expert.locator("[data-final]").click()
    code = expert.locator(".rev-receipt code").inner_text()
    assert code.startswith("R-") and calls == ["POST"]
    expert.reload()
    expect(expert.locator(".rev-receipt code")).to_have_text(code)
    with fde.expect_response("**/reviews/campaigns") as read:
        fde.reload()
    (report,) = read.value.json()["items"]
    assert report["id"] == campaign["id"] and report["received"] == 1
    expect(fde.locator(".rev-checks")).to_contain_text("1 / 2")
    with connect(tmp_path / "browser.sqlite3") as db:
        result = db.execute(
            """SELECT p.expert,p.status,p.receipt,x.answer FROM rev_packets p
            JOIN rev_slots x ON p.tenant=x.tenant AND p.id=x.packet
            WHERE p.tenant='jc' AND p.campaign=? AND p.id=?""",
            (campaign["id"], packet["id"]),
        ).fetchall()
        (row,) = result
        assert tuple(row[:3]) == (packet["expert"], "submitted", code)
        assert json.loads(row[3])["expected"]["日期"] == "周日"
