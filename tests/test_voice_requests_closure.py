"""Annotation boundaries cannot erase a later request or lend it another receipt."""

import pytest

from fdg import voice_quality
from tests.support import client_for, fresh_app
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, ok, project
from tests.test_voice_progress import groups
from tests.test_voice_quality import edit, replay, save, speech
from tests.test_voice_timing_filters import page
from tests.test_voice_work import fact, publish, receipt_only, work

REFUND = "退费退款"


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app) as c:
            doc = project(c)
            yield app, c, doc, path(doc) + "/flows"
    finally:
        app.state.tmpdir.cleanup()


def compound(c, doc, *, receipt="", tail=None):
    return call(
        c,
        doc,
        "compound",
        True if receipt else None,
        receipt=receipt,
        segments=[
            speech(200, 1200, "我要投诉。"),
            speech(1400, 2300, "投诉已登记。", "agent"),
            speech(2600, 3200, "还要申请退款。"),
            *(tail or []),
        ],
    )


def merge(c, raw, *, intent=""):
    body = edit(c, raw)
    for s in body["segments"]:
        s.update(turn=1, intent=intent)
    return save(c, raw, body)


def test_merged_request_keeps_unanswered_filter_and_refund_work(scene):
    _, c, doc, base = scene
    publish(c, base, receipt_only(), intent=REFUND)
    raw = compound(c, doc)
    original = ok(c.get(path(doc)))["report"]
    assert work(c, base, REFUND)["items"][0]["turns"] == [2]
    merge(c, raw)
    url = "/api/voice/calls/" + raw["id"] + "/quality"
    report = ok(c.get(url))
    assert report["issues"] == ["unanswered"] and report["risks"] == 1
    (turn,) = report["turns"]
    assert turn["flags"] == ["未见坐席回复"] and turn["intent"] == "投诉"
    assert [(x["intent"], x["response_ms"]) for x in turn["exchanges"]] == [
        ("投诉", 200),
        (REFUND, None),
    ]
    assert ok(c.get(path(doc)))["quality_counts"]["unanswered"] == 1
    assert page(c, doc, "unanswered", intent=REFUND)["total"] == 1
    group = groups(c, doc)[REFUND]
    assert (group["calls"], group["unlabeled"], group["alternatives"]) == (1, 1, 0)
    assert group["evidence"][0]["turn"] == 1
    (item,) = work(c, base, REFUND)["items"]
    assert item["turns"] == [1] and item["result"]["status"] == "waiting"
    endpoint = base + "/work/" + raw["id"]
    proof = fact("proof", intent=REFUND, revision=1, value="RF-101")
    ok(c.post(endpoint, json=proof))
    ok(c.post(endpoint, json=proof))
    assert work(c, base, REFUND)["items"][0]["result"]["status"] == "verified"
    assert ok(c.get(url))["issues"] == ["unanswered"]
    assert ok(c.get(path(doc)))["report"] == original
    assert len(ok(c.get(url + "?revision=0"))["turns"]) == 2
    body = edit(c, raw)
    body["segments"][-1]["turn"] = 2
    save(c, raw, body)
    assert work(c, base, REFUND)["items"][0]["turns"] == [2]
    assert c.post(endpoint, json=proof).status_code == 409


@pytest.mark.parametrize("delay,issues", [(1500, []), (1501, ["late"])])
def test_later_reply_is_timed_against_its_own_request(scene, delay, issues):
    _, c, doc, base = scene
    raw = compound(c, doc, tail=[speech(3200 + delay, 5500, "收到", "agent")])
    merge(c, raw)
    qa = ok(c.get(f"/api/voice/calls/{raw['id']}/quality"))
    assert qa["issues"] == issues
    assert qa["turns"][0]["exchanges"][-1]["response_ms"] == delay
    assert page(c, doc, "unanswered")["total"] == 0
    publish(c, base, receipt_only(), intent=REFUND)
    assert work(c, base, REFUND)["total"] == 1


