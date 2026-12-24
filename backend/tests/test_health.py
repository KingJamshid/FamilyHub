import httpx


async def test_health_is_ok_without_dependencies(offline_client: httpx.AsyncClient) -> None:
    response = await offline_client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_ready_reports_503_when_database_unavailable(
    offline_client: httpx.AsyncClient,
) -> None:
    response = await offline_client.get("/ready")
    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert {"name": "PostgreSQL", "status": "FAIL"} in body["checks"]


async def test_ready_does_not_leak_connection_details(offline_client: httpx.AsyncClient) -> None:
    response = await offline_client.get("/ready")
    text = response.text.lower()
    for leaked in ("127.0.0.1", "jarvis_app", "asyncpg", "connectionrefused", "postgresql+"):
        assert leaked not in text
