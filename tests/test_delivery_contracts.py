"""Black-box contract lifecycle in disposable tenant databases."""

from copy import deepcopy
from uuid import uuid4

import pytest

from tests.support import client_for, fresh_app
from tests.test_optimization import ok

API = "/api/delivery"
URL = API + "/contracts"


@pytest.fixture
def team():
    app = fresh_app()
    try:
        with client_for(app) as fde, client_for(app, "approver") as ap:
            yield app, fde, ap
    finally:
        app.state.tmpdir.cleanup()


def definition(**fields):
    clause = dict(
        id="A",
        title="4.2",
        scope="完整考核期全部有效申请",
        metric="如期履约率",
        threshold=80,
        minimum=10,
        coverage=90,
    )
    return dict(
        dict(
            customer="合成客户",
            project="交付回归",
            number="CT-01",
            title="客服交付",
            start="2023-03-01",
            end="2023-03-31",
            owner="fde",
            signatory="客户代表",
            reason="新签",
            clauses=[clause],
        ),
        **fields,
    )


def post(client, url, expected=200, **payload):
    result = client.post(url, json=dict({"operation": uuid4().hex}, **payload))
    if expected == 200:
        return ok(result)
    assert result.status_code == expected, result.text


def path(c):
    return f"{URL}/{c['id']}/{c['version']}"


def keys(c):
    return {k: c[k] for k in ("id", "version", "revision")}


def act(client, c, action, expected=200, **payload):
    return post(
        client, path(c), expected, revision=c["revision"], action=action, **payload
    )


def proof(task, **fields):
    return dict(kind="document", reference="REF-" + task, note="交付核验", **fields)


def submit(fde, c, i, expected=200, **fields):
    task = f"T{i}"
    return act(fde, c, "submit", expected, task=task, evidence=proof(task, **fields))


def accept(ap, c, i):
    return act(ap, c, "accept", task=f"T{i}", note="已按交付标准逐项核验")


def measure(fde, c, clause="A", **fields):
    return act(
        fde,
        c,
        "measure",
        clause=clause,
        measure=dict(
            dict(
                total=11,
                known=10,
                numerator=8,
                through="2023-03-31",
                reference="客户全期统计",
            ),
            **fields,
        ),
    )


def attach_recent(client, kind, ident, **fields):
    contract = act(
        client, post(client, URL, definition=definition(**fields)), "activate"
    )
    recent = ok(client.get(path(contract) + "/references/T1/" + kind))["items"]
    chosen = next(r for r in recent if r["reference"] == ident)
    return act(
        client,
        contract,
        "submit",
        task="T1",
        evidence=dict(
            kind=kind, reference=ident, basis=chosen["basis"], note="核实内部凭据和版本"
        ),
    )


def test_independent_signoff_cascade_and_revise(team):
    app, fde, ap = team
    d = post(fde, URL, definition=definition(), operation="save-first")
    assert len(d["definition"]["tasks"]) == 6
    assert d == post(fde, URL, definition=definition(), operation="save-first")
    post(fde, URL, 409, definition=definition(number="other"), operation="save-first")
    post(fde, URL, 409, definition=definition())
    c = act(fde, d, "activate")
    assert c["progress"]["weight"] == 0
    act(fde, d, "activate", 409)
    submit(fde, c, 2, 409)
    c = submit(fde, c, 1)
    act(fde, c, "accept", 403, task="T1", note="不允许自己验收")
    c = act(ap, c, "reject", task="T1", note="缺版本号")
    assert c["progress"]["tasks"][0]["state"] == "returned"
    for i in range(1, 5):
        c = accept(ap, submit(fde, c, i), i)
    assert c["progress"]["weight"] == 60
    submit(fde, c, 5, 409)
    c = measure(fde, c, total=12)
    assert c["progress"]["report"]["items"][0]["status"] == "unknown"
    c = measure(fde, c, numerator=7)
    assert c["progress"]["report"]["items"][0]["status"] == "fail"
    c = measure(fde, c)
    c = accept(ap, submit(fde, c, 5), 5)
    assert c["progress"]["weight"] == 85 and not c["progress"]["signed"]
    submit(fde, c, 6, 422)
    c = submit(fde, c, 6, signer="客户代表", received="2023-04-01")
    assert c["progress"]["execution"] == 100 and not c["progress"]["signed"]
    c = accept(ap, c, 6)
    assert c["progress"]["fulfilled"] and c["progress"]["weight"] == 100
    d2 = post(
        fde,
        URL,
        definition={**c["definition"], "reason": "续期"},
        **keys(c),
        revise=True,
    )
    assert d2["version"] == 2 and "progress" not in d2
    assert ok(ap.get(path(c)))["progress"]["signed"]
    c = act(fde, c, "withdraw", task="T3", note="基线需更正")
    assert c["progress"]["weight"] == 25 and c["progress"]["submitted"] == 2
    assert c["events"][0]["detail"]["invalidated"] == ["T3", "T4", "T5", "T6"]
    c2 = act(fde, d2, "activate")
    assert c2["progress"]["submitted"] == 0 and not c2["measures"]
    assert ok(ap.get(path(c)))["state"] == "archived"
    submit(fde, c, 3, 409)
    with client_for(app, tenant="hl") as peer:
        assert (
            peer.get(path(c2)).status_code == 404 and not ok(peer.get(API))["contracts"]
        )
        assert peer.get(path(c2) + "/workspace").status_code == 404
    with client_for(app, "auditor") as audit:
        assert len(ok(audit.get(API))["contracts"]) == 2
        current = ok(audit.get(URL + "?current=true"))
        assert [row["version"] for row in current["contracts"]] == [2]
        assert current["totals"]["active"] == 1
        assert current["totals"] == ok(audit.get(API + "?section=overview"))["totals"]
        assert not ok(audit.get(URL + "?current=true&state=archived"))["contracts"]
        assert "totals" not in ok(audit.get(URL + "?current=true&state=active"))
        snapshot = ok(audit.get(path(c) + "/workspace"))
        assert snapshot["versions"] == [
            dict(id=c["id"], version=2, state="active"),
            dict(id=c["id"], version=1, state="archived"),
        ]
        assert snapshot["contract"] == ok(audit.get(path(c)))
        submit(audit, c2, 1, 403)


