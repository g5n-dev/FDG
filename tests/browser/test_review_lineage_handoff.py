"""Follow an exact reissue through the visible activity list, even under a tied clock."""

import json

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_dashboard_review_handoff import DEST, MODE
from tests.browser.test_review_browser import claim, fits, launch, seal


def same_clock(page, path, original, count):
    with connect(path, write=True) as db:
        assert (
            db.execute(
                "UPDATE rev_campaigns SET created_at=? WHERE tenant='jc' AND creator='fde' AND title=?",
                (original["created_at"], original["title"]),
            ).rowcount
            == count
        )
    with page.expect_response("**/reviews/campaigns") as reread:
        page.reload()
    rows = reread.value.json()["items"]
    assert len(rows) == count
    assert {x["created_at"] for x in rows} == {original["created_at"]}
    assert {x["title"] for x in rows} == {original["title"]}
    expect(page.locator("[data-campaign]")).to_have_count(count)
    fits(page)
    return rows


def revoke(page):
    page.locator("[data-revoke-all]").click()
    page.get_by_role("button", name="确认撤回", exact=True).click()
    expect(page.locator("[data-withdraw]")).to_have_count(0)


@pytest.mark.parametrize("width", [390, 1440])
def test_identical_titles_select_exact_revision_and_return_to_origin(
    logged_page, fdg_url, tmp_path, width
):
    path = tmp_path / "browser.sqlite3"
    page = logged_page(width=width)
    page.goto(fdg_url + "/#reviews/MC-02")
    first = launch(page)
    ids = [first["id"]]
    for revision in (2, 3):
        with connect(path, write=True) as db:
            assert (
                db.execute(
                    "UPDATE samples SET revision=? WHERE tenant='jc' AND id='MC-02'",
                    (revision,),
                ).rowcount
                == 1
            )
        page.reload()
        expect(page.locator(".rev-delivery")).to_contain_text("题面已变化")
        revoke(page)
        expect(page.locator("[data-reissue]")).to_contain_text(
            f"MC-02 · v{revision - 1} → v{revision}"
        )
        current = launch(page)
        assert current["items"][0]["revision"] == revision
        ids.append(current["id"])
    assert len(set(ids)) == 3
    rows = same_clock(page, path, first, 3)
    DEST.mkdir(parents=True, exist_ok=True)
    artifact = DEST / f"round32-versions-{MODE}-{width}"
    page.screenshot(
        path=artifact.with_suffix(".png"), full_page=True, animations="disabled"
    )
    labels = page.locator("[data-campaign]").all_inner_texts()
    assert len(set(labels)) == 3, labels
    assert [x["id"] for x in rows] == list(reversed(ids))
    selected = page.locator("[data-campaign][aria-pressed=true]")

    def confirm(n):
        expect(selected).to_contain_text(f"MC-02 v{n}")
        assert selected.evaluate("""button => {
            const list=button.closest('.rev-campaigns').getBoundingClientRect();
            const row=button.getBoundingClientRect();
            return row.top>=list.top && row.bottom<=list.bottom;
        }"""), "选中的活动被列表裁切"
        expect(page.locator(".rev-checks")).to_contain_text(f"v{n}")
        expect(page.locator("[data-link]")).to_have_count(int(n == 3))
        assert page.url.endswith("#reviews/progress/" + ids[n - 1])
        if n < 3:
            expect(selected).to_contain_text("已转新版")
            expect(
                page.locator("[data-withdraw],[data-move],[data-remind]")
            ).to_have_count(0)
        fits(page)

    confirm(3)
    for n in (2, 1):
        page.get_by_role("button", name="返回原活动").click()
        confirm(n)
    page.reload()
    confirm(1)
    for n in (2, 3):
        page.get_by_role("button", name="查看新版活动").click()
        confirm(n)
    for n in (2, 3):
        page.locator("[data-campaign]").filter(has_text=f"MC-02 v{n}").click()
        confirm(n)
    active = next(x for x in rows if x["id"] == ids[-1])
    expert = logged_page(active["packets"][0]["expert"], width=width)
    expert.goto(fdg_url + "/#tasks")
    doc = claim(expert)
    assert len(doc["questions"]) == 1 and doc["questions"][0]["draft"] == {}
    assert not any(
        label in json.dumps(doc, ensure_ascii=False)
        for label in [*ids, first["title"], "MC-02"]
    )
    expert.locator("[data-cite]").first.click()
    expert.locator("[data-answer='0']").fill("尚未确认")
    expert.locator("[data-reason]").fill("受理申请并不能证明已经约到专员。")
    seal(expert)
    code = expert.locator(".rev-receipt code").inner_text()
    expert.reload()
    expect(expert.locator(".rev-receipt code")).to_have_text(code)
    page.reload()
    expect(selected).to_contain_text("1 / 1")
    expect(page.locator(".rev-checks")).to_contain_text("待复核")
    with connect(path) as db:
        received = [
            tuple(x)
            for x in db.execute(
                "SELECT campaign,status,receipt FROM rev_packets WHERE tenant='jc' ORDER BY rowid"
            )
        ]
        assert received == [
            (ids[0], "revoked", None),
            (ids[1], "revoked", None),
            (ids[2], "submitted", code),
        ]
    queue = page.request.get(
        fdg_url + "/api/dashboard", headers={"X-Tenant": "jc"}
    ).json()["review_work"]
    assert queue["pending"] == queue["shortfall"] == 0 and queue["submitted"] == 1
    artifact.with_suffix(".json").write_text(
        json.dumps(
            {
                "tenant": "jc",
                "mode": MODE,
                "width": width,
                "activity_ids": ids,
                "question": "MC-02",
                "versions": [1, 2, 3],
                "same_timestamp": True,
                "unique_rows": len(set(labels)),
                "returned": [2, 1],
                "forward": [2, 3],
                "selected": [2, 3],
                "statuses": [x[1] for x in received],
                "receipt_reloaded": True,
                "pending": queue["pending"],
                "submitted": queue["submitted"],
                "shortfall": queue["shortfall"],
            },
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_same_revision_relaunches_stay_distinguishable_without_false_parent(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    ids = []
    for n in range(3):
        if ids:
            expect(page).to_have_url(fdg_url + "/#reviews/progress/" + ids[-1])
        # A fresh visit to the original sample must reopen the composer,
        # even when the progress page pinned its own URL with replaceState.
        page.goto(fdg_url + "/#reviews/MC-02")
        expect(page.locator("#rev-title")).to_be_visible()
        page.locator("#rev-title").fill("同一原题独立发起")
        current = launch(page)
        ids.append(current["id"])
        if n < 2:
            revoke(page)
    rows = same_clock(page, tmp_path / "browser.sqlite3", current, 3)
    assert not any(x.get("reissued_from") or x.get("reissued_to") for x in rows)
    labels = page.locator("[data-campaign]").all_inner_texts()
    assert len(set(labels)) == 3, labels
    assert [x["id"] for x in rows] == list(reversed(ids))
    for cid in ids:
        row = page.locator("[data-campaign]").filter(has_text=cid[-8:])
        expect(row).to_contain_text("MC-02 v1")
        row.click()
        expect(row).to_have_attribute("aria-pressed", "true")
        assert page.url.endswith(cid)
        expect(page.locator("[data-original],[data-reissued]")).to_have_count(0)
        expect(page.locator("[data-link]")).to_have_count(int(cid == ids[-1]))
        fits(page)
