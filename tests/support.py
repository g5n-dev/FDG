from pathlib import Path
from tempfile import TemporaryDirectory
from fastapi.testclient import TestClient


def fresh_app():
    from fdg.main import create_app

    td = TemporaryDirectory(prefix="fdg-tests-")
    # No lifespan workers under TestClient: they race the scripted drains that
    # drive the automation queue deterministically (core-layer tests only; the
    # browser suites keep workers=True and run under real uvicorn).
    app = create_app(Path(td.name) / "test.sqlite3", testing=True, workers=False)
    app.state.tmpdir = td
    return app


def client_for(app, username="fde", tenant="jc"):
    c = TestClient(app)
    r = c.post(
        "/api/login",
        json={"username": username, "password": "Fdg-test-2026!", "tenant": tenant},
    )
    assert r.status_code == 200, r.text
    c.headers.update({"X-Tenant": tenant, "X-CSRF-Token": r.json()["csrf"]})
    return c