def test_graph_and_manual_denominator_guards(team):
    _, fde, ap = team
    d = post(fde, URL, definition=definition())
    for changes in (
        dict(weight=5),
        dict(depends=["T2"]),
        dict(reviewer="fde"),
        dict(clauses=["missing"]),
        dict(owner="unknown"),
        dict(depends=["T0"]),
    ):
        spec = deepcopy(d["definition"])
        spec["tasks"][0].update(changes)
        draft = post(fde, URL, definition=spec, **keys(d))
        act(fde, draft, "activate", 409 if "owner" in changes else 422)
        d["revision"] = draft["revision"]
    spec = d["definition"]
    spec["tasks"][2]["depends"] = ["T1"]
    spec["tasks"][3]["depends"] = ["T2", "T3"]
    d = post(fde, URL, definition=spec, **keys(d))
    c = act(fde, d, "activate")
    for i in range(1, 5):
        c = accept(ap, submit(fde, c, i), i)
    c = measure(fde, c)
    c = accept(ap, submit(fde, c, 5), 5)
    c = act(fde, c, "retract", clause="A", note="统计不完整")
    assert c["progress"]["weight"] == 60 and c["events"][0]["detail"]["expired"] == [
        "T5"
    ]
    c = act(fde, c, "withdraw", task="T2", note="复核")
    assert (
        c["progress"]["weight"] == 25
        and c["progress"]["tasks"][2]["state"] == "accepted"
    )
    act(
        fde,
        c,
        "measure",
        422,
        clause="A",
        measure=dict(
            total=1, known=2, numerator=1, through="2023-03-31", reference="无效"
        ),
    )


def test_voice_reuses_period_never_substitutes_cycle(team):
    from tests.test_voice_contract import DEMO
    from tests.test_voice_contract import path as voice_path
    from tests.test_voice_cycles import cycles, proposal

    app, fde, ap = team
    v = ok(fde.post(DEMO, json={}))
    assert ok(fde.get(API))["voice"][0]["project_id"] == v["project_id"]
    definition_v = definition(
        voice=dict(project_id=v["project_id"], version=v["version"]),
        clauses=[],
        number=v["contract_no"],
        start=v["start_date"],
        end=v["end_date"],
    )
    d = post(fde, URL, definition=definition_v)
    c = act(fde, d, "activate")
    assert not ok(fde.get(API + "?section=editor"))["contracts"]
    editor = dict(section="editor", voice_project=v["project_id"])
    (link,) = ok(fde.get(API, params=editor))["contracts"]
    assert link["id"] == c["id"] and "progress" not in link
    assert not ok(ap.get(API, params=editor))["contracts"]
    report = c["progress"]["report"]
    assert report["demo"] and len(report["items"]) == 5
    assert (
        report["items"][0]["value"]
        == ok(fde.get(voice_path(v)))["report"]["north_star"]["value"]
        == 60
    )
    ok(fde.post(cycles(v), json=proposal(min_new_calls=10)))
    read = ok(ap.get(path(c)))["progress"]["report"]
    assert read["cycle"]["status"] == "collecting" and read["items"] == report["items"]
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='io' WHERE id='jc'")
    assert fde.get(path(c)).status_code == 404 and not ok(fde.get(API))["contracts"]


def test_formal_case_and_evaluation_evidence_follow_live_source(team):
    from fdg import delivery
    from tests.test_case_verification_closure import BASE, RUN, close, open_case
    from tests.test_sample_access_closure import bind

    app, c, ap = team
    with app.state.connect(write=True) as db:
        bind(db)
        db.execute("""UPDATE samples SET trace=replace(trace,'周六','周日'),
            meta=replace(meta,'周六','周日') WHERE tenant='jc' AND id='MC-01'""")
    contract = act(c, post(c, URL, definition=definition()), "activate")
    for i in (1, 2):
        contract = accept(ap, submit(c, contract, i), i)
    case = open_case(c)
    report = ok(c.post(RUN, json={**BASE, "issue": {"id": case, "version": 3}}))
    evidence = {"kind": "evaluation", "reference": report["id"], "note": "评测批次"}
    contract = act(c, contract, "submit", task="T3", evidence=evidence)
    contract = accept(ap, contract, 3)
    contract = accept(ap, submit(c, contract, 4), 4)
    contract = measure(c, contract)
    reference = {"kind": "case", "reference": case, "note": "客户问题独立复核"}
    act(c, contract, "submit", 409, task="T5", evidence=reference)
    ok(close(c, case, 3, report["id"]))
    contract = act(c, contract, "submit", task="T5", evidence=reference)
    contract = accept(ap, contract, 5)
    assert contract["progress"]["weight"] == 85
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET revision=revision+1 WHERE tenant='jc' AND id='MC-01'"
        )
    live = ok(ap.get(path(contract)))["progress"]
    assert live["weight"] == 25 and live["invalid"] == ["T3", "T4", "T5"]
    with app.state.connect(write=True) as db:
        delivery.reconcile(db)
        delivery.reconcile(db)
        assert db.execute("SELECT count(*) FROM evaluations").fetchone()[0] == 1
    after = ok(c.get(path(contract)))
    assert after["revision"] == contract["revision"] + 1
    assert after["events"][0]["detail"]["expired"] == ["T3", "T4", "T5"]
    assert after["progress"]["status"] == "recheck"


