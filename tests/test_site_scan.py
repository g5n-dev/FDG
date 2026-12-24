"""Local site grants, structural reuse, and isolation of jobs and draft revisions."""

import json
from threading import Event

import pytest
from pydantic import ValidationError

from fdg import site_browser
from fdg.core import ROOT, dump
from fdg.site_contract import Site
from fdg.site_model import build_report, schema
from tests.support import client_for, fresh_app

API = "/api/capabilities/site-scan"


def config():
    # Baseline covers compatibility with original page-only grants.
    site = json.loads((ROOT / "examples/site-scan.json").read_text(encoding="utf-8"))[0]
    site.pop("openapi_file", None)
    return site


def observation():
    return {
        "pages": [
            {
                "path": "/tickets",
                "fields": [
                    {"label": "会话号", "type": "text"},
                    {"label": "工单号", "type": "text"},
                ],
            },
            {
                "path": "/tickets/{id}",
                "fields": [{"label": "处理天数", "type": "number"}],
            },
            {"path": "/conversations", "fields": [{"label": "会话号", "type": "text"}]},
        ],
        "gaps": [],
    }


@pytest.fixture
def env(tmp_path, monkeypatch):
    app = fresh_app()
    source = tmp_path / "sites.json"
    source.write_text(dump([config()]), encoding="utf-8")
    monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(source))
    data = observation()

    def scan(_site, progress, cancelled):
        assert not cancelled()
        progress("login", 0)
        progress("scanning", 1)
        return data

    monkeypatch.setattr(site_browser, "scan", scan)
    with client_for(app) as c:
        yield app, c, source, data
        wait(app)
    app.state.tmpdir.cleanup()


def wait(app):
    thread = getattr(app.state, "site_thread", None)
    if thread:
        thread.join(5)
        assert not thread.is_alive()


def start(c, op="operation-a", **extra):
    return c.post(
        API + "/start", json={"url": config()["url"], "operation_id": op, **extra}
    )


def completed(env, op="operation-a"):
    app, c, _, _ = env
    job = start(c, op).raise_for_status().json()
    wait(app)
    return c.get(API + "/jobs/" + job["id"]).raise_for_status().json()


def save(c, job, **updates):
    return c.post(
        API + "/jobs/" + job["id"] + "/save",
        json={
            "base_revision": job["base_revision"],
            "model_version": job["report"]["model_version"],
            **updates,
        },
    )


def test_login_state_retries_revision_scope_and_lost_receipt(env):
    app, c, _, data = env
    job = completed(env)
    report = job["report"]
    assert job["status"] == "ready" and job["count"] == 3
    assert report["match"] == "new" and report["basis"] == "none" and not report["gaps"]
    assert report["candidates"] == [
        {"source": "会话", "target": "工单", "field": "会话号"}
    ]
    assert start(c).json() == job
    assert save(c, job, base_revision=2).status_code == 409
    assert save(c, job, model_version="0" * 16).status_code == 409
    assert save(c, job, report=report).status_code == 422
    saved = save(c, job).raise_for_status().json()
    assert saved["revision"] == 1 and saved == save(c, job).json()
    assert c.get(API).json()["sites"][0]["saved"] == saved
    with client_for(app) as other:
        assert other.get(API + "/jobs/" + job["id"]).status_code == 404
        site = other.get(API).json()["sites"][0]
        assert site["job"] is None and site["saved"] == saved
    with app.state.connect() as db:
        assert db.execute("SELECT COUNT(*) FROM cap_site_templates").fetchone()[0] == 0
        events = db.execute(
            "SELECT action,detail FROM events WHERE action LIKE 'cap.site.%' ORDER BY id"
        ).fetchall()
        assert [r[0] for r in events] == [
            "cap.site.start",
            "cap.site.ready",
            "cap.site.save",
        ]
        assert all("会话号" not in r[1] and "127.0.0.1" not in r[1] for r in events)
    data["pages"].reverse()
    again = completed(env, "operation-b")
    assert again["report"]["fingerprint"] == report["fingerprint"]
    assert again["report"]["match"] == "exact" and again["report"]["basis"] == "tenant"
    assert save(c, job).status_code == 404 and start(c).status_code == 409
    data["pages"][1]["fields"][0]["type"] = "unknown"
    data["pages"][0]["fields"].append({"label": "新字段", "type": "enum"})
    delta = completed(env, "operation-c")
    assert delta["report"]["match"] == "partial"
    assert delta["report"]["diff"]["changed"] == ["工单 · 详情 · 处理天数"]
    assert delta["report"]["diff"]["added"] == ["会话 · 列表 · 新字段"]
    assert save(c, delta).json()["revision"] == 2


