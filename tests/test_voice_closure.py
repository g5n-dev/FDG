"""Independent speech observations, placeholder references and legacy evidence."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_voice_calls import encoded, payload, recording
from tests.test_voice_contract import path
from tests.test_voice_cycles import call, cycles, ok, project, proposal
from tests.test_voice_progress import INTENT, confirm, groups
from tests.test_voice_quality import candidate, replay
from tests.test_voice_work import fact, publish, receipt_only, work


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        with client_for(app) as c:
            yield app, c
    finally:
        app.state.tmpdir.cleanup()


def test_placeholder_handling_is_consistent_for_import_and_work(setup):
    _, c = setup
    doc = project(c)
    raw = call(c, doc, "reference-missing", None)
    base = path(doc) + "/flows"
    publish(c, base, receipt_only())
    endpoint = base + "/work/" + raw["id"]
    for value in ["待补充", "Ｎ／Ａ", "已完成", "000", "tbd", "unknown", "待 补"]:
        assert c.post(endpoint, json=fact("proof", value=value)).status_code == 422
        for resolved in (True, False, None):
            request = payload(doc, receipt=value, resolved=resolved)
            assert c.post("/api/voice/calls", json=request).status_code == 422
    ok(c.post(endpoint, json=fact("proof", value="REF-101")))
    ok(c.post("/api/voice/calls", json=payload(doc, receipt="REF-102", resolved=True)))
    assert ok(c.get(path(doc)))["report"]["north_star"]["known"] == 1


def test_legacy_reference_is_unknown_in_metrics_work_and_detail(setup):
    app, c = setup
    doc = project(c, guards=[{"key": "resolution_rate", "threshold": 80}])
    raw = call(c, doc, "before-validation")
    base = path(doc) + "/flows"
    publish(c, base, receipt_only(custom=False))
    assert work(c, base)["items"][0]["result"]["status"] == "verified"
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_calls SET receipt='待补充' WHERE id=?", (raw["id"],))
    report = ok(c.get(path(doc)))["report"]
    assert report["north_star"]["known"] == report["guards"][0]["known"] == 0
    assert report["verdict"] == "unknown"
    assert ok(c.get(path(doc) + "/calls?scope=unknown"))["items"][0]["resolved"] is None
    assert ok(c.get("/api/voice/calls/" + raw["id"]))["resolved"] is None
    assert work(c, base)["items"][0]["result"]["status"] == "waiting"
    assert groups(c, doc)["进度查询"]["missing"] == 1
    with app.state.connect() as db:
        assert (
            db.execute(
                "SELECT receipt FROM voice_calls WHERE id=?", (raw["id"],)
            ).fetchone()[0]
            == "待补充"
        )


def test_audio_reimports_cannot_supply_independent_retests(setup):
    app, c = setup
    doc = project(c, min_calls=2)
    audio = {"audio_authorized": True, "audio_wav": encoded(recording())}

    def add(name, **values):
        raw = call(c, doc, name, **audio, **values)
        confirm(c, raw)
        return raw

    source = add("source")
    base = path(doc) + "/intents"
    _, body = replay(c, base, candidate())
    ok(c.post(base + "/publish", json=body))
    ok(c.post(cycles(doc), json=proposal()))
    add("source-alt-1")
    add("source-alt-2", title="另一个显示名称")
    item = groups(c, doc)[INTENT]
    assert (
        item["status"] == "retest"
        and item["retest"]["calls"] == item["retest"]["turns"] == 0
    )
    assert ok(c.get(cycles(doc)))["items"][0]["observation"]["total"] == 0
    add("new-source", receipt="签收单 R-12")
    add("new-source-copy", receipt="签收单 R-12")
    item = groups(c, doc)[INTENT]
    assert item["status"] == "insufficient" and item["retest"]["calls"] == 1
    add("other-time", started_at="2026-05-15T11:00:00+08:00")
    item = groups(c, doc)[INTENT]
    assert item["status"] == "passed" and item["retest"]["calls"] == 2
    assert ok(c.get(cycles(doc)))["items"][0]["observation"]["total"] == 2
    assert ok(c.get("/api/voice/calls/" + source["id"])) == source
    assert ok(c.get(path(doc)))["report"]["total"] == 6


def test_old_cycle_with_invalid_receipt_is_masked_and_new_cycle_scores_unknown(setup):
    from tests.test_voice_cycles import close

    app, c = setup
    doc = project(c)
    url = cycles(doc)
    original = ok(c.post(url, json=proposal(min_new_calls=1)))
    raw = call(c, doc, "from-older-build")
    assert ok(c.get(url))["items"][0]["status"] == "pass"
    # Simulate a pre-upgrade snapshot where an invalid placeholder counted as proof.
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_calls SET receipt='待补' WHERE id=?", (raw["id"],))
    stale = ok(c.get(url))["items"][0]
    assert (
        stale["restricted"]
        and stale["status"] == "unknown"
        and stale["observation"] is None
    )
    assert ok(c.post(close(original)))["restricted"]
    current = ok(c.post(url, json=proposal(operation="after-upgrade-v1")))
    assert not current["restricted"]
    assert current["baseline"]["total"] == 1
    assert current["baseline"]["north_star"]["known"] == 0


def test_recording_keys_backfill_without_rewriting_source_calls(setup):
    from pathlib import Path

    from fdg.main import create_app

    app, c = setup
    doc = project(c)
    audio = {"audio_authorized": True, "audio_wav": encoded(recording())}
    training = call(c, doc, "training", **audio)
    confirm(c, training)
    endpoint = path(doc) + "/intents"
    _, body = replay(c, endpoint, candidate())
    ok(c.post(endpoint + "/publish", json=body))
    confirm(c, call(c, doc, "training-duplicate", **audio))
    with app.state.connect(write=True) as db:
        db.execute("DROP TABLE voice_recording_keys")
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as new_client:
        assert groups(new_client, doc)[INTENT]["retest"]["calls"] == 0
        assert ok(new_client.get("/api/voice/calls/" + training["id"])) == training
        confirm(
            new_client, call(new_client, doc, "different", receipt="REF-1001", **audio)
        )
        assert groups(new_client, doc)[INTENT]["status"] == "passed"


def release_unrelated(c, doc, previous):
    endpoint = path(doc) + "/intents"
    rules = ok(c.get(endpoint))["rules"]
    rules.append({"intent": f"保修咨询{previous}", "keywords": [f"保固期限{previous}"]})
    trial, body = replay(
        c, endpoint, {"previous": previous, "rules": rules}, f"unrelated-{previous}"
    )
    assert trial["changed"] == trial["fixed"] == trial["regressed"] == 0
    ok(c.post(endpoint + "/publish", json=body))
    ok(c.post(endpoint + "/publish", json=body))


@pytest.mark.parametrize(
    "previous_result", ["failed", "insufficient", "retest", "passed"]
)
def test_outstanding_retests_survive_unrelated_releases_without_reusing_old_calls(
    setup, previous_result
):
    from tests.test_voice_progress import fixed_release

    app, c = setup
    doc = project(c)
    fixed_release(c, doc)
    if previous_result != "retest":
        resolved = {"failed": False, "passed": True, "insufficient": None}[
            previous_result
        ]
        confirm(c, call(c, doc, "observed-v1", resolved))
    assert groups(c, doc)[INTENT]["status"] == previous_result
    release_unrelated(c, doc, 1)
    item = groups(c, doc)[INTENT]
    assert item["fixed"] == 0 and item["retest"]["calls"] == 0
    assert item["retest"]["report"] is None
    if previous_result == "passed":
        assert item["status"] == "clean" and not item.get("carried_retest")
        return
    assert item["status"] == "retest" and item["carried_retest"] == 1
    assert "重新" in item["action"]
    assert groups(c, doc)["保修咨询1"]["status"] == "sample"
    release_unrelated(c, doc, 2)
    item = groups(c, doc)[INTENT]
    assert item["status"] == "retest" and item["carried_retest"] == 1
    new = call(c, doc, "independent-v3")
    assert groups(c, doc)[INTENT]["status"] == "label"
    confirm(c, new)
    item = groups(c, doc)[INTENT]
    assert (
        item["status"] == "passed"
        and item["fixed"] == 0
        and item["retest"]["calls"] == 1
    )
    assert item["retest"]["report"]["verdict"] == "pass"
    with app.state.connect() as db:
        assert db.execute("SELECT count(*) FROM voice_intent_fixes").fetchone()[0] == 1


@pytest.mark.parametrize("change", ["holdout", "relabel"])
def test_invalidated_repair_does_not_expose_carried_observations(setup, change):
    from tests.test_voice_progress import fixed_release

    app, c = setup
    doc = project(c)
    training = fixed_release(c, doc)
    release_unrelated(c, doc, 1)
    confirm(c, call(c, doc, "observation-v2", False))
    assert groups(c, doc)[INTENT]["status"] == "failed"
    if change == "holdout":
        with app.state.connect(write=True) as db:
            db.execute(
                "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
                (training["sample_id"],),
            )
    else:
        confirm(c, training)
    row = groups(c, doc)[INTENT]
    assert row["retest"]["calls"] == 0 and not row.get("carried_retest")
    assert row["retest"]["report"] is None