def test_demo_signoff_requires_full_period_and_does_not_count_as_fulfilment(
    team, monkeypatch
):
    from datetime import datetime, timedelta

    from fdg import delivery, delivery_tasks
    from tests.test_voice_calls import segment
    from tests.test_voice_contract import DEMO
    from tests.test_voice_cycles import call, close, cycles, proposal

    _, fde, ap = team
    voice = ok(fde.post(DEMO, json={}))
    spec = definition(
        voice=dict(project_id=voice["project_id"], version=voice["version"]),
        clauses=[],
        number=voice["contract_no"],
        start=voice["start_date"],
        end=voice["end_date"],
    )
    c = act(fde, post(fde, URL, definition=spec), "activate")
    for i in range(1, 5):
        c = accept(ap, submit(fde, c, i), i)
    window = ok(fde.post(cycles(voice), json=proposal(min_new_calls=10)))
    for i in range(120):
        start = datetime.fromisoformat("2026-12-26T09:00:00+08:00") + timedelta(
            minutes=i * 3
        )
        call(
            fde,
            voice,
            f"CHECK-{i + 1:03}",
            resolved=(i % 10 != 9),
            transferred=(i % 10 == 9),
            receipt=f"演练回执 SIM-{i + 1:03}",
            started_at=start.isoformat(timespec="seconds"),
            duration_ms=4600,
            segments=[
                segment("customer", 0, 1000, f"请核实进度，演练编号 {i + 1}。"),
                segment("agent", 1700 + (i % 6) * 100, 3300, "我来核对处理情况。"),
            ],
        )
        if i == 9:
            first = ok(ap.get(path(c)))["progress"]["report"]
            assert first["cycle"]["observation"]["north_star"]["value"] == 90
            assert first["items"][0]["value"] == 80 and first["passed"] == 3
            submit(fde, c, 5, 409)
    ok(fde.post(close(window), json={}))
    monkeypatch.setattr(delivery_tasks, "today", lambda: "2026-12-31")
    submit(fde, c, 5, 409)
    monkeypatch.setattr(delivery_tasks, "today", lambda: "2027-01-05")
    monkeypatch.setattr(delivery, "today", lambda: "2027-01-05")
    c = accept(ap, submit(fde, c, 5), 5)
    result = c["progress"]["report"]
    assert result["ready"] and result["passed"] == 5
    main = result["items"][0]
    assert (main["numerator"], main["known"], main["total"]) == (111, 125, 126)
    assert result["cycle"]["observation"]["north_star"]["value"] == 90
    c = submit(fde, c, 6, signer="客户代表", received="2027-01-02")
    assert c["progress"]["weight"] == 85 and c["progress"]["submitted"] == 6
    c = accept(ap, c, 6)
    assert c["progress"]["weight"] == 100 and c["progress"]["status"] == "demo"
    summary = ok(ap.get(API))["contracts"][0]
    assert summary["demo"] and not summary["progress"]["fulfilled"]
    c = act(fde, c, "withdraw", task="T3", note="更正基线")
    assert c["progress"]["weight"] == 25 and not c["progress"]["signed"]


def test_recent_references_match_authorized_task_and_check_revision_at_submit(team):
    from tests.test_case_verification_closure import open_case
    from tests.test_service_closure import go

    app, c, ap = team
    contract = act(c, post(c, URL, definition=definition()), "activate")
    base = path(contract) + "/references/T1/"
    for source in (
        "case",
        "evaluation",
        "work",
        "date",
        "promotion",
        "debug",
        "mapping",
        "voice_job",
    ):
        assert ok(c.get(base + source)) == {"items": []}
    assert c.get(base + "document").status_code == 422
    assert c.get(path(contract) + "/references/T2/case").status_code == 409
    ident = open_case(c)
    (choice,) = ok(c.get(base + "case"))["items"]
    assert choice["reference"] == ident and "v3" in choice["label"]
    assert ap.get(base + "case").status_code == 403
    with client_for(app, tenant="hl") as other:
        assert other.get(base + "case").status_code == 404
    ok(go(c, ident, 3, "diagnosis"))
    evidence = dict(
        kind="case", reference=ident, basis=choice["basis"], note="按原问题核对"
    )
    act(c, contract, "submit", 409, task="T1", evidence=evidence)
    choice2 = ok(c.get(base + "case"))["items"][0]
    assert choice2["basis"] != choice["basis"]
    accepted = act(
        c,
        contract,
        "submit",
        task="T1",
        evidence=dict(evidence, basis=choice2["basis"]),
    )
    assert accepted["progress"]["submitted"] == 1
    assert c.get(base + "case").status_code == 409


def test_editing_after_a_scope_upgrade_does_not_downgrade_full_receipts(team):
    app, c, _ = team

    def switch(mode):
        with app.state.connect(write=True) as db:
            db.execute("UPDATE tenants SET mode=? WHERE id='jc'", (mode,))

    switch("io")
    draft = post(c, URL, definition=definition())
    other = post(c, URL, definition=definition(number="io-2"))
    switch("full")
    upgraded = post(
        c,
        URL,
        definition={**draft["definition"], "document": "完整接入台账"},
        **keys(draft),
    )
    assert upgraded["definition"]["document"] == "完整接入台账"
    assert c.get(path(other)).status_code == 200
    switch("io")
    assert c.get(path(draft)).status_code == 404
    assert c.get(path(draft) + "/workspace").status_code == 404
    remaining = ok(c.get(API))["contracts"]
    assert [x["id"] for x in remaining] == [other["id"]]


