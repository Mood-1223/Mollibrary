"""Root default entry and static hosting for the legacy Vue frontend at /legacy/."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles


def register_default_entry(app: FastAPI, next_dist_dir: Path, legacy_dist_dir: Path) -> None:
    """Serve / as the new frontend, falling back to /legacy/ or a build hint.

    Must be registered before the legacy SPA catch-all so the default entry wins.
    """
    next_index = Path(next_dist_dir) / "index.html"
    legacy_root = Path(legacy_dist_dir)

    async def default_entry() -> Response:
        if next_index.is_file():
            return RedirectResponse("/next/")
        if legacy_root.exists():
            return RedirectResponse("/legacy/")
        return JSONResponse(
            {"hint": "前端尚未构建：cd webui/frontend-next && npm install && npm run build"}
        )

    app.add_api_route("/", default_entry, methods=["GET"], include_in_schema=False)


def register_frontend_legacy(app: FastAPI, dist_dir: Path) -> None:
    """Register /legacy/ pages and assets before the legacy SPA catch-all.

    The legacy app is a hash-router SPA whose built index.html references
    absolute /assets/... paths, so the top-level /assets mount must stay
    registered for it to work under /legacy/.
    """
    root = Path(dist_dir).resolve()
    assets = root / "assets"
    app.mount("/assets", StaticFiles(directory=str(assets), check_dir=False), name="assets")
    app.mount(
        "/legacy/assets",
        StaticFiles(directory=str(assets), check_dir=False),
        name="legacy-assets",
    )

    async def serve_index() -> FileResponse:
        return FileResponse(root / "index.html")

    async def serve_deep_link(full_path: str) -> FileResponse:
        target = (root / full_path).resolve()
        if target.is_relative_to(root) and target.is_file():
            return FileResponse(target)
        return await serve_index()

    app.add_api_route("/legacy", serve_index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/legacy/", serve_index, methods=["GET"], include_in_schema=False)
    app.add_api_route(
        "/legacy/{full_path:path}",
        serve_deep_link,
        methods=["GET"],
        include_in_schema=False,
    )
