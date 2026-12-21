"""Reconcile the submitted explanation, not just the existence of a shared card."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_surface_confirmation import CONFIRM, DRAFT, cases, prepare
from tests.test_dashboard_review_closure import add_manager

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
MODE = os.getenv("FDG_TEST_FRONTEND", "native")
ALTERNATE = "第二位复核人发现回复时回执尚不可见，需要追查。"


def capture(page, tag, width):
    fits(page)
    OUT.mkdir(parents=True, exist_ok=True)
    page.screenshot(
        path=OUT / f"round17-surface-{MODE}-{tag}-{width}.png",
        full_page=True,
        animations="disabled",
    )


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("peer", ["fde", "second-fde"])
def test_shared_proposal_preserves_unrecorded_reason_after_another_confirmation(
    logged_page, fdg_url, tmp_path, width, peer
):
    with connect(tmp_path / "browser.sqlite3", write=True) as db:
        add_manager(db)
    first = logged_page(width=width)
    sid, ident = prepare(first, fdg_url, "SHARED-1701")
    other = logged_page(peer, width=width)
    other.goto(fdg_url + "/#ai/" + ident)
    other.get_by_label("问题依据").fill(ALTERNATE)
    first.get_by_label("问题依据").fill(DRAFT)
    base = fdg_url + "/api/surfaces/" + ident
    with first.expect_response(base + "/actions") as created:
        button(first, CONFIRM).click()
    assert created.value.ok
    cid = created.value.json()["case_id"]
    expect(first.locator("#surface")).to_contain_text("问题单已创建")
    with other.expect_response(base + "/actions") as rejected:
        button(other, CONFIRM).click()
    assert rejected.value.status == 409
    card = other.locator("#surface")
    expect(card).to_contain_text("本次依据未写入", timeout=1900)
    expect(card).not_to_contain_text("问题单已创建")
    expect(card).to_contain_text("另一位成员" if peer != "fde" else "另一份依据")
    expect(other.get_by_label("未写入的问题依据")).to_have_value(ALTERNATE)
    expect(button(other, CONFIRM)).to_have_count(0)
    assert cases(tmp_path, sid) == [(cid, DRAFT)]
    capture(other, peer, width)
    card.locator(f"a[href='#cases/{cid}']").click()
    expect(other.locator(".wb-view")).to_contain_text(DRAFT)
    other.reload()
    expect(other.locator(".wb-view")).to_contain_text(DRAFT)
    expect(other.locator(".wb-view")).not_to_contain_text(ALTERNATE)
    stats = other.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(t for t in stats["portfolio"] if t["id"] == "jc")["open"] == 1
    assert [c["id"] for c in stats["cases"]] == [cid]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert [
            tuple(r)
            for r in db.execute(
                "SELECT actor,version,note FROM case_updates WHERE case_id=? AND tenant='jc'",
                (cid,),
            )
        ] == [("fde", 1, DRAFT)]
        assert (
            db.execute(
                "SELECT COUNT(*) FROM events WHERE tenant='jc' AND resource=? AND action='agent.confirm'",
                (ident,),
            ).fetchone()[0]
            == 1
        )
    other.goto(fdg_url + "/#ai/" + ident)
    expect(card.locator(f"a[href='#cases/{cid}']")).to_be_visible()
    if peer != "fde":
        expect(card).to_contain_text("另一位成员")
    (OUT / f"round17-surface-{MODE}-{peer}-{width}.json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                sample=sid,
                surface=ident,
                case=cid,
                winner="fde",
                reader=peer,
                conflict=rejected.value.status,
                open_cases=1,
                case_updates=1,
                confirmations=1,
                second_reason_persisted=False,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_confirmation_and_uncertain_receipt_only_retry_read(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    sid, ident = prepare(page, fdg_url, "LOST-1702")
    base = fdg_url + "/api/surfaces/" + ident
    sent = []

    def lost(route):
        saved = route.fetch()
        assert saved.ok
        sent.append(saved.json()["case_id"])
        route.fulfill(status=503, json={"detail": "合成丢响应"})

    page.route(base + "/actions", lost)
    page.route(
        base + "/receipt",
        lambda r: r.fulfill(status=503, json={"detail": "模拟首次回查失败"}),
        times=1,
    )
    page.get_by_label("问题依据").fill(DRAFT)
    button(page, CONFIRM).click()
    check = button(page, "重新核对状态")
    expect(check).to_be_visible(timeout=2000)
    expect(page.locator("#surface")).not_to_contain_text("问题单已创建")
    expect(button(page, CONFIRM)).to_have_count(0)
    capture(page, "uncertain", width)
    with page.expect_response(base + "/receipt") as received:
        check.click()
    assert received.value.json()["status"] == "recorded"
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    assert len(sent) == 1 and cases(tmp_path, sid) == [(sent[0], DRAFT)]


@pytest.mark.parametrize("width", [390, 1440])
def test_pasted_explanation_confirms_the_trimmed_case_once(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    sid, ident = prepare(page, fdg_url, "PASTE-R17")
    page.get_by_label("问题依据").fill("  " + DRAFT + "\n")
    with page.expect_response(
        fdg_url + "/api/surfaces/" + ident + "/receipt"
    ) as response:
        button(page, CONFIRM).click()
    check = response.value.json()
    assert check["status"] == "recorded"
    expect(page.locator("#surface")).to_contain_text("问题单已创建")
    expect(page.locator("#surface")).not_to_contain_text("本次依据未写入")
    assert cases(tmp_path, sid) == [(check["case_id"], DRAFT)]
    page.reload()
    expect(page.locator("#surface a[href^='#cases/']")).to_be_visible()
    assert cases(tmp_path, sid) == [(check["case_id"], DRAFT)]


@pytest.mark.parametrize("width", [390, 1440])
def test_stalled_surface_write_and_receipt_recover_without_another_confirmation(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    sid, ident = prepare(page, fdg_url, "STALLED-41")
    base = fdg_url + "/api/surfaces/" + ident
    page.clock.install()
    sent, held, reads, cancelled = [], [], [], []
    page.on(
        "request",
        lambda r: reads.append(r.method) if r.url == base + "/receipt" else None,
    )
    page.on(
        "requestfailed",
        lambda r: (
            cancelled.append(r.url.rsplit("/", 1)[-1])
            if r.url.startswith(base + "/")
            else None
        ),
    )

    def stall(route):
        response = route.fetch()
        assert response.ok
        sent.append(response.json()["case_id"])
        held.append(route)
        page.evaluate("console.debug('surface-write-committed')")

    def capture_step(tag):
        if folder := os.environ.get("FDG_SURFACE_SHOTS"):
            fits(page)
            page.screenshot(
                path=Path(folder) / f"{MODE}-{width}-{tag}.png",
                full_page=True,
                animations="disabled",
            )

    def stall_read(route):
        held.append(route)
        page.evaluate("console.debug('surface-read-held')")

    page.route(base + "/actions", stall)
    page.route(base + "/receipt", stall_read, times=1)
    page.get_by_label("问题依据").fill(DRAFT)
    with page.expect_console_message(
        lambda msg: msg.text == "surface-write-committed", timeout=4000
    ):
        button(page, CONFIRM).click()
    expect(button(page, CONFIRM)).to_be_disabled()
    assert len(sent) == 1 and cases(tmp_path, sid) == [(sent[0], DRAFT)]
    cid = sent[0]
    with (
        page.expect_event(
            "requestfailed",
            predicate=lambda r: r.url == base + "/actions",
            timeout=4000,
        ),
        page.expect_console_message(
            lambda msg: msg.text == "surface-read-held", timeout=4000
        ),
    ):
        page.clock.fast_forward(20000)
    card = page.locator("#surface")
    capture_step("pending")
    expect(card).to_contain_text("正在核对最新证据和建单回执", timeout=1800)
    assert reads == ["POST"] and len(held) == 2
    with page.expect_event(
        "requestfailed", predicate=lambda r: r.url == base + "/receipt", timeout=4000
    ):
        page.clock.fast_forward(20000)
    retry = button(page, "重新核对状态")
    expect(retry).to_be_visible(timeout=1800)
    expect(card).not_to_contain_text("问题单已创建")
    expect(button(page, CONFIRM)).to_have_count(0)
    assert cancelled == ["actions", "receipt"]
    capture_step("uncertain")
    with page.expect_response(base + "/receipt") as checked:
        retry.focus()
        page.keyboard.press("Enter")
    receipt = checked.value.json()
    assert receipt["case_id"] == cid and receipt["status"] == "recorded"
    expect(card).to_contain_text("问题单已创建")
    capture_step("recorded")
    page.reload()
    card.locator(f"a[href='#cases/{cid}']").click()
    expect(page.locator(".wb-view")).to_contain_text(DRAFT)
    assert reads == ["POST", "POST"] and sent == [cid]
    assert cases(tmp_path, sid) == [(cid, DRAFT)]
    with connect(tmp_path / "browser.sqlite3") as db:
        assert (
            db.execute(
                "SELECT count(*) FROM case_updates WHERE tenant='jc' AND case_id=?",
                (cid,),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='jc' AND action='agent.confirm' AND resource=?",
                (ident,),
            ).fetchone()[0]
            == 1
        )
    if folder := os.environ.get("FDG_SURFACE_SHOTS"):
        (Path(folder) / f"{MODE}-{width}.json").write_text(
            json.dumps(
                {
                    "sample": sid,
                    "surface": ident,
                    "case": cid,
                    "tenant": "jc",
                    "role": "fde",
                    "writes": len(sent),
                    "reads": len(reads),
                    "cancelled": cancelled,
                    "status": receipt["status"],
                    "updates": 1,
                    "confirmations": 1,
                    "width": width,
                    "mode": MODE,
                },
                indent=2,
            )
        )