def same_time_editions(app, c, count):
    # Intentionally tie the timestamps to exercise the paging tiebreaker.
    with app.state.connect(write=True) as db:
        db.executemany(
            """INSERT INTO delivery_contracts
               SELECT tenant,?,version,revision,state,?,project_id,mode,
                      json_set(definition,'$.number',?),runtime,created_at,updated_at
               FROM delivery_contracts WHERE tenant='jc' AND id=? AND version=1""",
            (
                (f"c{i}", f"PERF-{i:05}", f"PERF-{i:05}", c["id"])
                for i in range(1, count)
            ),
        )


def test_contract_pages_search_before_limiting_and_skip_ineligible_batches(team):
    app, fde, ap = team
    oldest = definition(number="EARLY", customer="Équipe_100%")
    ready = act(fde, post(fde, URL, definition=oldest), "activate")
    assigned = act(fde, post(fde, URL, definition=definition()), "activate")
    same_time_editions(app, submit(fde, assigned, 1), 30)
    # The 30 newest editions have identical timestamps. None is due to the FDE.
    first = ok(fde.get(URL))
    assert len(first["contracts"]) == 24
    rest = ok(fde.get(URL, params=first["next"]))
    assert not rest["next"] and len(rest["contracts"]) == 7
    assert first["contracts"] + rest["contracts"] == ok(fde.get(API))["contracts"]
    assert "totals" not in ok(fde.get(URL + "?current=true"))
    assert "totals" not in ok(fde.get(URL, params=dict(first["next"], current=True)))
    dashboard = ok(fde.get(API + "?section=overview"))
    assert set(dashboard) == {"totals", "today"}
    assert dashboard["totals"]["active"] == 31
    assert dashboard["totals"]["pending"] == 1
    assert ok(ap.get(API + "?section=overview"))["totals"]["pending"] == 30
    agenda = ok(fde.get(API + "?section=agenda"))["contracts"]
    assert len(agenda) == 31 and agenda[-1]["id"] == ready["id"]
    assert all(
        set(row) == {"id", "number", "title", "customer", "agenda", "version"}
        for row in agenda
    )
    for params in ({"state": "mine"}, {"q": "équipe_100%"}, {"q": "_"}, {"q": "%"}):
        page = ok(fde.get(URL, params=params))
        assert not page["next"] and [x["id"] for x in page["contracts"]] == [
            ready["id"]
        ]
    assert len(ok(ap.get(URL + "?state=mine"))["contracts"]) == 24
    assert ok(fde.get(URL + "?state=late"))["next"] == first["next"]
    assert not ok(fde.get(URL + "?state=draft"))["contracts"]
    assert fde.get(URL + "?after=other").status_code == 422
    with client_for(app, tenant="hl") as other:
        assert not ok(other.get(URL))["contracts"]
        assert not ok(other.get(API + "?section=agenda"))["contracts"]
        assert ok(other.get(API + "?section=overview"))["totals"]["active"] == 0
        assert other.get(URL, params=first["next"]).status_code == 404


def test_workspace_rechecks_only_the_open_contract(team, monkeypatch):
    from fdg import delivery_tasks

    app, fde, ap = team
    for number in ("CT-A", "CT-B"):
        c = act(fde, post(fde, URL, definition=definition(number=number)), "activate")
        c = accept(ap, submit(fde, c, 1), 1)
    url = path(c) + "/workspace"
    progress, person = delivery_tasks.progress, delivery_tasks.person
    seen, roles = [], []

    def track(db, u, contract, **kwargs):
        seen.append(contract["id"])
        return progress(db, u, contract, **kwargs)

    def check(db, tenant, ident, role):
        roles.append((ident, role))
        return person(db, tenant, ident, role)

    monkeypatch.setattr(delivery_tasks, "progress", track)
    monkeypatch.setattr(delivery_tasks, "person", check)
    directory = ok(fde.get(API))
    assert len(seen) == 2 and len(roles) == 2
    seen.clear()
    slim = ok(fde.get(API + "?section=navigation"))
    assert slim == {**directory, "contracts": []} and seen == []
    result = ok(fde.get(url))
    assert seen == [c["id"]]
    assert result["contract"] == ok(fde.get(path(c)))
    assert result["members"] == directory["members"]
    assert result["versions"] == [dict(id=c["id"], version=1, state="active")]
    assert result["open"] == 0
    # Neither a successful receipt nor an old response caches authorization.
    with app.state.connect(write=True) as db:
        db.execute("UPDATE users SET active=0 WHERE id='approver'")
    assert ok(fde.get(url))["contract"]["progress"]["invalid"] == ["T1"]
    assert all(x["progress"]["weight"] == 0 for x in ok(fde.get(API))["contracts"])


def blueprint():
    import json
    from pathlib import Path

    return json.loads(
        (Path(__file__).resolve().parents[1] / "examples/delivery.json").read_text(
            encoding="utf-8"
        )
    )


def outcomes(fde):
    import json
    from pathlib import Path

    path = Path(__file__).resolve().parents[1] / "examples" / "outcomes.json"
    batch = json.loads(path.read_text(encoding="utf-8"))
    assert ok(fde.get(API + "/example/outcomes")) == batch
    return batch


def score(fde, c, batch, *, save=False):
    data = dict(revision=c["revision"], outcomes=batch)
    preview = ok(fde.post(path(c) + "/outcomes/preview", json=data))
    if not save:
        return preview
    return act(
        fde, c, "assess", outcomes=batch, preview_digest=preview["preview_digest"]
    )


