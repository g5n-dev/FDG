"""A new contract or ASR transcript does not create a new customer contact."""

from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for, fresh_app
from tests.test_voice_calls import encoded, recording
from tests.test_voice_closure import release_unrelated
from tests.test_voice_contract import body, path
from tests.test_voice_cycles import call, close, cycles, ok, project, proposal
from tests.test_voice_progress import INTENT, confirm, fixed_release, groups
from tests.test_voice_quality import speech

AUDIO = {"audio_authorized": True, "audio_wav": encoded(recording())}
CORRECTED = [
    speech(0, 1000, "到哪了？"),
    speech(1500, 5400, "已送达前台。", "agent"),
]


@pytest.fixture
def setup():
    app = fresh_app()
    try:
        with client_for(app) as client:
            yield app, client
    finally:
        app.state.tmpdir.cleanup()


def prepare_retest(c, change_contract=True):
    doc = project(c)
    original = call(c, doc, "original", **AUDIO)
    if change_contract:
        data = body(
            previous=1, name="复测项目", contract_no="VC-01", operation="version-two"
        )
        doc = ok(c.post(path(doc).rsplit("/", 1)[0], json=data))
    fixed_release(c, doc)
    release_unrelated(c, doc, 1)
    assert groups(c, doc)[INTENT]["carried_retest"] == 1
    return doc, original


def state(c, doc):
    row = groups(c, doc)[INTENT]
    cycle = ok(c.get(cycles(doc)))["items"][0]
    return (
        row["status"],
        row["retest"]["calls"],
        cycle["status"],
        cycle["observation"]["total"],
    )


@pytest.mark.parametrize(
    "change_contract,correct_asr", [(True, False), (False, True), (True, True)]
)
def test_recording_cannot_requalify_by_contract_or_transcript(
    setup, change_contract, correct_asr
):
    _, c = setup
    doc, original = prepare_retest(c, change_contract)
    started = ok(c.post(cycles(doc), json=proposal(min_new_calls=1)))
    edits = {"segments": CORRECTED} if correct_asr else {}
    copy = call(c, doc, "reimport", **edits, **AUDIO)
    confirm(c, copy)
    assert state(c, doc) == ("retest", 0, "collecting", 0)
    confirm(c, call(c, doc, "new-receipt", receipt="签收单 R-12", **AUDIO))
    assert state(c, doc) == ("passed", 1, "pass", 1)
    assert ok(c.post(close(started))) == ok(c.post(close(started)))
    assert ok(c.get(path(doc)))["report"]["total"] == (3 if change_contract else 4)
    assert ok(c.get("/api/voice/calls/" + original["id"])) == original


def prepare_legacy_cycle(app, c, *, closed):
    doc, original = prepare_retest(c)
    cycle = ok(c.post(cycles(doc), json=proposal(min_new_calls=1)))
    # Simulate the old index, whose digest included contract and transcript.
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_recording_keys SET source_key=?", ("1" * 64,))
    copy = call(c, doc, "legacy-reimport", **AUDIO)
    confirm(c, copy)
    assert state(c, doc) == ("passed", 1, "pass", 1)
    if closed:
        assert ok(c.post(close(cycle)))["status"] == "pass"
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE voice_recording_keys SET source_key=? WHERE source_key!=?",
            ("2" * 64, "1" * 64),
        )
    return doc, original


def test_legacy_keys_are_reindexed_before_history_is_shown(setup):
    app, c = setup
    doc, original = prepare_legacy_cycle(app, c, closed=True)
    restarted = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(restarted) as new:
        history = ok(new.get(cycles(doc)))["items"][0]
        assert history["restricted"] and history["status"] == "unknown"
        assert history["observation"] is None and not history["active"]
        assert groups(new, doc)[INTENT]["status"] == "retest"
        assert ok(new.get("/api/voice/calls/" + original["id"])) == original
        fresh = ok(
            new.post(
                cycles(doc), json=proposal(operation="recovered-cycle", min_new_calls=1)
            )
        )
        assert fresh["baseline"]["total"] == 1
        confirm(new, call(new, doc, "new-proof", receipt="签收单 R-12", **AUDIO))
        assert state(new, doc) == ("passed", 1, "pass", 1)


