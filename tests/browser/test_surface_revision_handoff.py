"""Old surface links must lead back to the verified case or a fresh review."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits
from tests.browser.test_surface_confirmation import (
    CONFIRM,
    DRAFT,
    KNOWN,
    cases,
    prepare,
)
from tests.browser.test_surface_receipt_handoff import MODE, OUT


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("recorded", [True, False])
def test_surface_revision_change_preserves_the_correct_case_or_fresh_review(
    logged_page, fdg_url, tmp_path, width, recorded
):
    page = logged_page(width=width)
    sid, ident = prepare(page, fdg_url, "CARD-25")
    url = fdg_url + "/api/surfaces/" + ident
    page.get_by_label("问题依据").fill(DRAFT)
    dbfile = tmp_path / "browser.sqlite3"

    def advance():
        with connect(dbfile, write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=2 WHERE tenant='jc' AND revision=1 AND id=?",
                    (sid,),
                ).rowcount
                == 1
            )

    if not recorded:
        advance()
    with (
        page.expect_response(url + "/actions") as action,
        page.expect_response(url + "/receipt") as receipt,
    ):
        button(page, CONFIRM).click()
    assert action.value.status == (200 if recorded else 409)
    row = receipt.value.json()
    assert row["source_revision"] == 1 and row["status"] == (
        "recorded" if recorded else "missing"
    )
    cid = row["case_id"]
    assert cases(tmp_path, sid) == ([(cid, DRAFT)] if recorded else [])
    if recorded:
        expect(page.locator("#surface")).to_contain_text("问题单已创建")
        advance()
    else:
        expect(page.get_by_label("未写入的问题依据")).to_have_value(DRAFT, timeout=2000)
    with page.expect_response(url) as old:
        page.reload()
    assert old.value.status == 409
    assert KNOWN not in old.value.text()
    host = page.locator("#surface")
    expect(host).to_contain_text("样本已从修订 1 更新至 2", timeout=2000)
    expect(host).not_to_contain_text(KNOWN)
    expect(button(page, CONFIRM)).to_have_count(0)
    expect(page.locator("#propose select[name=sample_id]")).to_have_value(sid)
    fits(page)
    name = OUT / f"round25-card-{MODE}-{'saved' if recorded else 'draft'}-{width}"
    name.parent.mkdir(parents=True, exist_ok=True)
    host.scroll_into_view_if_needed()
    page.screenshot(path=name.with_suffix(".png"), animations="disabled")
    if recorded:
        host.locator(f"a[href='#cases/{cid}']").click()
        expect(page.locator(".wb-view")).to_contain_text(DRAFT)
        page.reload()
        expect(page.locator(".wb-view")).to_contain_text(DRAFT)
    else:
        expect(host).to_contain_text("未查到原卡建单回执")
        expect(host.locator("a[href^='#cases/']")).to_have_count(0)
        with page.expect_response("**/api/agent/invoke") as fresh:
            button(page, "生成受控界面").click()
        assert fresh.value.ok and fresh.value.json()["id"] != ident
        expect(page.get_by_label("问题依据")).to_be_visible()
        expect(page.get_by_label("问题依据")).not_to_have_value(DRAFT)
    assert cases(tmp_path, sid) == ([(cid, DRAFT)] if recorded else [])
    with connect(dbfile) as db:
        n = db.execute(
            "SELECT count(*) FROM events WHERE tenant='jc' AND action='agent.confirm' AND resource=?",
            (ident,),
        ).fetchone()[0]
        assert n == int(recorded)
    summary = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()
    assert next(x for x in summary["portfolio"] if x["id"] == "jc")["open"] == n
    fits(page)
    name.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                sample=sid,
                card=ident,
                case=cid,
                source_revision=1,
                current_revision=2,
                old_get=409,
                confirmations=n,
                open=n,
                refreshed=True,
            ),
            indent=2,
        )
    )
