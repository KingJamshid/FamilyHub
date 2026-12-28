"""Serving the built web app from the API (app/web.py), with a stand-in build."""

from pathlib import Path

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.web import serve_web_app


def _app(dist: Path) -> TestClient:
    app = FastAPI()

    @app.get("/api/v1/hello")
    async def hello() -> dict[str, str]:  # pyright: ignore[reportUnusedFunction]
        return {"hello": "world"}

    assert serve_web_app(app, dist)
    return TestClient(app)


def test_pages_files_and_the_api(tmp_path: Path) -> None:
    (tmp_path / "assets").mkdir()
    (tmp_path / "index.html").write_text("<html>Jarvis</html>", encoding="utf-8")
    (tmp_path / "assets" / "index-3f2a.js").write_text("console.log(1)", encoding="utf-8")
    (tmp_path / "sw.js").write_text("self.addEventListener('push', () => {})", encoding="utf-8")
    (tmp_path / "manifest.webmanifest").write_text("{}", encoding="utf-8")
    (tmp_path.parent / "secret.txt").write_text("not served", encoding="utf-8")
    client = _app(tmp_path)

    assert client.get("/api/v1/hello").json() == {"hello": "world"}  # the API comes first
    page = client.get("/settings?section=connections")  # the app's own routing
    assert page.text == "<html>Jarvis</html>" and page.headers["cache-control"] == "no-cache"
    asset = client.get("/assets/index-3f2a.js")
    assert asset.text == "console.log(1)" and "immutable" in asset.headers["cache-control"]
    worker = client.get("/sw.js")
    assert "push" in worker.text and worker.headers["cache-control"] == "no-cache"
    assert (
        client.get("/manifest.webmanifest")
        .headers["content-type"]
        .startswith("application/manifest+json")
    )
    missing = client.get("/api/v1/nope")
    assert missing.status_code == 404 and missing.json()["error"]["code"] == "NOT_FOUND"
    escape = client.get("/..%2Fsecret.txt")
    assert "not served" not in escape.text  # nothing outside the build folder


def test_nothing_is_served_before_a_build(tmp_path: Path) -> None:
    assert not serve_web_app(FastAPI(), tmp_path)
