from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse
from fastapi.testclient import TestClient

from webui.routers.frontend_legacy import register_default_entry, register_frontend_legacy
from webui.routers.frontend_next import register_frontend_next


def build_app(tmp_path: Path, *, next_built: bool, legacy_built: bool) -> FastAPI:
    next_dist = tmp_path / "next-dist"
    legacy_dist = tmp_path / "legacy-dist"
    if next_built:
        (next_dist / "assets").mkdir(parents=True)
        (next_dist / "index.html").write_text("<html>next</html>", encoding="utf-8")
        (next_dist / "assets" / "next.js").write_text("console.log('next')", encoding="utf-8")
    if legacy_built:
        (legacy_dist / "assets").mkdir(parents=True)
        (legacy_dist / "index.html").write_text("<html>legacy</html>", encoding="utf-8")
        (legacy_dist / "assets" / "legacy.js").write_text("console.log('legacy')", encoding="utf-8")
        (legacy_dist / "favicon.svg").write_text("<svg/>", encoding="utf-8")

    app = FastAPI()
    register_frontend_next(app, next_dist)
    register_default_entry(app, next_dist, legacy_dist)
    if legacy_dist.exists():
        register_frontend_legacy(app, legacy_dist)

        @app.get("/{full_path:path}")
        async def spa(full_path: str) -> FileResponse:
            target = (legacy_dist / full_path).resolve()
            if full_path and target.is_relative_to(legacy_dist) and target.is_file():
                return FileResponse(target)
            return FileResponse(legacy_dist / "index.html")
    return app


def test_root_redirects_to_next_when_new_frontend_is_built(tmp_path):
    app = build_app(tmp_path, next_built=True, legacy_built=True)

    with TestClient(app, follow_redirects=False) as client:
        response = client.get("/")

    assert response.status_code == 307
    assert response.headers["location"] == "/next/"


def test_root_falls_back_to_legacy_when_next_is_unbuilt(tmp_path):
    app = build_app(tmp_path, next_built=False, legacy_built=True)

    with TestClient(app, follow_redirects=False) as client:
        response = client.get("/")

    assert response.status_code == 307
    assert response.headers["location"] == "/legacy/"


def test_root_reports_build_hint_when_no_frontend_is_built(tmp_path):
    app = build_app(tmp_path, next_built=False, legacy_built=False)

    with TestClient(app) as client:
        response = client.get("/")

    assert response.status_code == 200
    assert "前端尚未构建" in response.json()["hint"]


def test_next_entry_still_serves_index_and_deep_links(tmp_path):
    app = build_app(tmp_path, next_built=True, legacy_built=True)

    with TestClient(app) as client:
        assert client.get("/next/").text == "<html>next</html>"
        assert client.get("/next/library").text == "<html>next</html>"
        assert client.get("/next/assets/next.js").text == "console.log('next')"


def test_legacy_serves_index_for_pages_and_hash_router_deep_links(tmp_path):
    app = build_app(tmp_path, next_built=True, legacy_built=True)

    with TestClient(app) as client:
        for path in ("/legacy", "/legacy/", "/legacy/library", "/legacy/doc/deep"):
            response = client.get(path)
            assert response.status_code == 200
            assert response.headers["content-type"].startswith("text/html")
            assert response.text == "<html>legacy</html>"


def test_legacy_assets_are_served_from_both_mounts_and_prefix(tmp_path):
    app = build_app(tmp_path, next_built=True, legacy_built=True)

    with TestClient(app) as client:
        assert client.get("/assets/legacy.js").text == "console.log('legacy')"
        assert client.get("/legacy/assets/legacy.js").text == "console.log('legacy')"
        assert client.get("/legacy/favicon.svg").text == "<svg/>"
        # 路径穿越不会离开旧前端 dist 目录
        traversal = client.get("/legacy/../secret.txt")
        assert "secret" not in traversal.text


def test_legacy_routes_take_priority_over_legacy_spa_catch_all(tmp_path):
    app = build_app(tmp_path, next_built=True, legacy_built=True)

    with TestClient(app) as client:
        # 旧 catch-all 保留未知根路径返回旧界面的历史行为
        assert client.get("/old-route").text == "<html>legacy</html>"
        # /next/ 与 /legacy/ 都不被旧 catch-all 吞掉
        assert client.get("/next/library").text == "<html>next</html>"
        assert client.get("/legacy/library").text == "<html>legacy</html>"
