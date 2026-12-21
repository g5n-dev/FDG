"""Two snapshots with the same business key must never exchange their result receipts."""

import json
import os
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.browser.test_cap_browser import button, fits, go
from tests.browser.test_result_access import grant, setup, tenant
from tests.test_capabilities import TIME, PENDING


@pytest.mark.parametrize("width", [390, 1440])
def test_repair_result_link_then_resume_the_original_supplement(
    logged_page, fdg_url, tmp_path, width
):
    admin = logged_page("admin", width=width)
    tenant(admin, fdg_url)
    grant(tmp_path)
    source = setup(admin, fdg_url)
    p = logged_page(width=width)
    tenant(p, fdg_url)
    dbfile = tmp_path / "browser.sqlite3"
    target = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
    target.mkdir(parents=True, exist_ok=True)
    dest = (
        target
        / f"round28-result-{os.environ.get('FDG_TEST_FRONTEND', 'native')}-{width}"
    )

    def inspect(row):
        go(p, fdg_url, "connections", "数据接入与工具")
        p.locator("#cap-source select[name=target]").select_option(source)
        p.get_by_label("数据内容").fill(json.dumps([row], ensure_ascii=False))
        with p.expect_response("**/imports/preview") as response:
            button(p, "探测字段").click()
        assert response.value.ok and response.value.json()["preview_digest"]
        p.locator("#cap-confirm").check()

    def submit(status=200):
        with p.expect_response("**/imports/commit") as response:
            button(p, "保存到样本库").click()
        assert response.value.status == status
        if status == 200:
            expect(p.get_by_role("heading", name="证据关系")).to_be_visible()
        return response.value.json()

    item = dict(
        request_id="CROSS-28",
        user="预约",
        reply="已预约成功。",
        environment="test",
        replied_at=TIME,
        events=[],
    )
    inspect(item)
    one = submit()
    sid = one["first_sample"]
    expect(p.locator("[data-result-check]")).to_contain_text("未知")
    with p.expect_download() as dl:
        button(p, "下载补证清单").click()
    (fill,) = json.loads(dl.value.path().read_text())
    assert (
        fill["sample_id"] == sid
        and fill["environment"] == "test"
        and fill["sample_revision"] == 1
    )
    fill["events"] = [PENDING]
    inspect(dict(item, events=[dict(PENDING, status="CONFIRMED")]))
    other = submit()
    expect(p.locator("[data-result-check]")).to_contain_text("已确认")
    assert other["id"] != one["id"] and other["first_sample"] != sid

    def bind(to):
        with connect(dbfile, write=True) as db:
            assert (
                db.execute(
                    "UPDATE cap_links SET sample=? WHERE tenant='hl' AND batch=? AND request_id='CROSS-28'",
                    (to, one["id"]),
                ).rowcount
                == 1
            )

    inspect(fill)
    bind(other["first_sample"])
    submit(409)
    expect(p.locator("[data-cap-errors]")).to_contain_text("关联")
    expect(p.locator("#cap-preview")).to_be_empty()
    fits(p)
    bind(sid)
    button(p, "探测字段").click()
    p.locator("#cap-confirm").check()
    result = submit()
    assert (
        result["supplement"]
        and result["id"] == one["id"]
        and result["first_sample"] == sid
    )
    p.reload()
    expect(p.locator("[data-result-check]")).to_contain_text("待确认")
    expect(p.locator("[name=selected]")).to_have_value(sid)
    fits(p)
    p.screenshot(path=dest.with_suffix(".png"), full_page=True)
    p.goto(fdg_url + "/#ontology/batch/" + other["id"])
    expect(p.locator("[name=selected]")).to_have_value(other["first_sample"])
    expect(p.locator("[data-result-check]")).to_contain_text("已确认")
    with connect(dbfile) as db:
        assert (
            db.execute(
                "SELECT count(*) FROM events WHERE tenant='hl' AND action='result.supplement' AND resource=?",
                (sid,),
            ).fetchone()[0]
            == 1
        )
        assert (
            db.execute(
                "SELECT count(*) FROM cap_imports WHERE tenant='hl' AND target=?",
                (source,),
            ).fetchone()[0]
            == 2
        )
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="hl",
                role="fde",
                environment="test",
                source=source,
                request="CROSS-28",
                replied_at=TIME,
                revision=1,
                original=one["id"],
                other=other["id"],
                responses=[409, 200],
                supplements=1,
                reloaded=True,
                original_status="PENDING",
                other_status="CONFIRMED",
                real_messages=0,
            ),
            indent=2,
        )
    )
