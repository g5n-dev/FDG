"""The graph counts authorized business requests, independent of sample versions."""

import pytest

from tests.support import client_for, fresh_app
from tests.test_capabilities import ROOT, commit, request_body, sample

URL = ROOT + "/ontology"


@pytest.fixture
def workspace():
    app = fresh_app()
    try:
        with client_for(app) as c, client_for(app, "admin") as admin:
            result = admin.post(
                "/api/targets",
                json={"name": "第二来源", "kind": "business", "mode": "full"},
            )
            assert result.status_code == 200
            yield app, c, result.json()["id"]
    finally:
        app.state.tmpdir.cleanup()


def batch(c, *ids, target="booking", env="test", **changes):
    records = [sample(rid, environment=env, **changes) for rid in ids]
    return commit(c, request_body(*records, target=target))


def graph(c, source, **params):
    response = c.get(URL, params={"sample_id": source["first_sample"], **params})
    assert response.status_code == 200, response.text
    return response.json()


def test_impact_counts_requests_by_domain_and_batch_with_reproducible_details(
    workspace,
):
    _, c, target = workspace
    first = batch(c, "RID-A", "RID-B")
    batch(c, "RID-A", reply="请等候确认。")
    batch(c, "RID-C")
    batch(c, "RID-A", env="production")
    other = batch(c, "RID-A", target=target)
    batch(c, "RID-SKIP", rule_id="another-rule")
    g = graph(c, first, batch=first["id"], q="RID-A")
    assert len(g["items"]) == 1
    assert g["impact"] == 2
    s = g["impact_scope"]
    assert (s["global"], s["domain"], s["batch"]) == (5, 3, 2)
    assert (s["target_id"], s["environment"], s["batch_id"]) == (
        "booking",
        "test",
        first["id"],
    )
    assert len(s["items"]) == 5
    assert {
        (it["target_id"], it["environment"], it["request_id"]) for it in s["items"]
    } == {
        ("booking", "test", "RID-A"),
        ("booking", "test", "RID-B"),
        ("booking", "test", "RID-C"),
        ("booking", "production", "RID-A"),
        (target, "test", "RID-A"),
    }
    for key in ("domain", "batch"):
        sub = graph(c, first, batch=first["id"], impact_view=key)["impact_scope"]
        assert sub["items"] == [row for row in s["items"] if row["in_" + key]]
        assert len(sub["items"]) == s[key]
        for row in sub["items"]:
            filters = {"batch": first["id"]} if key == "batch" else {}
            item = graph(c, {"first_sample": row["sample_id"]}, **filters)
            assert item["evidence"]["request_ref"] == row["request_id"]
    unfiltered = graph(c, other)
    assert unfiltered["impact"] == 5
    assert unfiltered["impact_scope"]["domain"] == 1
    assert unfiltered["impact_scope"]["batch"] is None
    assert unfiltered["impact_scope"]["batch_id"] is None
    assert graph(c, first, impact_view="batch")["impact_scope"]["items"] == []


def test_impact_pages_beyond_search_limit_and_rechecks_visibility(workspace):
    app, c, _ = workspace
    visible = batch(c, *(f"T-{n:03}" for n in range(104)))
    hidden = batch(c, "HIDDEN")
    sibling = batch(c, "HIDDEN", user="同源重导")
    assert graph(c, visible)["impact"] == 105
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id=?",
            (hidden["first_sample"],),
        )
    ids = []
    for offset in range(0, 120, 20):
        g = graph(c, visible, impact_offset=offset)
        assert len(g["items"]) == 100 and g["impact"] == 104
        s = g["impact_scope"]
        assert s["offset"] == offset and s["limit"] == 20
        assert s["has_more"] is (offset < 100)
        assert "HIDDEN" not in str(s) and sibling["first_sample"] not in str(s)
        ids.extend(row["request_id"] for row in s["items"])
    assert ids == [f"T-{n:03}" for n in range(104)]
    end = graph(c, visible, impact_offset=200)["impact_scope"]
    assert end["global"] == 104 and end["items"] == [] and not end["has_more"]
    for params in ({"impact_offset": -1}, {"impact_view": "private"}):
        assert c.get(URL, params=params).status_code == 422


