"""Unit tests: credential encryption, SSRF protection, tool definitions, web search."""

import uuid
from typing import Any

import httpx
import pytest

from app.integrations.secrets import (
    EncryptionUnavailableError,
    SecretBox,
    SecretMismatchError,
    generate_key,
)
from app.tools import web
from app.tools.base import Risk, ToolArgs, ToolDefinition, ToolResult
from app.tools.registry import ToolRegistry, specs

TENANT, OTHER_TENANT, CONNECTION = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()


def test_secrets_round_trip_and_are_bound_to_tenant_and_connection() -> None:
    box = SecretBox([generate_key()])
    sealed = box.seal(TENANT, CONNECTION, {"refresh_token": "rt-123"})
    assert b"rt-123" not in sealed
    assert box.open(TENANT, CONNECTION, sealed) == {"refresh_token": "rt-123"}
    with pytest.raises(SecretMismatchError):
        box.open(OTHER_TENANT, CONNECTION, sealed)  # copied to another tenant's row
    with pytest.raises(SecretMismatchError):
        box.open(TENANT, uuid.uuid4(), sealed)  # swapped between connections


def test_key_rotation_keeps_old_secrets_readable() -> None:
    old, new = generate_key(), generate_key()
    sealed = SecretBox([old]).seal(TENANT, CONNECTION, {"k": "v"})
    assert SecretBox([new, old]).open(TENANT, CONNECTION, sealed) == {"k": "v"}
    with pytest.raises(SecretMismatchError):
        SecretBox([new]).open(TENANT, CONNECTION, sealed)


def test_no_key_means_no_secrets() -> None:
    with pytest.raises(EncryptionUnavailableError):
        SecretBox([]).seal(TENANT, CONNECTION, {"k": "v"})


@pytest.mark.parametrize(
    "url",
    [
        "http://localhost/admin",
        "http://127.0.0.1/",
        "http://[::1]/",
        "http://10.0.0.5/",
        "http://192.168.1.1/router",
        "http://172.16.0.1/",
        "http://169.254.169.254/latest/meta-data/",  # cloud metadata
        "http://0.0.0.0/",
        "http://[::ffff:127.0.0.1]/",
        "file:///etc/passwd",
        "ftp://example.com/",
        "http://user:pass@example.com/",
        "http://8.8.8.8:5432/",  # non-web port
        "gopher://example.com/",
    ],
)
async def test_fetch_refuses_private_and_unusual_addresses(url: str) -> None:
    with pytest.raises(web.BlockedAddressError):
        await web.check_url(url)


async def test_fetch_allows_public_addresses() -> None:
    await web.check_url("https://8.8.8.8/")


def test_high_risk_tools_must_require_confirmation() -> None:
    async def handler(_ctx: Any, _args: Any) -> ToolResult:
        return ToolResult(True, "")

    with pytest.raises(ValueError, match="must require confirmation"):
        ToolDefinition(
            name="x.send",
            version=1,
            description="",
            input_model=ToolArgs,
            handler=handler,
            permissions=(),
            risk=Risk.HIGH,
        )


def test_registry_rejects_duplicates_and_exposes_mcp_shaped_specs() -> None:
    registry = ToolRegistry([web.WEB_SEARCH, web.WEB_FETCH])
    with pytest.raises(ValueError, match="Duplicate"):
        registry.register(web.WEB_SEARCH)
    [search, fetch] = specs(registry.all())
    assert search.name == "web_search"
    assert search.parameters["required"] == ["query"]
    assert fetch.parameters["properties"]["url"]["type"] == "string"
    assert registry.get("web_search") is web.WEB_SEARCH


async def test_google_search_parses_results(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen.update(dict(request.url.params))
        return httpx.Response(
            200,
            json={
                "items": [
                    {"title": "Kew Gardens", "link": "https://kew.org", "snippet": "Open 10-6"}
                ]
            },
        )

    real_client = httpx.AsyncClient

    def mocked_client(**kwargs: Any) -> httpx.AsyncClient:
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(web.httpx, "AsyncClient", mocked_client)
    from pydantic import SecretStr

    from app.tools.base import ToolContext
    from tests.conftest import make_settings

    settings = make_settings(google_search_api_key=SecretStr("k"), google_search_engine_id="cx")
    # Search needs no database; only the child flag of the context matters here.
    ctx: Any = type("C", (), {"is_child": True})()
    engine: Any = None
    tool_ctx = ToolContext(engine, ctx, settings, SecretBox([]))
    result = await web.search(tool_ctx, web.SearchArgs(query="kew opening"))
    assert result.ok
    assert "Kew Gardens" in result.content
    assert seen["safe"] == "active"  # SafeSearch on for children
    assert seen["q"] == "kew opening"


def test_short_follow_ups_are_searched_with_the_question_before() -> None:
    from app.conversations.service import search_query
    from app.models.base import ChatMessage

    history = [
        ChatMessage("user", "when is the mercedes due for insurance renewal"),
        ChatMessage("assistant", "22 March 2027."),
    ]
    assert search_query("policy number?", history) == (
        "when is the mercedes due for insurance renewal policy number?"
    )
    long_question = "what does the Spindrift insurance cover for storm damage at the mooring"
    assert search_query(long_question, history) == long_question
    assert search_query("policy number?", []) == "policy number?"
