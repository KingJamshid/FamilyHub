"""Builds the AI services for the app from configuration (stored on app.state.ai)."""

from dataclasses import dataclass, field

from app.config.settings import Settings
from app.integrations.secrets import SecretBox
from app.models.ollama import OllamaProvider
from app.models.router import ModelRouter
from app.tools.registry import ToolRegistry
from app.voice import VoiceServices, build_voice


@dataclass
class AIServices:
    router: ModelRouter
    tools: ToolRegistry = field(default_factory=ToolRegistry)
    secrets: SecretBox = field(default_factory=lambda: SecretBox([]))
    ollama: OllamaProvider | None = None
    voice: VoiceServices = field(default_factory=VoiceServices)


def default_tools() -> ToolRegistry:
    # Local imports: tool modules import model types.
    from app.integrations.mcp_service import mcp_tools
    from app.tools.calendar import CALENDAR_CREATE, CALENDAR_DELETE, CALENDAR_LIST, CALENDAR_UPDATE
    from app.tools.email import EMAIL_DRAFT, EMAIL_READ, EMAIL_SEARCH, EMAIL_SEND
    from app.tools.reminders import REMINDERS_CANCEL, REMINDERS_CREATE, REMINDERS_LIST
    from app.tools.web import WEB_FETCH, WEB_SEARCH

    return ToolRegistry(
        [
            WEB_SEARCH,
            WEB_FETCH,
            CALENDAR_LIST,
            CALENDAR_CREATE,
            CALENDAR_UPDATE,
            CALENDAR_DELETE,
            EMAIL_SEARCH,
            EMAIL_READ,
            EMAIL_DRAFT,
            EMAIL_SEND,
            REMINDERS_CREATE,
            REMINDERS_LIST,
            REMINDERS_CANCEL,
        ],
        # Each family's switched-on MCP tools, looked up per request.
        sources=[mcp_tools],
    )


def build_ai_services(settings: Settings) -> AIServices:
    ollama = OllamaProvider(
        settings.ollama_base_url,
        timeout=settings.ollama_timeout_seconds,
        dimensions=settings.embedding_dimensions,
    )
    cloud = None
    if settings.allow_cloud_models and settings.anthropic_api_key.get_secret_value():
        from app.models.anthropic_provider import AnthropicProvider

        cloud = AnthropicProvider(settings.anthropic_api_key.get_secret_value())
    router = ModelRouter(
        local_llm=ollama,
        chat_model=settings.default_chat_model,
        reasoning_model=settings.default_reasoning_model,
        embedder=ollama,
        embedding_model=settings.default_embedding_model,
        cloud_llm=cloud,
        cloud_model=settings.cloud_chat_model if cloud else None,
    )
    return AIServices(
        router=router,
        tools=default_tools(),
        secrets=SecretBox.from_settings(settings),
        ollama=ollama,
        voice=build_voice(settings),
    )
