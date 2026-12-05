"""Static hosting for the parallel Vue frontend at /next/."""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles


def register_frontend_next(app: FastAPI, dist_dir: Path) -> None:
    """Register /next/ assets and history fallback before the legacy SPA catch-all.

    Routes are registered even before a frontend build exists. In that case page
    requests return a clear 503 and never fall through to the legacy application.
    """
    root = Path(dist_dir).resolve()
    assets = root / "assets"
    app.mount(
        "/next/assets",
        StaticFiles(directory=str(assets), check_dir=False),
        name="frontend-next-assets",
    )

    async def serve_index() -> FileResponse:
        index = root / "index.html"
        if not index.is_file():
            raise HTTPException(503, "新前端尚未构建")
        return FileResponse(index)

    async def serve_deep_link(full_path: str) -> FileResponse:
        target = (root / full_path).resolve()
        if target.is_relative_to(root) and target.is_file():
            return FileResponse(target)
        return await serve_index()

    app.add_api_route("/next", serve_index, methods=["GET"], include_in_schema=False)
    app.add_api_route("/next/", serve_index, methods=["GET"], include_in_schema=False)
    app.add_api_route(
        "/next/{full_path:path}",
        serve_deep_link,
        methods=["GET"],
        include_in_schema=False,
    )
