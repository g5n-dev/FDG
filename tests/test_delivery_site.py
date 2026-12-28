"""Semantics are private to a grant. Only referenced shape changes need replay."""

from tests.support import client_for
from tests.test_delivery_contracts import API, post
from tests.test_optimization import ok
from tests.test_site_scan import completed, save
from tests.test_site_scan import env as env

URL = API + "/mappings"


def draft(env, operation):
    _, c, _, _ = env
    ok(save(c, completed(env, operation)))
    return ok(c.get(URL))["sites"][0]


def rule(site, which):
    fields = {
        x["label"].split(" · ")[-1]: x["key"]
        for x in site["features"]
        if x["kind"] == "field"
    }
    return dict(
        target=site["target"],
        binding=site["binding"],
        draft=site["draft"],
        name=which,
        primary=fields["工单号"],
        result=fields["处理状态"],
        time=fields["事件时间"],
        dependencies=[fields["处理天数"]] if which == "A" else [],
        meanings={"DONE": "success", "WAIT": "pending"},
        window_hours=24,
        reference="语义确认书",
        examples=[
            dict(id="正常", code="DONE", elapsed_hours=2, expected="success"),
            dict(id="逾期", code="DONE", elapsed_hours=25, expected="failure"),
            dict(id="等待", code="WAIT", elapsed_hours=0, expected="pending"),
        ],
    )


def status_fields(raw):
    raw["pages"][1]["fields"].extend(
        [dict(label="处理状态", type="enum"), dict(label="事件时间", type="date")]
    )


def test_mapping_version_semantics_and_scoped_invalidation(env):
    app, c, _, raw = env
    status_fields(raw)
    site = draft(env, "mapping-first")
    assert site["coverage"]["declared"] is None and site["coverage"]["confirmed"] == 0
    a, b = [post(c, URL, **rule(site, k)) for k in ("A", "B")]
    assert a["state"] == b["state"] == "verified"
    from tests.test_delivery_contracts import attach_recent, path

    assigned = attach_recent(c, "mapping", a["id"])
    assert assigned["progress"]["submitted"] == 1
    assert ok(c.get(URL))["sites"][0]["coverage"]["passed"] == 6
    bad = {
        **rule(site, "A"),
        "previous": 1,
        "id": a["id"],
        "meanings": {"DONE": "failure", "WAIT": "success"},
    }
    revised = post(c, URL, **bad)
    assert revised["state"] == "failed" and revised["version"] == 2
    assert ok(c.get(path(assigned)))["progress"]["invalid"] == ["T1"]
    post(c, URL, 409, **bad)
    post(c, URL, **rule(site, "A"), previous=2, id=a["id"])
    assert len(ok(c.get(URL + "/" + a["id"]))["versions"]) == 3
    assert ok(c.get(path(assigned)))["progress"]["submitted"] == 0
    new = draft(env, "mapping-unchanged")
    assert new["draft"] == 2 and all(m["state"] == "verified" for m in new["mappings"])
    raw["pages"][1]["fields"][0]["type"] = "text"
    changed = draft(env, "mapping-changed")
    stale = [m for m in changed["mappings"] if m["state"] == "stale"]
    assert len(stale) == 1
    assert changed["coverage"]["passed"] == 3
    post(c, URL, 409, **rule(site, "A"))
    row = stale[0]
    result = post(
        c,
        URL,
        **rule(changed, row["rule"]["name"]),
        previous=row["version"],
        id=row["id"],
    )
    assert result["state"] == "verified" and result["report"]["total"] == 3
    with client_for(app, tenant="hl") as peer:
        assert peer.get(URL + "/" + row["id"]).status_code in (403, 404)
    with client_for(app, "approver") as ap:
        assert ap.get(URL).status_code == 403
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE targets SET created_at='replaced' WHERE tenant='jc' AND id=?",
            (site["target"],),
        )
    assert (
        not ok(c.get(URL))["sites"] and c.get(URL + "/" + row["id"]).status_code == 404
    )


def test_revalidate_only_the_changed_approved_interface(env):
    from fdg.core import dump
    from tests.test_site_scan import contract_config
    from tests.test_delivery_contracts import (
        URL as contracts,
        act,
        definition,
        path,
        accept,
    )

    app, c, source, raw = env
    status_fields(raw)
    file, doc = contract_config(source)
    site = draft(env, "with-contract")
    assert site["coverage"]["declared"] == site["coverage"]["modeled"] == 4
    base = rule(site, "B")
    post(c, URL, 422, **dict(base, time_format="unix_ms"))
    operation = next(
        x["key"] for x in site["features"] if x["label"] == "接口 GET /api/tickets"
    )
    linked = post(c, URL, **dict(base, dependencies=[operation]))
    other = post(c, URL, **dict(base, name="独立规则"))
    draft_contract = post(c, contracts, definition=definition())
    active = act(c, draft_contract, "activate")
    submitted = act(
        c,
        active,
        "submit",
        task="T1",
        evidence=dict(kind="mapping", reference=linked["id"], note="核实交付映射"),
    )
    with client_for(app, "approver") as ap:
        approved = accept(ap, submitted, 1)
    assert approved["progress"]["weight"] == 10
    doc["components"]["schemas"]["Ticket"]["properties"]["status"]["type"] = "integer"
    file.write_text(dump(doc))
    live = ok(c.get(URL))["sites"][0]
    assert live["needs_refresh"] and live["coverage"]["declared"] is None
    assert {x["id"]: x["state"] for x in live["mappings"]} == {
        linked["id"]: "stale",
        other["id"]: "verified",
    }
    assert ok(c.get(path(approved)))["progress"]["weight"] == 0
    updated = draft(env, "after-contract")
    assert not updated["needs_refresh"] and updated["coverage"]["passed"] == 3
    work = ok(c.get(API + "/work"))["items"]
    assert len(work) == 1 and work[0]["origin"] == linked["id"]
    assert work[0]["payload"]["cases"] == ["正常", "逾期", "等待"]