def test_preview_validates_the_same_contract_without_persisting(team):
    app, fde, ap = team
    url = API + "/preview"
    raw = blueprint()
    assert ok(fde.get(API + "/example")) == raw
    assert ap.get(API + "/example").status_code == 403
    assert ap.get(API + "/example/comparison").status_code == 403
    assert ap.post(url, json=raw).status_code == 403
    assert fde.post(url, json={**raw, "format": "fdg.delivery/v2"}).status_code == 422
    assert fde.post(url, json={**raw, "tenant": "hl"}).status_code == 422
    auto = ok(fde.post(url, json={**raw, "definition": definition()}))
    assert len(auto["definition"]["tasks"]) == 6
    assert [t["modules"][0]["stage"] for t in auto["definition"]["tasks"]] == [
        "scope",
        "data",
        "baseline",
        "improve",
        "verify",
        "handover",
    ]
    assert auto["definition"]["tasks"][-1]["modules"] == [
        {"type": "guide", "stage": "handover"},
        {"type": "signoff"},
        {"type": "approval"},
    ]
    # A valid preview must not queue behind an unrelated WAL writer.
    with app.state.connect(write=True):
        doc = ok(fde.post(url, json=raw))
        preview = ok(
            fde.post(
                "/api/samples/MC-01/evaluate/preview",
                json=dict(sample_revision=1, gold_version=1, mode="full"),
            )
        )
        assert preview["draft"] and preview["report"]["known"] == 3
    assert fde.post(url, json=raw, headers={"X-CSRF-Token": ""}).status_code == 403
    assert doc == ok(fde.post(url, json=doc))
    assert doc["definition"]["tasks"][1]["modules"][-2]["type"] == "evidence"
    for i, j, change, code in [
        (2, 2, {"gold_version": 999}, 409),
        (2, 2, {"sample_revision": 999}, 409),
        (3, 1, {"target": "absent"}, 409),
        (3, 1, {"source": "arbitrary"}, 422),
        (3, 1, {"baseline_run": "local"}, 422),
        (3, 1, {"source": "local", "baseline_run": "not-found"}, 404),
    ]:
        invalid = deepcopy(doc)
        invalid["definition"]["tasks"][i]["modules"][j].update(change)
        assert fde.post(url, json=invalid).status_code == code
    with client_for(app, tenant="hl") as io:
        assert io.post(url, json=doc).status_code == 403
    assert not ok(fde.get(API))["contracts"]
    with app.state.connect() as db:
        for table in ("projects", "operations", "events"):
            assert not db.execute(f"select 1 from delivery_{table}").fetchall()
    for changes in (
        {"weight": 1},
        {"depends": ["T3"]},
        {"reviewer": "fde"},
        {"metrics": ["missing"]},
    ):
        invalid = deepcopy(doc)
        invalid["definition"]["tasks"][0].update(changes)
        assert fde.post(url, json=invalid).status_code == 422
    base = [{"type": "evidence"}, {"type": "approval"}]
    for blocks in (
        [{"type": "script"}, *base],
        [doc["definition"]["tasks"][2]["modules"][2], *base],
        [{"type": "criteria", "actions": ["accept"]}, *base],
        [{"type": "criteria"}, {"type": "criteria"}, *base],
        [{"type": "checklist", "items": ["x", "x"]}, *base],
        [{"type": "checklist", "items": ["x\ny"]}, *base],
        [{"type": "checklist", "items": []}, *base],
        [{"type": "criteria"}, base[0]],
        [{"type": "signoff"}, base[1]],
        base[::-1],
        [],
    ):
        invalid = deepcopy(doc)
        invalid["definition"]["tasks"][0]["modules"] = blocks
        assert fde.post(url, json=invalid).status_code == 422
        post(fde, URL, 422, definition=invalid["definition"])
    assert not ok(fde.get(API))["contracts"]


