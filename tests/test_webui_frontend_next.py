from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from webui.routers.frontend_next import register_frontend_next


def test_frontend_next_serves_index_assets_and_deep_links_before_legacy_fallback(tmp_path):
    dist = tmp_path / "dist"
    (dist / "assets").mkdir(parents=True)
    (dist / "index.html").write_text("<html>new frontend</html>", encoding="utf-8")
    (dist / "assets" / "app.js").write_text("window.ready = true", encoding="utf-8")

    app = FastAPI()
    register_frontend_next(app, dist)

    @app.get("/{path:path}")
    async def legacy(path: str):
        return {"legacy": path}

    with TestClient(app) as client:
        assert client.get("/next").text == "<html>new frontend</html>"
        assert client.get("/next/").text == "<html>new frontend</html>"
        assert client.get("/next/library").text == "<html>new frontend</html>"
        assert client.get("/next/assets/app.js").text == "window.ready = true"
        assert client.get("/old-route").json() == {"legacy": "old-route"}


def test_frontend_next_reports_unbuilt_frontend_without_falling_back(tmp_path):
    app = FastAPI()
    register_frontend_next(app, tmp_path / "missing-dist")

    @app.get("/{path:path}")
    async def legacy(path: str):
        return {"legacy": path}

    with TestClient(app) as client:
        response = client.get("/next/")

    assert response.status_code == 503
    assert response.json() == {"detail": "新前端尚未构建"}
