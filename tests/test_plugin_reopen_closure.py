"""A replacement is attributable to a reviewed old composite, never just a name."""

from pathlib import Path

import pytest

from fdg.main import create_app
from tests.support import client_for
from tests.test_capabilities import ROOT
from tests.test_optimization import ok
from tests.test_plugin_migration_closure import workspace, portfolio

__all__ = ["workspace"]
JOB = {"name": "交接核查", "dependencies": ["turns", "receipts", "alignment"]}


def legacy(db, ident):
    assert (
        db.execute(
            """UPDATE cap_registry SET manifest=json_remove(manifest,'$.bindings')
        WHERE tenant='jc' AND id=?""",
            (ident,),
        ).rowcount
        == 1
    )


def catalog(c):
    return {x["id"]: x for x in ok(c.get(ROOT + "/catalog"))["plugins"]}


@pytest.mark.parametrize(
    "change", ["stable", "restored", "other", "revision", "disabled"]
)
def test_reextraction_pins_predecessor_across_restart_and_source_changes(
    workspace, change
):
    app, c = workspace
    old = ok(c.post(ROOT + "/tools", json=JOB))["id"]
    decoy = ok(c.post(ROOT + "/tools", json={**JOB, "revision": "1.0.3"}))["id"]
    with app.state.connect(write=True) as db:
        legacy(db, old)
    tools = catalog(c)
    assert tools[old]["binding"] == "blocked" and tools[decoy]["ready"]
    selected = [tools[i]["binding_digest"] for i in JOB["dependencies"]]
    request = {
        **JOB,
        "name": "新名称",
        "revision": "2.1.0",
        "expected_bindings": selected,
        "replaces": old,
        "expected_previous": tools[old]["migration_key"],
    }
    if change in ("restored", "revision"):
        with app.state.connect(write=True) as db:
            if change == "restored":
                db.execute(
                    """UPDATE cap_registry SET manifest=(SELECT manifest FROM cap_registry WHERE tenant='jc' AND id=?) WHERE tenant='jc' AND id=?""",
                    (decoy, old),
                )
            else:
                db.execute(
                    "UPDATE cap_registry SET revision='1.0.7' WHERE tenant='jc' AND id=?",
                    (old,),
                )
    if change == "other":
        request["replaces"] = decoy
    assert (
        c.post(ROOT + "/tools", json={**request, "expected_bindings": None}).status_code
        == 409
    )
    result = c.post(ROOT + "/tools", json=request)
    if change not in ("stable", "disabled"):
        assert result.status_code == 409 and len(catalog(c)) == 5
        return
    successor = ok(result)["id"]
    assert portfolio(c) == 5
    if change == "disabled":
        ok(c.post(ROOT + f"/plugins/{successor}/status", json={"active": False}))
    reopened = create_app(Path(app.state.tmpdir.name) / "test.sqlite3", testing=True)
    with client_for(reopened) as peer:
        current = catalog(peer)
        assert current[successor]["replaces"] == old
        assert current[successor]["ready"] is (change == "stable")
        assert not current[decoy].get("replaces") and not current[old]["ready"]
        assert portfolio(peer) == 4 + int(change == "stable")
        with reopened.state.connect(write=True) as db:
            db.execute(
                "UPDATE cap_registry SET revision='9.0.0' WHERE tenant='jc' AND id=?",
                (old,),
            )
        assert not catalog(peer)[successor].get("replaces")
    with client_for(reopened, tenant="hl") as other:
        assert old not in str(catalog(other)) and successor not in str(catalog(other))


def test_reextraction_can_replace_a_missing_legacy_step_without_reviving_it(workspace):
    app, c = workspace
    old = ok(c.post(ROOT + "/tools", json=JOB))["id"]
    with app.state.connect(write=True) as db:
        db.execute(
            """UPDATE cap_registry SET manifest=json_set(manifest,'$.dependencies[1]','retired')
            WHERE tenant='jc' AND id=?""",
            (old,),
        )
    tools = catalog(c)
    replacement = ok(
        c.post(
            ROOT + "/tools",
            json={
                **JOB,
                "revision": "1.0.4",
                "replaces": old,
                "expected_bindings": [
                    tools[k]["binding_digest"] for k in JOB["dependencies"]
                ],
                "expected_previous": tools[old]["migration_key"],
            },
        )
    )["id"]
    reopened = catalog(c)
    assert reopened[replacement]["replaces"] == old and reopened[replacement]["ready"]
    assert not reopened[old]["ready"] and "retired" not in reopened