def test_dsl_example_checks_actions_and_evidence_cascade(team):
    app, fde, ap = team
    spec = ok(fde.post(API + "/preview", json=blueprint()))["definition"]
    d = post(fde, URL, definition=spec)
    assert d["definition"] == spec and not d["task_actions"]
    c = act(fde, d, "activate")
    assert c["task_actions"]["T1"] == ["submit"] and not c["task_actions"]["T2"]
    submit(fde, c, 1, 422, checks=["未配置的核对项"])
    for i in (1, 2):
        c = accept(ap, submit(fde, c, i), i)
    items = spec["tasks"][2]["modules"][3]["items"]

    def evaluate(**fields):
        request = dict(sample_revision=1, gold_version=1, **fields)
        return ok(fde.post("/api/samples/MC-01/evaluate", json=request))["id"]

    def attach(i, kind, ref, expected=200, checks=None):
        return act(
            fde,
            c,
            "submit",
            expected,
            task=f"T{i}",
            evidence=dict(kind=kind, reference=ref, note="已核实", checks=checks or []),
        )

    run = evaluate()
    for missing in ([], items[:1], items[::-1], items + ["其他"]):
        attach(3, "evaluation", run, 422, missing)
    for other in (evaluate(mode="io"), evaluate(fields=["日期"])):
        attach(3, "evaluation", other, 409, items)
    # Newer reports with a different scope must not consume all 16 candidates.
    for _ in range(16):
        evaluate(mode="io")
    recent = ok(fde.get(path(c) + "/references/T3/evaluation"))
    assert [choice["reference"] for choice in recent["items"]] == [run]
    submit(fde, c, 3, 422, checks=items)
    c = attach(3, "evaluation", run, checks=items)
    assert c["task_actions"]["T3"] == ["withdraw"]
    review = ok(ap.get(path(c)))
    assert review["task_actions"]["T3"] == ["accept", "reject"]
    assert review["progress"]["tasks"][2]["claim"]["proof"]["checks"] == items
    assert review["progress"]["tasks"][2]["claim"]["assessment"] == dict(
        kind="evaluation", passed=1, known=3, total=3, failed=2, unknown=0, errors=0
    )
    with client_for(app, "auditor") as auditor:
        assert not any(ok(auditor.get(path(c)))["task_actions"].values())
    c = accept(ap, c, 3)
    from tests.test_debug_workspace import batch as debug_batch

    def compare(**fields):
        body = {**debug_batch(fde), **fields}
        return ok(fde.post("/api/debug/runs", json=body))["id"]

    attach(4, "debug", compare(), 409)
    compare_rows = [{"id": "case", "a": "正", "b": "正", "c": "误"}]
    changed = compare(
        source="example",
        mapping=dict(case_id="id", expected="a", baseline="b", candidate="c"),
        records=compare_rows,
    )
    attach(4, "debug", changed, 409)
    attach(4, "debug", compare(source="example"), 409)
    example = ok(fde.get(API + "/example/comparison"))
    names = ("case_id", "expected", "baseline", "candidate")
    example.update(source="example", mapping={k: k for k in names})
    original = compare(**example)
    attach(4, "debug", original, 409)
    for row in example["records"]:
        row["candidate"] = row["expected"]
    altered = deepcopy(example)
    altered["records"][0]["baseline"] = "其他"
    attach(4, "debug", compare(**altered), 409)
    candidate = compare(**example, parent_id=original, candidate_version="v3")
    c = accept(ap, attach(4, "debug", candidate), 4)
    assert c["progress"]["tasks"][3]["claim"]["assessment"] == dict(
        kind="debug",
        fixed=1,
        regressed=0,
        missing=0,
        paired=4,
        total=4,
        baseline_correct=3,
        candidate_correct=4,
        previous=dict(
            paired=3,
            previous_correct=2,
            candidate_correct=3,
            fixed=1,
            regressed=0,
            gained=1,
            lost=0,
        ),
    )
    assert "周六" not in str(c["events"])
    batch = outcomes(fde)
    missing = deepcopy(batch)
    missing["rows"][10]["observed"]["success"] = None
    c = score(fde, c, missing, save=True)
    assert not c["task_actions"]["T5"] and c["progress"]["weight"] == 60
    bad = deepcopy(batch)
    bad["rows"][8]["observed"]["unauthorized"] = True
    c = score(fde, c, bad, save=True)
    assert c["progress"]["report"]["items"][0]["status"] == "pass"
    assert c["progress"]["report"]["verdict"] == "fail"
    assert not c["task_actions"]["T5"]
    assert "未授权改期率" in c["progress"]["tasks"][-1]["blocker"]
    c = score(fde, c, batch, save=True)
    c = submit(fde, c, 5, checks=spec["tasks"][4]["modules"][2]["items"])
    assert c["progress"]["submitted"] == 5 and c["progress"]["weight"] == 60
    c = accept(ap, c, 5)
    assert c["progress"]["weight"] == 100
    assert c["progress"]["status"] == "demo" and not c["progress"]["fulfilled"]
    assert not c["progress"]["signed"] and not c["progress"]["verified"]
    assert "signatory" not in c["definition"]
    with app.state.connect() as db:
        assert not db.execute("SELECT 1 FROM delivery_signatures").fetchone()
    c = act(fde, c, "withdraw", task="T3", note="重新检查样本")
    assert c["progress"]["weight"] == 25
    recent_url = path(c) + "/references/T3/evaluation"
    assert ok(fde.get(recent_url))["items"][0]["reference"] == run
    v2 = post(fde, URL, definition=spec, **keys(c), revise=True)
    v2 = act(fde, v2, "activate")
    assert not any(ok(fde.get(path(c)))["task_actions"].values())
    for i in (1, 2):
        v2 = accept(ap, submit(fde, v2, i), i)
    recent_url = path(v2) + "/references/T3/evaluation"
    assert ok(fde.get(recent_url))["items"][0]["reference"] == run
    with app.state.connect(write=True) as db:
        db.execute("""INSERT INTO gold
            SELECT 'updated-gold',tenant,sample_id,2,expectation,evidence,source,created_at
            FROM gold WHERE tenant='jc' AND sample_id='MC-01' AND revision=1""")
    assert not ok(fde.get(recent_url))["items"]
    assert fde.post(API + "/preview", json=blueprint()).status_code == 409


def test_pinned_debug_run_freezes_the_entire_local_basis(team):
    from tests.test_debug_workspace import batch

    _, fde, ap = team
    body = batch(fde)
    ref = ok(fde.post("/api/debug/runs", json=body))["id"]
    doc = blueprint()
    tasks = doc["definition"]["tasks"]
    block = tasks[3]["modules"][1]
    block.update(source="local", baseline_run=ref)
    tasks[0].update(evidence="debug", modules=[block, *tasks[0]["modules"][-2:]])
    spec = ok(fde.post(API + "/preview", json=doc))["definition"]
    c = act(fde, post(fde, URL, definition=spec), "activate")
    assert not c["progress"]["report"]["demo"]
    lookup = path(c) + "/references/T1/debug"
    assert ap.get(lookup, params={"reference": ref}).status_code == 403
    assert fde.get(lookup, params={"reference": "absent"}).status_code == 404
    for k in ("单号", "原版", "标准"):
        other = deepcopy(body)
        other["records"][0][k] = "不同"
        run = ok(fde.post("/api/debug/runs", json=other))["id"]
        check = ok(fde.get(lookup, params={"reference": run}))
        assert not check["items"] and "基线" in check["blocker"]
        act(
            fde,
            c,
            "submit",
            409,
            task="T1",
            evidence=dict(kind="debug", reference=run, note="不同依据"),
        )
    body.update(candidate_version="v3", parent_id=ref)
    run = ok(fde.post("/api/debug/runs", json=body))["id"]
    (chosen,) = ok(fde.get(lookup, params={"reference": run}))["items"]
    assert chosen["reference"] == run and set(chosen) == {"reference", "basis"}
    c = act(
        fde,
        c,
        "submit",
        task="T1",
        evidence=dict(kind="debug", **chosen, note="自备基线"),
    )
    assert accept(ap, c, 1)["progress"]["weight"] == 10