def test_incomplete_page_or_stale_grant_never_publishes(env):
    app, c, source, data = env
    data["pages"].pop()
    job = completed(env)
    assert job["report"]["gaps"] and save(c, job).status_code == 409
    source.write_text("[]")
    assert c.get(API).json()["sites"] == []
    assert save(c, job).status_code == 404
    assert start(c).status_code == 403
    source.write_text(dump([config()]))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET config='{}' WHERE tenant='jc' AND id='booking'")
    assert c.get(API).json()["sites"][0]["job"] is None
    assert save(c, job).status_code == 404
    with app.state.connect(write=True) as db:
        db.execute("UPDATE targets SET mode='io' WHERE tenant='jc'")
    assert c.get(API).json()["sites"] == []


def test_only_full_fde_may_start_exact_prebound_site(env, monkeypatch):
    app, c, source, _ = env
    for user, tenant in [
        ("admin", "jc"),
        ("fde", "hl"),
        ("expert1", "jc"),
        ("auditor", "jc"),
    ]:
        with client_for(app, user, tenant) as denied:
            assert (
                start(denied).status_code == 403 and denied.get(API).status_code == 403
            )
    assert start(c, url=config()["url"] + "?other=1").status_code == 403
    assert start(c, tenant="hl").status_code == 422
    assert start(c, password="not-accepted").status_code == 422
    source.write_text(dump([config(), config()]))
    assert c.get(API).status_code == 503
    source.write_text('[{"bad":"a","bad":"b"}]')
    assert start(c).status_code == 503
    monkeypatch.delenv("FDG_BROWSER_SITES_FILE")
    assert c.get(API).json() == {"tenant": "jc", "sites": []}
    assert not hasattr(app.state, "site_thread")


@pytest.mark.parametrize("reason", ["cancel", "logout", "revoke", "rebind"])
def test_while_waiting_for_login_recheck_grant_before_any_result(
    env, monkeypatch, reason
):
    app, c, source, _ = env
    ready, release = Event(), Event()

    def wait_login(site, progress, cancelled):
        progress("login", 0)
        ready.set()
        release.wait(3)
        return observation()

    monkeypatch.setattr(site_browser, "scan", wait_login)
    job = start(c).raise_for_status().json()
    assert ready.wait(2)
    path = API + "/jobs/" + job["id"]
    try:
        assert c.get(path).json()["status"] == "login"
        assert start(c, "operation-b").status_code == 409
        if reason == "cancel":
            assert c.post(path + "/stop", json={}).json()["status"] == "stopped"
            assert c.post(path + "/stop", json={}).json()["status"] == "stopped"
        elif reason == "logout":
            assert c.post("/api/logout").status_code == 200
        elif reason == "revoke":
            source.write_text("[]")
        else:
            with app.state.connect(write=True) as db:
                db.execute("UPDATE targets SET mode='io' WHERE tenant='jc'")
    finally:
        release.set()
    wait(app)
    with app.state.connect() as db:
        row = db.execute("SELECT status,report FROM cap_site_jobs").fetchone()
        assert tuple(row) == ("stopped", None)


def test_browser_errors_and_unapproved_page_data_are_not_echoed(env, monkeypatch):
    def fail(*_args):
        raise RuntimeError("raw-data-should-not-be-logged")

    monkeypatch.setattr(site_browser, "scan", fail)
    job = completed(env)
    assert (
        job["status"] == "failed"
        and job["report"] is None
        and "raw-data" not in str(job)
    )
    monkeypatch.setattr(site_browser, "scan", lambda *_: {"pages": [], "gaps": []})
    assert completed(env, "empty-job")["status"] == "failed"
    monkeypatch.setattr(
        site_browser,
        "scan",
        lambda *_: {"pages": [{"path": "/other", "fields": []}], "gaps": []},
    )
    assert completed(env, "invalid-job")["status"] == "failed"


