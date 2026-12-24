import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict

from app.api.errors import NotFoundError


@pytest.fixture
def app_with_test_routes(offline_app: FastAPI) -> FastAPI:
    class Payload(BaseModel):
        model_config = ConfigDict(extra="forbid")
        name: str

    @offline_app.get("/_test/boom")
    async def boom() -> None:  # pyright: ignore[reportUnusedFunction]
        raise RuntimeError("SELECT secret FROM internal_table")

    @offline_app.get("/_test/missing")
    async def missing() -> None:  # pyright: ignore[reportUnusedFunction]
        raise NotFoundError

    @offline_app.post("/_test/echo")
    async def echo(payload: Payload) -> Payload:  # pyright: ignore[reportUnusedFunction]
        return payload

    return offline_app


@pytest.fixture
async def client(app_with_test_routes: FastAPI) -> httpx.AsyncClient:
    # raise_app_exceptions=False lets us observe the 500 response the client would see.
    transport = httpx.ASGITransport(app=app_with_test_routes, raise_app_exceptions=False)
    return httpx.AsyncClient(transport=transport, base_url="http://test")


async def test_unknown_route_returns_structured_404(client: httpx.AsyncClient) -> None:
    response = await client.get("/does-not-exist")
    assert response.status_code == 404
    assert response.json()["error"]["code"] == "NOT_FOUND"


async def test_app_error_uses_safe_message(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/missing")
    assert response.status_code == 404
    assert response.json() == {
        "error": {"code": "NOT_FOUND", "message": "The requested resource was not found."}
    }


async def test_unhandled_error_hides_internals(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/boom")
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "INTERNAL_ERROR"
    assert "SELECT" not in response.text
    assert "Traceback" not in response.text


async def test_validation_error_does_not_echo_input(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/_test/echo", json={"name": "ok", "tenant_id": "attacker-supplied-tenant"}
    )
    assert response.status_code == 422
    body = response.json()
    assert body["error"]["code"] == "VALIDATION_ERROR"
    assert "attacker-supplied-tenant" not in response.text


async def test_request_id_header_is_returned(client: httpx.AsyncClient) -> None:
    response = await client.get("/health")
    assert len(response.headers["x-request-id"]) >= 8


async def test_malformed_request_id_is_replaced(client: httpx.AsyncClient) -> None:
    response = await client.get("/health", headers={"X-Request-Id": "bad id\nwith newline"})
    assert response.headers["x-request-id"] != "bad id\nwith newline"