def test_same_recording_in_another_project_is_independent(setup):
    _, c = setup
    call(c, project(c), "first", **AUDIO)
    other = project(c, name="其他项目", contract_no="VC-03", operation="other-project")
    fixed_release(c, other)
    ok(c.post(cycles(other), json=proposal(min_new_calls=1)))
    confirm(c, call(c, other, "other", **AUDIO))
    assert state(c, other) == ("passed", 1, "pass", 1)


def test_flow_restart_keeps_the_task_without_turning_local_proof_into_a_new_call(setup):
    from tests.test_voice_work import fact, publish, receipt_only, work

    app, c = setup
    doc, _ = prepare_retest(c)
    ok(c.post(cycles(doc), json=proposal(min_new_calls=1)))
    base = path(doc) + "/flows"
    publish(c, base, receipt_only(), intent=INTENT)
    copy = call(c, doc, "new-transcript", segments=CORRECTED, **AUDIO)
    confirm(c, copy)
    endpoint = base + "/work/" + copy["id"]

    def task():
        data = work(c, base, intent=INTENT)
        assert data["total"] == 2 and data["rule_version"] == 2
        return next(item for item in data["items"] if item["id"] == copy["id"])

    assert task()["result"]["status"] == "waiting"
    proof = fact(
        "proof", intent=INTENT, rule_version=2, revision=1, value="流程单 WF-11"
    )
    ok(c.post(endpoint, json=proof))
    assert task()["result"]["status"] == "verified"
    assert state(c, doc) == ("retest", 0, "collecting", 0)
    ok(
        c.post(
            base + "/pause",
            json={"intent": INTENT, "previous": 1, "operation": "pause-verification"},
        )
    )
    assert c.post(endpoint, json=proof).status_code == 409
    publish(c, base, receipt_only(), previous=2, intent=INTENT)
    assert c.post(endpoint, json=proof).status_code == 409
    assert task()["facts"] == {} and task()["result"]["status"] == "waiting"
    second = dict(
        proof, active_version=2, value="流程单 WF-12", operation="proof-second"
    )
    ok(c.post(endpoint, json=second))
    ok(c.post(endpoint, json=second))
    assert task()["result"]["status"] == "verified"
    assert state(c, doc) == ("retest", 0, "collecting", 0)
    with app.state.connect() as db:
        saved = db.execute(
            """SELECT active_version, rule_version, revision, value FROM voice_work
               WHERE tenant=? AND project_id=? AND contract_version=? AND call_id=? ORDER BY active_version""",
            ("jc", doc["project_id"], doc["version"], copy["id"]),
        )
        assert [tuple(row) for row in saved] == [
            (1, 2, 1, proof["value"]),
            (2, 2, 1, second["value"]),
        ]
    release_unrelated(c, doc, 2)
    assert groups(c, doc)[INTENT]["carried_retest"] == 1
    assert state(c, doc) == ("retest", 0, "collecting", 0)
    confirm(c, call(c, doc, "new-contact", receipt="签收单 R-13", **AUDIO))
    assert state(c, doc) == ("passed", 1, "pass", 1)


def test_recording_upgrade_rolls_back_interruption_and_retries_once(setup, monkeypatch):
    from fdg import voice_evidence

    app, c = setup
    doc = project(c)
    call(c, doc, "source", **AUDIO)
    call(c, doc, "corrected", segments=CORRECTED, **AUDIO)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_recording_keys SET source_key='legacy-' || sequence")

    def keys():
        with app.state.connect() as db:
            return [
                row[0]
                for row in db.execute(
                    "SELECT source_key FROM voice_recording_keys ORDER BY sequence"
                )
            ]

    old = keys()
    original = voice_evidence.index_recording
    attempted = []

    def interrupted(db, row, audio_hash):
        attempted.append(row["sequence"])
        if len(attempted) == 2:
            raise RuntimeError("synthetic interruption")
        original(db, row, audio_hash)

    monkeypatch.setattr(voice_evidence, "index_recording", interrupted)
    with (
        pytest.raises(RuntimeError, match="synthetic interruption"),
        app.state.connect() as db,
    ):
        voice_evidence.init(db)
    assert len(attempted) == 2
    assert keys() == old
    with app.state.connect() as db:
        voice_evidence.init(db)
    assert len(attempted) == 4 and len(set(keys())) == 1
    with app.state.connect() as db:
        voice_evidence.init(db)
    assert len(attempted) == 4
