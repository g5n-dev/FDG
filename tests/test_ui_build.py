"""An explicitly requested Next.js deployment must not silently switch UIs."""

from fastapi.testclient import TestClient

from fdg import frontend, main


def test_next_requires_a_complete_build(tmp_path, monkeypatch):
    export = tmp_path / "out"
    export.mkdir()
    monkeypatch.setattr(frontend, "EXPORT", export)
    monkeypatch.setenv("FDG_FRONTEND", "next")
    client = TestClient(main.create_app(tmp_path / "app.db", testing=True))
    for partial in (False, True):
        if partial:
            (export / "index.html").write_text("<html></html>", encoding="utf8")
        root = client.get("/")
        assert root.status_code == 503 and "make build" in root.text
        assert root.headers["cache-control"] == "no-store"
        assert client.get("/_next/static/x.js").status_code == 404
        assert client.get("/api/health").status_code == 200
