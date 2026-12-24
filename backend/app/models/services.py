"""Builds the AI services for the app from configuration (stored on app.state.ai)."""

from dataclasses import dataclass

from app.config.settings import Settings
from app.models.ollama import OllamaProvider
from app.models.router import ModelRouter


@dataclass
class AIServices:
    router: ModelRouter
    ollama: OllamaProvider | None = None


def build_ai_services(settings: Settings) -> AIServices:
    ollama = OllamaProvider(
        settings.ollama_base_url,
        timeout=settings.ollama_timeout_seconds,
        dimensions=settings.embedding_dimensions,
    )
    router = ModelRouter(
        local_llm=ollama,
        chat_model=settings.default_chat_model,
        reasoning_model=settings.default_reasoning_model,
        embedder=ollama,
        embedding_model=settings.default_embedding_model,
    )
    return AIServices(router=router, ollama=ollama)