def test_template_reuse_is_opt_in_value_free_and_never_shares_other_labels(env):
    app, c, source, data = env
    a = dict(config(), template_group="demo")
    b = dict(
        a,
        tenant="hl",
        url="https://desk.example.invalid/login",
        ready="[data-workspace=hl]",
    )
    source.write_text(dump([a, b]))
    with app.state.connect(write=True) as db:
        db.execute("UPDATE tenants SET mode='full' WHERE id='hl'")
        db.execute("""INSERT INTO targets SELECT 'hl',id,name,kind,mode,config,created_at
                      FROM targets WHERE tenant='jc' AND id='booking'""")
    data["pages"][1]["fields"].append(
        {"label": "甲方专属字段", "type": "enum", "value": "不可存储"}
    )
    original = completed(env)
    assert "不可存储" not in str(original)
    assert save(c, original).status_code == 200
    with app.state.connect() as db:
        features = db.execute("SELECT features FROM cap_site_templates").fetchone()[0]
        assert all(
            word not in features
            for word in ("工单", "甲方", "jc", "127.0", "login", "不可存储")
        )
    data["pages"][1]["fields"].pop()
    data["pages"][1]["fields"][0]["type"] = "unknown"
    with client_for(app, "fde", "hl") as other:
        assert save(other, original).status_code == 404
        assert other.get(API).json()["sites"][0]["saved"] is None

        def next_job(op):
            created = start(other, op, url=b["url"]).raise_for_status().json()
            wait(app)
            return other.get(API + "/jobs/" + created["id"]).json()

        changed = next_job("compare-1")
        report = changed["report"]
        assert report["match"] == "partial" and report["basis"] == "template"
        assert report["diff"]["missing"] and "甲方" not in str(report)
        assert report["pages"][-1]["fields"][0]["suggestion"] == "number"
        assert save(other, changed).status_code == 200
        source.write_text(dump([a, dict(b, template_group="independent")]))
        assert next_job("compare-2")["report"]["basis"] == "none"
        source.write_text(dump([a, dict(b, version="2")]))
        assert next_job("compare-3")["report"]["basis"] == "none"
    with app.state.connect() as db:
        assert (
            db.execute("SELECT features FROM cap_site_templates").fetchone()[0]
            == features
        )


def test_route_ambiguity_and_bounded_paths():
    site = Site(**config())
    origin = site.origin
    assert site.match(origin + "/tickets/T-123").kind == "detail"
    for url in [
        origin + "/tickets/delete",
        origin + "/tickets/1/more",
        origin + "/tickets/2?export",
        origin + "/tickets/%2e",
        origin + "/../tickets",
        "https://other.invalid/tickets",
        "https://a:b@other.invalid/tickets",
    ]:
        assert site.match(url) is None
    for url in [
        "http://not-local.invalid/",
        "https://user:password@host.invalid/",
        "https://site.invalid/login?token=1",
    ]:
        with pytest.raises(ValidationError):
            Site(**dict(config(), url=url))
    site.pages.append(site.pages[1].model_copy(update={"path": "/tickets/T-123"}))
    assert site.match(origin + "/tickets/T-123") is None


def test_schema_is_independent_of_link_or_field_order_and_redacts_unsafe_labels():
    site = Site(**config())
    raw = observation()
    first = build_report(site, raw, "binding")
    raw["pages"][0]["fields"].reverse()
    raw["pages"][1]["fields"].extend(
        [
            {"label": "登录密码", "type": "text"},
            {"label": "test@example.invalid", "type": "text"},
        ]
    )
    later = build_report(site, raw, "other", template=schema(first["pages"]))
    assert later["fingerprint"] == first["fingerprint"]
    assert later["model_version"] != first["model_version"]
    assert later["match"] == "exact" and "密码" not in str(later)


def test_multiple_installations_share_rules_not_access(env):
    from fdg.site_contract import configured_sites

    _, c, source, _ = env
    record = config()
    first = {k: record.pop(k) for k in ["tenant", "target", "url", "ready"]}
    other = dict(
        first,
        tenant="onboarding",
        target="another",
        url="https://other.invalid/login",
        ready="#second",
    )
    source.write_text(dump([{**record, "installations": [first, other]}]))
    assert configured_sites("jc")[0].pages == configured_sites("onboarding")[0].pages
    assert "other.invalid" not in c.get(API).text
    source.write_text(
        dump(
            [
                {
                    **record,
                    "installations": [first, {**other, "read_paths": ["/additional"]}],
                }
            ]
        )
    )
    assert c.get(API).status_code == 503


def test_ambiguous_object_name_blocks_exact_reuse():
    raw = observation()
    cfg = config()
    cfg["pages"][-1]["name"] = "工单"
    site = Site(**cfg)
    report = build_report(site, raw, "test")
    assert "同名页面" in str(report["gaps"])
    assert build_report(site, raw, "test", previous=report)["match"] != "exact"


def contract_config(source):
    source.write_text(
        dump([dict(config(), openapi_file="api.json", template_group="desk")])
    )
    doc = json.loads((ROOT / "examples/site-openapi.json").read_text(encoding="utf-8"))
    sidecar = source.parent / "api.json"
    sidecar.write_text(dump(doc))
    return sidecar, doc