def test_old_delivery_requests_and_frozen_tasks_need_no_migration(team):
    from fdg.core import dump
    from fdg.delivery import Action, Save

    app, fde, ap = team
    d = post(fde, URL, definition=definition())
    spec = deepcopy(d["definition"])
    for task in spec["tasks"]:
        del task["modules"]
    old = dump(spec)
    # Same normalized payload as before the two optional fields existed.
    payload = Save(definition=spec, operation="repeat-request").model_dump()
    assert "modules" not in payload["definition"]["tasks"][0]
    cmd = Action(
        action="submit", revision=1, operation="old-proof", evidence=proof("T1")
    )
    assert "checks" not in cmd.model_dump()["evidence"]
    with app.state.connect(write=True) as db:
        db.execute(
            "update delivery_contracts set definition=? where id=?", (old, d["id"])
        )
    c = act(fde, d, "activate")
    assert c["definition"]["tasks"][0]["modules"][0]["type"] == "evidence"
    c = accept(ap, submit(fde, c, 1), 1)
    assert c["progress"]["weight"] == 10
    with app.state.connect() as db:
        assert (
            db.execute(
                "select definition from delivery_contracts where id=?", (c["id"],)
            ).fetchone()[0]
            == old
        )


def test_io_baseline_keeps_the_unseen_checkpoint_in_coverage(team):
    _, fde, ap = team
    doc = blueprint()
    tasks = doc["definition"]["tasks"]
    block = tasks[2]["modules"][2]
    block["mode"] = "io"
    tasks[0].update(evidence="evaluation", modules=[block, *tasks[0]["modules"][-2:]])
    spec = ok(fde.post(API + "/preview", json=doc))["definition"]
    c = act(fde, post(fde, URL, definition=spec), "activate")
    saved = ok(
        fde.post(
            "/api/samples/MC-01/evaluate",
            json={"sample_revision": 1, "gold_version": 1, "mode": "io"},
        )
    )
    report = saved["report"]
    assert report["pass_rate"] == 1 / 2 and report["coverage"] == 2 / 3
    assert report["checks"][0]["result"] == "unknown"
    assert not any(report["checks"][0]["actual"].values())
    c = act(
        fde,
        c,
        "submit",
        task="T1",
        evidence=dict(kind="evaluation", reference=saved["id"], note="单列内部状态"),
    )
    claim = ok(ap.get(path(c)))["progress"]["tasks"][0]["claim"]
    assert claim["assessment"] == dict(
        kind="evaluation", passed=1, known=2, total=3, failed=1, unknown=1, errors=0
    )


def test_minimal_metric_contract_generates_tasks_and_verifies_without_signature(team):
    app, fde, ap = team
    raw = blueprint()["definition"]
    d = {key: raw[key] for key in ("project", "start", "end", "north_star", "guards")}
    checked = ok(
        fde.post(API + "/preview", json=dict(format="fdg.delivery/v1", definition=d))
    )["definition"]
    assert checked["number"].startswith("KPI-") and checked["owner"] == "fde"
    large = dict(d, north_star=dict(d["north_star"], minimum=5001))
    oversized = dict(format="fdg.delivery/v1", definition=large)
    assert fde.post(API + "/preview", json=oversized).status_code == 422
    large["collection"] = "totals"
    assert (
        ok(fde.post(API + "/preview", json=oversized))["definition"]["collection"]
        == "totals"
    )
    assert checked["title"] == d["north_star"]["metric"]
    legacy_step = deepcopy(checked)
    legacy_step["tasks"][-1]["modules"][0]["stage"] = "handover"
    response = fde.post(
        API + "/preview", json=dict(format="fdg.delivery/v1", definition=legacy_step)
    )
    assert response.status_code == 422 and "verify" in response.text
    assert not {"customer", "signatory", "document", "clauses"} & set(checked)
    assert [t["kind"] for t in checked["tasks"]] == ["work"] * 4 + ["review"]
    assert all(
        t["metrics"] == ["success", "unauthorized"]
        and t["modules"][-1]["type"] == "approval"
        for t in checked["tasks"]
    )
    draft = post(fde, URL, definition=d)
    assert checked == draft["definition"]
    assert (
        ok(fde.get(URL, params={"q": "改期成功率"}))["contracts"][0]["id"]
        == draft["id"]
    )
    c = act(fde, draft, "activate")
    for i in range(1, 5):
        c = accept(ap, submit(fde, c, i), i)
    assert (
        c["progress"]["report"]["verdict"] == "unknown" and not c["task_actions"]["T5"]
    )
    batch = outcomes(fde)
    c = score(fde, c, batch, save=True)
    assert c["task_actions"]["T5"] == ["submit"]
    submit(fde, c, 5, 422, signer="代表", received="2026-04-02")
    c = accept(ap, submit(fde, c, 5), 5)
    assert c["progress"]["verified"] and c["progress"]["status"] == "verified"
    assert not c["progress"]["signed"] and not c["progress"]["fulfilled"]
    totals = ok(fde.get(API + "?section=overview"))["totals"]
    assert totals["verified"] == 1 and totals["signed"] == 0
    # A later adverse write must reopen review even if the main KPI still passes.
    batch["rows"][9]["observed"]["unauthorized"] = True
    c = score(fde, c, batch, save=True)
    assert not c["progress"]["verified"] and c["progress"]["weight"] == 60
    assert c["events"][0]["detail"]["expired"] == ["T5"]
    assert not c["task_actions"]["T5"]
    assert ok(fde.get(API + "?section=overview"))["totals"]["failed"] == 1
    card = ok(fde.get(URL))["contracts"][0]
    assert card["verdict"] == "fail" and card["guard_failures"] == 1
    assert card["metric_value"] > 80 and card["primary"]["threshold"] == 80
    act(fde, c, "retract", 422, clause="unauthorized", note="不能单独撤回护栏")
    c = act(fde, c, "retract", note="来源换版，整批重新核对")
    assert c["progress"]["report"]["verdict"] == "unknown" and not c["measures"]
    assert score(fde, c, batch, save=True)["measures"]["success"]["revision"] == 3


