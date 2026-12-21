"""An older binary must not split a newer recording family during startup."""

from contextlib import closing
import sqlite3

import pytest

from fdg import voice_evidence
from fdg.main import create_app
from tests.support import client_for
from tests.test_voice_cycles import call, cycles, ok, project, proposal
from tests.test_voice_recording_scope import AUDIO


def history(client, doc):
    (item,) = ok(client.get(cycles(doc)))["items"]
    return item["status"], item["restricted"]


def origins(app):
    with app.state.connect() as db:
        return [
            r[0]
            for r in db.execute(
                "SELECT source_key FROM voice_recording_keys ORDER BY sequence"
            )
        ]


def frozen_pair(path):
    app = create_app(path, testing=True)
    with closing(client_for(app)) as client:
        doc = project(client)
        call(client, doc, "baseline", **AUDIO)
        ok(client.post(cycles(doc), json=proposal(min_new_calls=1)))
        call(client, doc, "corrected", receipt="签收单 R-12", **AUDIO)
        assert history(client, doc) == ("pass", False)
    return app, doc


@pytest.mark.parametrize("version", [3, 10])
def test_unsupported_recording_family_cannot_be_split_into_a_passing_retest(
    tmp_path, version
):
    path = tmp_path / "newer.sqlite3"
    app, doc = frozen_pair(path)
    # A later writer has identified both imports as a single recording.
    grouped = f"v{version}:" + "c" * 64
    with app.state.connect(write=True) as db:
        assert (
            db.execute(
                "UPDATE voice_recording_keys SET source_key=?", (grouped,)
            ).rowcount
            == 2
        )
    with closing(client_for(app)) as client:
        assert history(client, doc) == ("unknown", True)
    with app.state.connect(write=True) as db:
        # This unrelated index would be recreated by normal startup.
        db.execute("DROP INDEX case_event_order")
    older = create_app(path)
    try:
        older.state.prepare()
    except RuntimeError as error:
        assert "录音来源" in str(error) and "版本" in str(error)
    else:
        with closing(client_for(older)) as client:
            pytest.fail(
                f"同源两条被降版，来源数 {len(set(origins(app)))}，复测从不可判定变为 {history(client, doc)}"
            )
    assert not older.state.ready
    with pytest.raises(RuntimeError, match="录音来源"):
        older.state.prepare()
    assert not older.state.ready and not (tmp_path / "initial-accounts.txt").exists()
    with app.state.connect() as db:
        assert not db.execute(
            "SELECT 1 FROM sqlite_schema WHERE name='case_event_order'"
        ).fetchone()
    assert origins(app) == [grouped, grouped]
    with closing(client_for(app)) as client:
        assert history(client, doc) == ("unknown", True)


def test_unversioned_and_current_recordings_still_upgrade_once(tmp_path):
    path = tmp_path / "legacy.sqlite3"
    app, doc = frozen_pair(path)
    expected = origins(app)
    assert len(set(expected)) == 2
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE voice_recording_keys SET source_key=? WHERE sequence=(SELECT min(sequence) FROM voice_recording_keys)",
            ("d" * 64,),
        )
    # Freeze the legacy copy, then attempt to boot a later incompatible copy.
    snapshot = tmp_path / "backup.sqlite3"
    with (
        closing(sqlite3.connect(path)) as source,
        closing(sqlite3.connect(snapshot)) as target,
    ):
        source.backup(target)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE voice_recording_keys SET source_key=?", ("v3:" + "f" * 64,))
    current = create_app(path)
    with pytest.raises(RuntimeError, match="录音来源"):
        current.state.prepare()
    assert not current.state.ready
    with (
        closing(sqlite3.connect(snapshot)) as source,
        closing(sqlite3.connect(path)) as target,
    ):
        source.backup(target)
    current.state.prepare()
    assert current.state.ready
    for restored in (current, create_app(path, testing=True)):
        assert origins(restored) == expected
        with closing(client_for(restored)) as client:
            assert history(client, doc) == ("pass", False)


def test_recording_upgrade_rechecks_after_preflight_and_rolls_back_mixed_keys(tmp_path):
    app, doc = frozen_pair(tmp_path / "changed.sqlite3")
    expected = ["a" * 64, "v3:" + "b" * 64]
    with app.state.connect(write=True) as db:
        rows = list(
            db.execute("SELECT sequence FROM voice_recording_keys ORDER BY sequence")
        )
        db.executemany(
            "UPDATE voice_recording_keys SET source_key=? WHERE sequence=?",
            [(key, row[0]) for key, row in zip(expected, rows, strict=True)],
        )
    with app.state.connect() as db, pytest.raises(RuntimeError, match="录音来源"):
        voice_evidence.init(db)
    assert origins(app) == expected
    with closing(client_for(app)) as client:
        assert history(client, doc) == ("pass", False)