def test_only_a_distinct_speech_exchange_adds_work_and_manual_labels_win(scene):
    _, c, doc, base = scene
    publish(c, base, receipt_only(), intent=REFUND)
    call(
        c,
        doc,
        "competing",
        None,
        segments=[
            speech(0, 500, "投诉退款进度"),
            speech(600, 4500, "退款处理中", "agent"),
        ],
    )
    assert work(c, base, REFUND)["total"] == 0
    raw = compound(
        c,
        doc,
        tail=[
            speech(3300, 3800, "需要什么材料", "agent"),
            speech(3900, 4300, "申请退款"),
        ],
    )
    merge(c, raw)
    entries = work(c, base, REFUND)
    assert entries["total"] == 1 and entries["items"][0]["turns"] == [1]
    url = path(doc) + "/intents"
    rules = ok(c.get(url))["rules"]
    rules[-1]["keywords"].append("上门服务")
    _, payload = replay(c, url, {"previous": 0, "rules": rules})
    ok(c.post(url + "/publish", json=payload))
    assert work(c, base, REFUND)["items"][0]["turns"] == [1]
    merge(c, raw, intent="投诉")
    assert work(c, base, REFUND)["total"] == 0
    merge(c, raw)
    definition = dict(receipt_only(), trigger="confirmed")
    publish(c, base, definition, previous=1, intent=REFUND)
    assert work(c, base, REFUND)["total"] == 0
    merge(c, raw, intent=REFUND)
    assert work(c, base, REFUND)["total"] == 1


def test_call_receipt_cannot_close_multiple_distinct_intents(scene):
    _, c, doc, base = scene
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = compound(c, doc, receipt="COMPLAINT-101")
    for merged in (False, True):
        if merged:
            merge(c, raw)
        (item,) = work(c, base, REFUND)["items"]
        assert item["result"]["status"] == "waiting"
        assert "多项诉求" in item["result"]["reason"]
        assert "COMPLAINT" not in str(item)
    assert ok(c.get(path(doc)))["report"]["north_star"]["known"] == 1


def test_existing_merged_labels_are_reindexed_once_and_atomically(scene, monkeypatch):
    app, c, doc, base = scene
    publish(c, base, receipt_only(), intent=REFUND)
    raw = compound(c, doc)
    merge(c, raw)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_index SET risks=0,timing_flags=0,intents='[]'")
        db.execute("ALTER TABLE voice_index DROP COLUMN followups")

    def interrupted(*_):
        raise RuntimeError("interrupted")

    with monkeypatch.context() as patch, app.state.connect() as db:
        patch.setattr(voice_quality, "timing", interrupted)
        with pytest.raises(RuntimeError, match="interrupted"):
            voice_quality.init(db)
        assert "followups" not in {
            r[1] for r in db.execute("PRAGMA table_info(voice_index)")
        }
    with app.state.connect() as db:
        voice_quality.init(db)
        monkeypatch.setattr(voice_quality, "timing", interrupted)
        voice_quality.init(db)
    assert page(c, doc, "unanswered", intent=REFUND)["total"] == 1
    assert work(c, base, REFUND)["items"][0]["turns"] == [1]


@pytest.mark.parametrize("first", ["投诉", "进度查询"])
def test_confirming_only_the_first_request_does_not_confirm_a_later_one(scene, first):
    _, c, doc, base = scene
    publish(c, base, receipt_only(custom=False), intent=REFUND)
    raw = compound(c, doc, receipt="FIRST-101")
    labels = edit(c, raw)
    labels["segments"][0].update(text=first, intent=first)
    labels["segments"][1].update(intent=first)
    save(c, raw, labels)
    assert work(c, base, REFUND)["total"] == 1
    labels = edit(c, raw)
    labels["segments"][2]["turn"] = 1
    save(c, raw, labels)
    (item,) = work(c, base, REFUND)["items"]
    assert item["turns"] == [1] and item["result"]["status"] == "waiting"
    refund = groups(c, doc)[REFUND]
    assert refund["turns"] == refund["unlabeled"] == 1
    assert refund["confirmed"] == refund["false_positives"] == 0
    url = path(doc) + "/intents"
    rules = ok(c.get(url))["rules"]
    rules[-1]["keywords"].append("另一项目服务")
    trial, payload = replay(c, url, {"previous": 0, "rules": rules})
    assert trial["changed"] == 0
    ok(c.post(url + "/publish", json=payload))
    assert work(c, base, REFUND)["items"][0]["turns"] == [1]
    publish(
        c, base, dict(receipt_only(), trigger="confirmed"), previous=1, intent=REFUND
    )
    assert work(c, base, REFUND)["total"] == 0