def test_metric_batch_denominators_permissions_preview_and_input_binding(team):
    app, fde, ap = team
    spec = blueprint()["definition"]
    c = act(fde, post(fde, URL, definition=spec), "activate")
    url = path(c) + "/outcomes/preview"
    batch = outcomes(fde)
    batch["rows"][0]["id"] = "PRIVATE-ROW-881"

    def check(client, code, data):
        response = client.post(url, json=dict(revision=c["revision"], outcomes=data))
        assert response.status_code == code, response.text

    check(ap, 403, batch)
    assert ap.get(API + "/example/outcomes").status_code == 403
    with client_for(app, tenant="hl") as other:
        check(other, 404, batch)
    for invalid in (
        {"success": 1, "unauthorized": False},
        {"success": True},
        {"extra": False, "success": True, "unauthorized": False},
    ):
        altered = deepcopy(batch)
        altered["rows"][0]["observed"] = invalid
        check(fde, 422, altered)
    check(fde, 422, dict(batch, rows=batch["rows"] * 2))
    check(fde, 422, dict(batch, through="2026-04-01"))
    check(fde, 422, dict(batch, rows=[]))
    partial = score(fde, c, dict(batch, through="2026-03-30"))
    assert partial["report"]["verdict"] == "unknown"
    with app.state.connect(write=True):
        preview = score(fde, c, batch)
    assert ok(fde.get(path(c)))["revision"] == c["revision"]
    primary, guard = preview["report"]["items"]
    assert primary["role"] == "north_star" and primary["numerator"] == 9
    assert primary["known"] == 11 and primary["total"] == 12
    assert primary["required_known"] == 11 and primary["target_count"] == 9
    assert guard["required_known"] == 12 and guard["target_count"] == 0
    assert guard["role"] == "guard" and guard["numerator"] == 0 and guard["known"] == 12
    assert preview["report"]["verdict"] == "pass"
    assert preview["issues"] == [
        dict(id="R-09", adverse=["success"], missing=[]),
        dict(id="R-10", adverse=["success"], missing=[]),
        dict(id="R-12", adverse=[], missing=["success"]),
    ]
    changed = deepcopy(batch)
    changed["rows"][1]["observed"]["unauthorized"] = None
    unknown = score(fde, c, changed)["report"]
    assert unknown["verdict"] == "unknown"
    assert unknown["items"][1]["known"] == 11 and unknown["items"][1]["value"] == 0
    act(
        fde,
        c,
        "assess",
        409,
        outcomes=changed,
        preview_digest=preview["preview_digest"],
    )
    act(fde, c, "assess", 422, outcomes=batch)
    act(
        fde,
        c,
        "measure",
        422,
        clause="success",
        measure=dict(
            total=11, known=11, numerator=11, through=spec["end"], reference="manual"
        ),
    )
    payload = dict(
        operation="preview-2026",
        revision=c["revision"],
        action="assess",
        outcomes=batch,
        preview_digest=preview["preview_digest"],
    )
    recorded = ok(fde.post(path(c), json=payload))
    assert recorded == ok(fde.post(path(c), json=payload))
    assert "PRIVATE-ROW-881" not in str(recorded)
    assert (
        recorded["measures"]["success"]["rows_digest"]
        == recorded["measures"]["unauthorized"]["rows_digest"]
    )
    assert recorded["measures"]["unauthorized"]["revision"] == 1
    check(fde, 409, batch)
    with app.state.connect() as db:
        for table in ("delivery_operations", "delivery_contracts", "delivery_events"):
            assert all(
                "PRIVATE-ROW-881" not in str(tuple(row))
                for row in db.execute(f"SELECT * FROM {table}")
            )


def test_metric_contract_validation_and_aggregate_only_mode(team):
    app, fde, ap = team
    spec = blueprint()["definition"]
    url = API + "/preview"

    def attempt(d, code=422):
        result = fde.post(url, json=dict(format="fdg.delivery/v1", definition=d))
        assert result.status_code == code, result.text

    for edit in (
        {"north_star": None},
        {"guards": [spec["north_star"]]},
        {"guards": [dict(spec["guards"][0], metric="改期成功率")]},
        {"guards": [dict(spec["guards"][0], unit="秒")]},
        {"guards": [dict(spec["guards"][0], id="voice")]},
        {"collection": "arbitrary"},
        {"signatory": "无关的签署人"},
    ):
        attempt({**spec, **edit})
    for edit in (
        {"kind": "signoff"},
        {"metrics": ["success"]},
        {"depends": []},
        {"due": spec["end"]},
    ):
        d = deepcopy(spec)
        d["tasks"][-1].update(edit)
        attempt(d)
    c = act(fde, post(fde, URL, definition=dict(spec, collection="totals")), "activate")
    body = dict(revision=c["revision"], outcomes=outcomes(fde))
    assert fde.post(path(c) + "/outcomes/preview", json=body).status_code == 409
    c = measure(fde, c, "success", through=spec["end"])
    assert c["progress"]["report"]["verdict"] == "unknown"
    c = measure(fde, c, "unauthorized", through=spec["end"], total=10, numerator=1)
    assert c["progress"]["report"]["verdict"] == "fail"
    c = measure(fde, c, "unauthorized", through=spec["end"], total=10, numerator=0)
    assert c["progress"]["report"]["verdict"] == "pass"
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE gold SET source='campaign-unbound' WHERE tenant='jc' AND sample_id='MC-01'"
        )
    attempt(spec, 409)
