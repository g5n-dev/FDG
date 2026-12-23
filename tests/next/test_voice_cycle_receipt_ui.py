"""A start/close response alone is insufficient, even after a page reload."""

import json
from pathlib import Path

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.next.test_voice_contract_ui import import_followup, link

OUT = Path(__file__).resolve().parents[2] / "artifacts/intent-depth"
TITLE = "核实出库与回访状态后再答复。"
START = "冻结基线并启动复测"
CLOSE = "确认结束复测"


def prepare(page, fdg_url):
    open_demo(page, fdg_url)
    link(page, "整改复测").click()
    page.get_by_label("已实施的调优措施").fill(TITLE)
    page.get_by_label("最少新增可判通话数").fill("1")
    expect(button(page, START)).to_be_enabled()
    # Leave interception active when the one-shot acknowledgement ends.
    # A later one-shot receipt failure still takes precedence over fallback.
    page.route("**/cycles/receipt", lambda route: route.fallback())


def hit(page, label, suffix):
    with page.expect_response(
        lambda r: r.request.method == "POST" and r.url.endswith(suffix)
    ) as ack:
        button(page, label).click()
    assert ack.value.request.headers["x-tenant"] == "jc"
    return ack.value


def stored(path):
    with connect(path) as db:
        return [
            tuple(r)
            for r in db.execute(
                "SELECT id,closed_at FROM voice_cycles WHERE tenant='jc' ORDER BY rowid"
            )
        ]


@pytest.mark.parametrize("width", [390, 1440])
@pytest.mark.parametrize("phase", ["start", "close"])
def test_voice_cycle_unwritten_ack_is_not_a_success(
    logged_page, fdg_url, tmp_path, width, phase
):
    page = logged_page(width=width)
    prepare(page, fdg_url)
    db = tmp_path / "browser.sqlite3"
    path = "/cycles"
    if phase == "close":
        original = hit(page, START, path).json()
        path = "/cycles/" + original["id"] + "/close"
        page.get_by_text("结束本次复测", exact=True).click()
    before = stored(db)
    attempts = []

    def unwritten(route):
        if route.request.method != "POST":
            return route.continue_()
        attempts.append(route.request.post_data_json)
        fake = {
            "id": "cycle_synthetic_unwritten",
            "active": True,
            "action": TITLE,
            "min_new_calls": 1,
        }
        if phase == "close":
            fake = {**original, "active": False, "closed_at": "2026-12-19T09:00:00Z"}
        route.fulfill(status=200, json=fake)

    page.route("**" + path, unwritten, times=1)
    label = START if phase == "start" else CLOSE
    response = hit(page, label, path)
    assert response.ok and len(attempts) == 1 and stored(db) == before
    notice = page.locator("#notice .success")
    # 2400ms is deliberate: a forged "unwritten" receipt must surface its error
    # promptly. Widening it would weaken the check, so keep the budget and
    # report what the page actually holds when nothing appears in time (PR run
    # 50886286138, [start-390]).
    try:
        expect(page.locator("main [role=alert]").or_(notice).first).to_be_visible(
            timeout=2400
        )
    except AssertionError:
        print(
            f"\n[cycle] no alert within 2400ms for phase={phase!r}; "
            f"url={page.url!r}; alerts={page.locator('main [role=alert]').count()}; "
            f"success_notice={notice.count()}; attempts={len(attempts)}; "
            f"body={page.locator('body').inner_text()[:300]!r}"
        )
        raise
    assert not notice.count(), notice.inner_text()
    expect(page.locator("main [role=alert]")).to_contain_text(
        "未查到启动记录" if phase == "start" else "仍在进行"
    )
    if phase == "start":
        expect(page.get_by_label("已实施的调优措施")).to_have_value(TITLE)
        expect(page.get_by_label("最少新增可判通话数")).to_have_value("1")
    fits_screen(page)
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round32-cycle-{phase}-{width}"
    page.screenshot(
        path=dest.with_suffix(".png"), full_page=True, animations="disabled"
    )
    retry = hit(page, label, path)
    assert retry.ok and retry.request.post_data_json == attempts[0]
    retried_id = retry.json()["id"]
    expect(
        page.get_by_text(
            "复测进行中" if phase == "start" else "复测已结束", exact=False
        )
        .filter(visible=True)
        .first
    ).to_be_visible()
    page.reload()
    expect(
        page.get_by_role(
            "heading", name="复测进行中" if phase == "start" else "复测已结束"
        )
    ).to_be_visible()
    rows = stored(db)
    assert (
        len(rows) == 1
        and rows[0][0] == retried_id
        and bool(rows[0][1]) == (phase == "close")
    )
    fits_screen(page)
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                width=width,
                phase=phase,
                ack_status=response.status,
                unchanged_before_retry=True,
                same_payload=True,
                cycle=rows[0][0],
                closed=bool(rows[0][1]),
                rows=len(rows),
                refreshed=True,
            ),
            indent=2,
        )
    )


