"""One audit scan must retain its first page and scope as more events arrive."""

import pytest
from tests.support import client_for, fresh_app

STAMP = "2026-12-19T17:23:00.000000+00:00"
BASE = "/api/audit"


def insert(db, tenant, names, actor="staff-r17"):
    db.executemany(
        "INSERT INTO events(tenant,actor,role,action,resource,detail,created_at) VALUES (?,?,?,?,?,?,?)",
        [
            (tenant, actor, "fde", "case.diagnosis", n, '{"text":"private-r17"}', STAMP)
            for n in names
        ],
    )


@pytest.fixture
def scene():
    app = fresh_app()
    try:
        with client_for(app, "fde", "jc") as a, client_for(app, "fde", "hl") as b:
            yield app, a, b
    finally:
        app.state.tmpdir.cleanup()


def read(client, **params):
    res = client.get(BASE, params={"with_cursor": True, **params})
    assert res.status_code == 200, res.text
    assert "private-r17" not in res.text
    return res.json()


@pytest.mark.parametrize("count", [0, 1, 99, 100, 101, 200, 201])
def test_audit_fixed_scan_has_no_duplicates_no_phantom_last_page(scene, count):
    app, a, b = scene
    names = [f"SCAN-{n:03d}" for n in range(count)]
    with app.state.connect(write=True) as db:
        insert(db, "jc", names)
        insert(db, "hl", ["SCAN-000"], "other-r17")
    first = read(a, q="SCAN-")
    assert isinstance(first, dict)
    assert len(first["items"]) == min(count, 100)
    assert first["items"] == a.get(BASE, params={"q": "SCAN-"}).json()
    assert isinstance(first["through"], str)
    with app.state.connect(write=True) as db:
        insert(db, "jc", ["SCAN-NEW", "SCAN-NEWER"])
    received = []
    page = first
    while True:
        received.extend(r["resource"] for r in page["items"])
        if not page["next_before"]:
            break
        assert page["next_before"] == str(page["items"][-1]["id"])
        assert len(received) < count
        page = read(a, q="SCAN-", before=page["next_before"], through=first["through"])
        assert page["items"]
    assert received == names[::-1]
    assert read(a, q="SCAN-", through=first["through"]) == first
    assert read(a, q="SCAN-")["items"][0]["resource"] == "SCAN-NEWER"
    other = read(b, q="SCAN-")
    assert [(e["actor"], e["resource"]) for e in other["items"]] == [
        ("other-r17", "SCAN-000")
    ]


def test_audit_literal_resource_actor_and_integer_boundaries(scene):
    app, a, _ = scene
    with app.state.connect(write=True) as db:
        insert(db, "jc", ["r17_10%", "r17X10Z", "r17_10A", "r17X10%"])
    assert [x["resource"] for x in a.get(BASE, params={"q": "r17_10%"}).json()] == [
        "r17_10%"
    ]
    assert len(read(a, q="staff-r17")["items"]) == 4
    assert not read(a, q="private-r17")["items"]
    for bad in (-1, 2**63):
        assert (
            a.get(BASE, params={"through": bad, "with_cursor": True}).status_code == 422
        )
    for name in ["expert1", "expert2"]:
        with client_for(app, name) as denied:
            assert denied.get(BASE, params={"with_cursor": True}).status_code == 403


def test_same_case_id_cannot_link_another_tenant_and_holdout_is_rechecked(scene):
    app, a, b = scene
    issue = a.post(
        "/api/cases",
        json={
            "sample_id": "MC-01",
            "title": "同号原单",
            "reason": "不能出现在审计行内",
        },
    )
    assert issue.status_code == 200
    cid = issue.json()["id"]
    with app.state.connect(write=True) as db:
        insert(db, "hl", [cid], "other-r17")
    first = read(a, q=cid)
    assert first["items"][0]["case_id"] == cid and "同号原单" not in str(first)
    (same,) = read(b, q=cid)["items"]
    assert same["actor"] == "other-r17" and "case_id" not in same
    with client_for(app, "auditor") as viewer:
        assert "case_id" not in read(viewer, q=cid)["items"][0]
    with app.state.connect(write=True) as db:
        db.execute(
            "UPDATE samples SET meta=json_set(meta,'$.holdout',1) WHERE tenant='jc' AND id='MC-01'"
        )
    redacted = read(a, q=cid, through=first["through"])
    assert (
        redacted["items"][0]["resource"] == cid
        and "case_id" not in redacted["items"][0]
    )
    assert a.get("/api/cases", params={"id": cid}).json() == []


def test_audit_cursor_roundtrip_beyond_browser_safe_integer(scene):
    app, a, _ = scene
    base = 2**53 + 1
    with app.state.connect(write=True) as db:
        db.execute("UPDATE sqlite_sequence SET seq=? WHERE name='events'", (base,))
        insert(db, "jc", [f"LARGE-{i}" for i in range(102)])
    first = read(a, q="LARGE-")
    assert first["through"] == str(base + 102)
    assert first["next_before"] == str(base + 3)
    tail = read(a, q="LARGE-", before=first["next_before"], through=first["through"])
    assert [x["resource"] for x in tail["items"]] == ["LARGE-1", "LARGE-0"]
    assert tail["next_before"] is None


def test_audit_scan_ceiling_is_not_a_grant_after_role_change(scene):
    from tests.test_summary_role import REDUCE, RESTORE, SCOPE

    app, a, b = scene
    with app.state.connect(write=True) as db:
        insert(db, "jc", [f"EDGE-{i}" for i in range(101)])
        insert(db, "hl", ["EDGE-0"], "other-r17")
    first = read(a, q="EDGE-")
    page = dict(q="EDGE-", through=first["through"], before=first["next_before"])
    assert read(a, **page)["items"][0]["actor"] == "staff-r17"
    with client_for(app, "admin") as admin:
        assert admin.post(SCOPE, json=REDUCE).status_code == 200
        assert a.get(BASE, params=dict(page, with_cursor=True)).status_code == 401
        with client_for(app) as summary:
            denied = summary.get(BASE, params=dict(page, with_cursor=True))
            assert denied.status_code == 403 and "staff-r17" not in denied.text
            assert read(b, q="EDGE-")["items"][0]["actor"] == "other-r17"
            assert admin.post(SCOPE, json=RESTORE).status_code == 200
            assert (
                summary.get(BASE, params=dict(page, with_cursor=True)).status_code
                == 401
            )
    assert a.get(BASE, params=dict(page, with_cursor=True)).status_code == 401
    with client_for(app) as fresh:
        (last,) = read(fresh, **page)["items"]
        assert last["resource"] == "EDGE-0" and last["actor"] == "staff-r17"