def test_authorized_interfaces_are_part_of_review_revision_and_structure(env):
    app, c, source, _ = env
    sidecar, doc = contract_config(source)
    status = doc["components"]["schemas"]["Ticket"]["properties"]["status"]
    status["example"] = "仅限演练的示例值"
    sidecar.write_text(dump(doc))
    assert c.get(API).json()["sites"][0]["has_contract"]
    initial = completed(env)
    report = initial["report"]
    model = report["contracts"]
    assert model["declared"] == model["modeled"] == len(model["objects"]) == 4
    assert not report["gaps"] and "仅限演练" not in str(report)
    ops = {op["operation_id"]: op for op in model["operations"]}
    assert ops["getTicket"]["pages"] == ["/tickets/{id}"]
    create = ops["createTicket"]
    assert create["pages"] == []
    assert [item["status"] for item in create["responses"]] == ["201", "422"]
    assert create["request"][0]["fields"][-1]["nullable"]
    status["type"] = "integer"
    sidecar.write_text(dump(doc))
    assert save(c, initial).status_code == 409
    assert c.get(API).json()["sites"][0]["saved"] is None
    # Example changes and object key ordering do not affect the structural version.
    sidecar.write_bytes((ROOT / "examples/site-openapi.json").read_bytes())
    assert save(c, initial).raise_for_status().json()["report"] == report
    with app.state.connect() as db:
        features = db.execute("SELECT features FROM cap_site_templates").fetchone()[0]
        assert all(
            k not in features for k in ("api/", "Ticket", "conversationId", "status")
        )
    sidecar.write_text(dump(doc))
    updated = completed(env, "changed-contract")["report"]
    assert updated["match"] == "partial" and updated["basis"] == "tenant"
    assert updated["fingerprint"] != report["fingerprint"]
    assert updated["model_version"] != report["model_version"]
    assert set(updated["diff"]["changed"]) == {
        "接口 GET /api/tickets",
        "接口 POST /api/tickets",
        "接口 GET /api/tickets/{id}",
        "数据对象 Ticket",
    }


@pytest.mark.parametrize("issue", ["missing", "invalid", "unread_page", "outside"])
def test_invalid_declarations_only_show_a_preview(env, tmp_path, issue, monkeypatch):
    _, c, source, _ = env
    sidecar, doc = contract_config(source)
    if issue == "missing":
        sidecar.unlink()
    elif issue == "invalid":
        sidecar.write_text('{"not-public":')
    elif issue == "unread_page":
        doc["paths"]["/api/tickets"]["get"]["x-fdg-pages"] = ["/not-public"]
        sidecar.write_text(dump(doc))
    else:
        nested = tmp_path / "sites"
        nested.mkdir()
        manifest = nested / "sites.json"
        manifest.write_bytes(source.read_bytes())
        (nested / "api.json").symlink_to(sidecar)
        monkeypatch.setenv("FDG_BROWSER_SITES_FILE", str(manifest))
    job = completed(env)
    report = job["report"]
    assert report["gaps"] and "not-public" not in str(report)
    model = report["contracts"]
    if issue == "unread_page":
        assert model["modeled"] == 3 and model["declared"] == 4
    else:
        assert model["gaps"] and not model["operations"]
    assert save(c, job).status_code == 409


def test_contract_export_is_a_relative_local_json():
    for path in (
        "../external.json",
        "/local.json",
        "https://docs.invalid/file.json",
        "api.yaml",
        "a/./b.json",
    ):
        with pytest.raises(ValidationError):
            Site(**dict(config(), openapi_file=path))


def test_dynamic_business_entry_is_private_and_bound_to_the_job(env):
    app, c, source, _ = env
    site = c.get(API).json()["sites"][0]
    root = config()["url"]
    assert site["entry_patterns"] == [root + "tickets/{id}"]
    assert set(site["entries"]) == {root + "conversations", root + "tickets"}
    entry = root + "tickets/T-913490"
    job = start(c, url=entry).raise_for_status().json()
    wait(app)
    assert start(c, url=entry).json()["id"] == job["id"]
    assert start(c, url=entry + "7").status_code == 409
    assert start(c, url=entry + "?x=1").status_code == 403
    assert "T-913490" not in c.get(API).text
    with app.state.connect() as db:
        row = db.execute("SELECT * FROM cap_site_jobs").fetchone()
        assert "T-913490" not in str(dict(row)) and row["entry_key"]
    plain = start(c, "origin-only", url=root.rstrip("/")).raise_for_status().json()
    wait(app)
    assert start(c, "origin-only", url=root).json()["id"] == plain["id"]
    source.write_text(
        dump([config(), dict(config(), target="conflict", url=root + "tickets")])
    )
    assert c.get(API).status_code == 503
