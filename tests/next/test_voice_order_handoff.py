"""One call-level receipt cannot settle a second order in the same refund intent."""

import json
from urllib.parse import quote

import pytest
from playwright.sync_api import expect

from fdg.core import connect
from tests.next.test_optimization_evidence import screenshot
from tests.next.test_voice_calls_ui import button, fits_screen, open_demo
from tests.test_voice_quality import speech

INTENT = "退费退款"
MULTI = "两笔订单分别申请退款"
SINGLE = "同一订单再次确认退款"


def configure(page, base):
    page.goto(base + "/flows/" + quote(INTENT))
    button(page, "使用示例流程").click()
    page.get_by_label("触发依据", exact=True).select_option("predicted")
    for _ in range(2):
        button(page, "删除第 1 步").click()
    page.get_by_label("第 1 步字段来源").select_option("call.receipt")
    with page.expect_response("**/flows/publish") as saved:
        button(page, "启用流程").click()
    assert saved.value.ok, saved.value.text()
    steps = saved.value.request.post_data_json["definition"]["steps"]
    assert [(s["kind"], s["field"]) for s in steps] == [("receipt", "call.receipt")]
    with page.expect_response("**/flows/work?*") as listing:
        page.get_by_role("link", name="跟踪处理", exact=True).click()
    assert listing.value.ok
    return page.url, listing.value.json()["total"]


def import_refund(page, board, multiple, *, tail=None, title=None):
    order = "A1001" if multiple else "C3003"
    if tail is None:
        tail = (
            "另一笔订单 B2002 也要退款。" if multiple else "还是订单 C3003 申请退款。"
        )
    payload = {
        "title": title or (MULTI if multiple else SINGLE),
        "external_id": "order-call-" + order,
        "started_at": "2026-05-12T08:00:00+08:00",
        "duration_ms": 4700,
        "segments": [
            speech(200, 1200, f"订单 {order} 申请退款。"),
            speech(1400, 2300, "已受理。", "agent"),
            speech(2600, 4200, tail),
        ],
        "resolved": True,
        "transferred": False,
        "receipt": "RF-" + order,
    }
    page.goto(board + "/import")
    page.get_by_label("导入 JSON").set_input_files(
        {
            "name": "order.json",
            "mimeType": "application/json",
            "buffer": json.dumps(payload).encode(),
        }
    )
    expect(page.get_by_label("通话标题")).to_have_value(payload["title"])
    with page.expect_response("**/api/voice/calls") as submitted:
        button(page, "导入通话").click()
    assert submitted.value.ok, submitted.value.text()
    assert submitted.value.request.headers["x-tenant"] == "jc"
    sent = submitted.value.request.post_data_json
    raw = submitted.value.json()
    assert raw["contract_version"] == sent["contract_version"] == 1
    assert raw["project_id"] == sent["project_id"]
    assert raw["resolved"] is sent["resolved"] is True
    assert raw["receipt"] == sent["receipt"] == payload["receipt"]
    assert raw["segments"][-1]["text"] == tail
    expect(page.get_by_text(tail, exact=True)).to_be_visible()
    return raw


def card(page, title):
    result = page.get_by_role("article").filter(has_text=title)
    expect(result).to_have_count(1)
    return result


def contract_report(page, raw):
    project = raw["project_id"]
    with page.expect_response(
        f"**/api/voice/projects/{project}/contracts/1"
    ) as overview:
        page.reload()
    assert overview.value.ok
    report = overview.value.json()["report"]
    metric = report["north_star"]
    # The six demo calls include three independent resolutions among five
    # known calls. Importing two calls adds two records, never four orders.
    assert metric["key"] == "autonomous_rate"
    assert (report["total"], metric["known"], metric["numerator"]) == (8, 7, 5)
    return report


def merge_last_exchange(page, raw):
    card(page, raw["title"]).get_by_role("link", name="第 2 轮", exact=True).click()
    expect(page.get_by_role("textbox", name="人工修订", exact=True)).to_have_value(
        raw["segments"][-1]["text"]
    )
    page.get_by_label("轮次划分").select_option("same")
    button(page, "保存标注").click()
    expect(page.get_by_label("修订历史").locator("option[value='1']")).to_have_count(1)


def read_work(page, url, total, multiple, single, revision, *, refresh=False):
    with page.expect_response("**/flows/work?*") as response:
        if refresh:
            page.reload()
        else:
            page.goto(url)
    assert response.value.ok
    assert response.value.request.headers["x-tenant"] == "jc"
    data = response.value.json()
    assert data["intent"] == INTENT and data["active_version"] == 1
    assert data["rule_version"] == 0 and data["total"] == total
    assert (
        f"/projects/{multiple['project_id']}/contracts/1/flows/work?"
        in response.value.url
    )
    entries = {r["id"]: r for r in data["items"]}
    assert len(entries) == len(data["items"]) == total
    case = entries[multiple["id"]]
    assert case["revision"] == revision and case["turns"] == (
        [1] if revision else [1, 2]
    )
    control = entries[single["id"]]
    assert control["result"]["status"] == "verified"
    assert control["turns"] == ([1] if control["revision"] else [1, 2])
    expect(card(page, SINGLE)).to_contain_text("已满足本地条件")
    current = card(page, MULTI)
    expect(current).to_contain_text(f"标注 v{revision}")
    assert "RF-A1001" not in str(data)
    fits_screen(page)
    return case["result"], current.locator("header .badge").inner_text()


@pytest.mark.parametrize("width", [390, 1440])
def test_two_refund_orders_keep_one_pending_call_across_regroup_and_reload(
    logged_page, fdg_url, tmp_path, width
):
    page = logged_page(width=width)
    open_demo(page, fdg_url)
    board = page.url
    work, baseline = configure(page, board)
    single = import_refund(page, board, False)
    multiple = import_refund(page, board, True)
    original = contract_report(page, multiple)
    args = page, work, baseline + 2, multiple, single
    before = read_work(*args, 0)
    merge_last_exchange(page, multiple)
    merged = read_work(*args, 1)
    merge_last_exchange(page, single)
    assert contract_report(page, multiple) == original
    assert read_work(*args, 1) == merged
    reloaded = read_work(*args, 1, refresh=True)
    assert merged == reloaded
    expect(card(page, SINGLE)).to_contain_text("标注 v1")
    with connect(tmp_path / "browser.sqlite3") as db:
        rows = db.execute(
            """SELECT c.tenant,c.project_id,c.contract_version,c.receipt,c.resolved,i.revision
            FROM voice_calls c JOIN voice_index i ON c.tenant=i.tenant AND c.id=i.call_id
            WHERE c.external_id=?""",
            (multiple["external_id"],),
        ).fetchall()
        assert [tuple(r) for r in rows] == [
            ("jc", multiple["project_id"], 1, "RF-A1001", 1, 1)
        ]
    states = [(result["status"], badge) for result, badge in (before, merged, reloaded)]
    screenshot(page, f"round9-ui-orders-{width}-" + reloaded[0]["status"])
    card(page, MULTI).get_by_role("link", name="通话回放", exact=True).click()
    expect(
        page.get_by_text(multiple["segments"][-1]["text"], exact=True)
    ).to_be_visible()
    page.go_back()
    expect(page).to_have_url(work)
    expect(card(page, MULTI)).to_contain_text("标注 v1")
    assert states == [("waiting", "待补充")] * 3
    for result, _ in (before, merged, reloaded):
        assert "多笔订单" in result["reason"]
    expect(card(page, MULTI)).to_contain_text("多笔订单")
    expect(card(page, MULTI)).to_contain_text("待补充")
    fits_screen(page)