def test_impact_omits_io_and_revoked_targets_including_after_reopen(workspace):
    app, c, target = workspace
    first = batch(c, "OPEN")
    other = batch(c, "PRIVATE", target=target)
    io = batch(c, "IO", target="service")
    assert "impact_scope" not in graph(c, io)
    assert graph(c, first)["impact"] == 2
    sid = other["first_sample"]
    assert (
        client_for(app, "expert1").get(URL, params={"sample_id": sid}).status_code
        == 403
    )
    assert (
        client_for(app, tenant="hl").get(URL, params={"sample_id": sid}).status_code
        == 404
    )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id=?", (target,))
    reopened = graph(c, other)
    assert reopened["evidence"]["mode"] == "io"
    assert "impact" not in reopened and "impact_scope" not in reopened
    assert not reopened["evidence"]["events"]
    s = graph(c, first)["impact_scope"]
    assert s["global"] == 1 and "PRIVATE" not in str(s)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert "impact_scope" not in graph(c, first)


@pytest.mark.parametrize("restriction", ["source", "tenant"])
def test_receipt_tools_recheck_access_but_retain_only_visible_turns(
    workspace, restriction
):
    from tests.test_capabilities import PENDING, TIME, dialogue_fixture

    app, c, _ = workspace
    record = dialogue_fixture()
    record["meta"].update(environment="test", replied_at=TIME)
    record["trace"].update(rule_id="rule-private", events=[PENDING])
    record["chat"].insert(1, {"turn": 1, "role": "event", "text": "HIDDEN-STATUS"})
    source = commit(c, dict(request_body(record), format="dialogue"))
    args = {"name": "已授权组合", "dependencies": ["turns", "receipts", "alignment"]}
    tool = c.post(ROOT + "/tools", json=args)
    assert tool.status_code == 200
    ids = ["receipts", "alignment", tool.json()["id"]]

    def invoke(ident):
        return c.post(
            f"{ROOT}/tools/{ident}/invoke", json={"sample_id": source["first_sample"]}
        )

    for ident in ids:
        assert invoke(ident).json()["output"]["events"][0]["status"] == "PENDING"
    with app.state.connect(write=True) as db:
        if restriction == "source":
            db.execute(
                "UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'"
            )
        else:
            db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    for ident in ids:
        result = invoke(ident)
        assert result.status_code in (403, 409)
        assert "PENDING" not in result.text and "output" not in result.json()
    turns = invoke("turns")
    assert turns.status_code == 200 and "HIDDEN-STATUS" not in turns.text
    assert [x["role"] for x in turns.json()["output"]["turns"]] == [
        "user",
        "user",
        "assistant",
        "assistant",
    ]
    assert not graph(c, source)["evidence"]["events"]
    assert c.post(
        ROOT + "/tools", json={**args, "name": "撤权后不应创建"}
    ).status_code in (403, 409)
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='full' WHERE tenant='jc' AND id='booking'")
        db.execute("UPDATE tenants SET mode='full' WHERE id='jc'")
    for ident in ids:
        assert invoke(ident).json()["output"]["events"][0]["status"] == "PENDING"


def test_catalog_rechecks_tool_and_composite_readiness_on_downgrade(workspace):
    app, c, _ = workspace
    args = {"name": "回执组合", "dependencies": ["turns", "receipts", "alignment"]}
    composed = c.post(ROOT + "/tools", json=args).json()["id"]

    def ready():
        return {
            p["id"] for p in c.get(ROOT + "/catalog").json()["plugins"] if p["ready"]
        }

    assert {"receipts", "turns", composed} <= ready()
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    assert "turns" in ready() and not {"receipts", composed} & ready()
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert ready() == {"turns"}


def test_graph_choices_disambiguate_visible_sources_even_outside_first_page(workspace):
    app, c, other = workspace
    first = batch(c, "SAME-1601", env="production")
    second = batch(c, "SAME-1601", env="test", target=other)
    io = batch(c, "SAME-1601", env="private", target="service")

    def choices(**filters):
        g = graph(c, first, **filters)
        return {x["id"]: x.get("scope") for x in g["items"]}

    current = choices(q="SAME-1601")
    assert current == {
        first["first_sample"]: {"target": "booking", "environment": "production"},
        second["first_sample"]: {"target": other, "environment": "test"},
        io["first_sample"]: None,
    }
    batch(c, *(f"later-{i}" for i in range(101)))
    older = choices()
    assert (
        len(older) == 100
        and older[first["first_sample"]] == current[first["first_sample"]]
    )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc' AND id='booking'")
    assert choices()[first["first_sample"]] is None
    assert (
        choices(q="SAME-1601")[second["first_sample"]]
        == current[second["first_sample"]]
    )
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert all(scope is None for scope in choices(q="SAME-1601").values())