@pytest.mark.parametrize("width", [390, 1440])
def test_lost_cycle_ack_recovers_original_after_rollover_without_reissuing(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    prepare(page, fdg_url)
    db = tmp_path / "browser.sqlite3"
    requests = []
    page.on(
        "request",
        lambda r: (
            requests.append(r.url)
            if r.method == "POST" and r.url.endswith("/cycles")
            else None
        ),
    )

    def lose(route):
        actual = route.fetch()
        assert actual.ok
        route.fulfill(status=504, json={"detail": "已写入，模拟响应丢失"})

    page.route("**/cycles", lose, times=1)
    page.route(
        "**/cycles/receipt",
        lambda r: r.fulfill(status=503, json={"detail": "模拟核对中断"}),
        times=1,
    )
    lost = hit(page, START, "/cycles")
    assert lost.status == 504
    first = stored(db)
    assert len(first) == 1 and not first[0][1]
    expect(button(page, "核对本次复测")).to_be_visible(timeout=2400)
    expect(button(page, START)).to_be_disabled()
    assert TITLE not in page.evaluate("JSON.stringify([localStorage, sessionStorage])")
    # A second screen legitimately closes this cycle and creates another with
    # exactly the same action and minimum before the first screen recovers.
    tab = page.context.new_page()
    tab.set_viewport_size({"width": width, "height": 850})
    tab.goto(page.url)
    expect(tab.get_by_text(TITLE, exact=True)).to_be_visible()
    import_followup(tab, 1)
    expect(tab.get_by_text("1 / 1", exact=True)).to_be_visible()
    tab.get_by_text("结束本次复测", exact=True).click()
    closed = hit(tab, CLOSE, "/close").json()
    assert closed["id"] == first[0][0] and closed["observation"]["total"] == 1
    tab.get_by_label("已实施的调优措施").fill(TITLE)
    tab.get_by_label("最少新增可判通话数").fill("1")
    second = hit(tab, START, "/cycles").json()
    assert (
        second["active"]
        and second["id"] != closed["id"]
        and second["baseline"]["total"] == 7
    )
    expect(tab.get_by_text(TITLE, exact=True)).to_have_count(2)
    tab.close()
    page.reload()
    with page.expect_response("**/cycles/receipt") as ack:
        button(page, "核对本次复测").click()
    receipt = ack.value.json()
    assert (
        receipt["operation"] == lost.request.post_data_json["operation"]
        and receipt["cycle"] == closed
    )
    expect(page.locator("#notice")).to_contain_text("原复测已结束")
    expect(page.get_by_text(TITLE, exact=True)).to_have_count(2)
    assert len(requests) == 1
    for item in [closed, second]:
        expect(page.get_by_text(item["id"], exact=True)).to_be_visible()
    fits_screen(page)
    OUT.mkdir(parents=True, exist_ok=True)
    dest = OUT / f"round32-cycle-reopen-{width}"
    page.screenshot(
        path=dest.with_suffix(".png"), full_page=True, animations="disabled"
    )
    with page.expect_response(
        lambda r: r.request.method == "GET" and r.url.endswith("/cycles")
    ) as read:
        page.reload()
    assert read.value.json()["items"] == [second, closed]
    expect(button(page, "核对本次复测")).to_have_count(0)
    expect(page.get_by_text("合同指标未达标", exact=True)).to_be_visible()
    with connect(db) as con:
        events = [
            tuple(x)
            for x in con.execute(
                "SELECT action,resource FROM events WHERE tenant='jc' AND action LIKE 'voice.cycle.%' ORDER BY rowid"
            )
        ]
        members = [
            con.execute(
                "SELECT count(*) FROM voice_cycle_members WHERE tenant='jc' AND cycle_id=?",
                (cid,),
            ).fetchone()[0]
            for cid in (closed["id"], second["id"])
        ]
    assert events == [
        ("voice.cycle.start", closed["id"]),
        ("voice.cycle.observe", closed["id"]),
        ("voice.cycle.close", closed["id"]),
        ("voice.cycle.start", second["id"]),
    ]
    assert (
        members == [7, 7]
        and closed["baseline"]["total"] == 6
        and second["observation"]["total"] == 0
    )
    dest.with_suffix(".json").write_text(
        json.dumps(
            dict(
                tenant="jc",
                width=width,
                project=closed["project_id"],
                contract=closed["version"],
                start_status=504,
                first_check=503,
                original=closed["id"],
                active=second["id"],
                baseline=[6, 7],
                observed=[1, 0],
                members=members,
                events=events,
                original_tab_starts=len(requests),
                refreshed=True,
            ),
            indent=2,
        )
    )
