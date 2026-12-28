"""Serving the built web app (frontend/dist) from the API, so Jarvis has one address.

In development the Vite server (port 5173) serves the app and proxies /api to the API.
Run anywhere else (e.g. behind the Cloudflare tunnel at https://jarvis.example.uk), the API
serves the built app itself: files in dist as they are, and index.html for any other
page address (/week, /settings?section=connections), since the app does its own routing.

This is the last route: the API (/api), the chat connection (/api/v1/chat/ws), Jarvis's
MCP server (/mcp) and /health come first. An unknown /api address stays a JSON 404.
"""

import mimetypes
from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import FileResponse, JSONResponse, Response

from app.api.errors import error_body

# Built files have content hashes in their names (assets/index-3f2a.js): cache them for
# good. The page and the service worker must always be fresh, so updates arrive.
_FOREVER = "public, max-age=31536000, immutable"
_FRESH = "no-cache"
mimetypes.add_type("application/manifest+json", ".webmanifest")


def default_dist() -> Path:
    return Path(__file__).resolve().parents[2] / "frontend" / "dist"


def serve_web_app(app: FastAPI, dist: Path) -> bool:
    """Add the app's pages if it has been built (npm run build). Returns whether it was."""
    root = dist.resolve()
    index = root / "index.html"
    if not index.is_file():
        return False

    @app.get("/{path:path}", include_in_schema=False)
    async def page(path: str) -> Response:  # pyright: ignore[reportUnusedFunction]
        if path == "api" or path.startswith(("api/", "mcp")):
            return JSONResponse(error_body("NOT_FOUND", "Not found."), status_code=404)
        candidate = (root / path).resolve()
        if path and candidate.is_file() and candidate.is_relative_to(root):
            cache = _FOREVER if path.startswith("assets/") else _FRESH
            return FileResponse(candidate, headers={"Cache-Control": cache})
        return FileResponse(index, headers={"Cache-Control": _FRESH})

    return True
