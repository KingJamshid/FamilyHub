"""Model router (BUILD_SPEC §17, §49): decides which provider and model serve a request.

Phase 3 is local-only: chat goes to the configured local chat model, embeddings to the
configured embedding model. Cloud escalation (Phase 5) will add candidates here, gated by
tenant policy and data classification (§18, §44). Every decision carries a reason that
is logged and shown in the UI.
"""

from dataclasses import dataclass
from enum import StrEnum

import structlog

from app.models.base import EmbeddingProvider, LLMProvider

logger = structlog.get_logger(__name__)


class TaskType(StrEnum):
    CHAT = "chat"
    SUMMARISE = "summarise"
    EXTRACTION = "extraction"


class ModelNotConfiguredError(Exception):
    pass


@dataclass(frozen=True, slots=True)
class ModelChoice:
    provider: LLMProvider
    model: str
    reason: str

    @property
    def label(self) -> str:
        return f"{self.provider.name}/{self.model}"


@dataclass(frozen=True, slots=True)
class EmbeddingChoice:
    provider: EmbeddingProvider
    model: str


class ModelRouter:
    def __init__(
        self,
        *,
        local_llm: LLMProvider | None,
        chat_model: str | None,
        reasoning_model: str | None,
        embedder: EmbeddingProvider | None,
        embedding_model: str | None,
    ) -> None:
        self._local_llm = local_llm
        self._chat_model = chat_model
        self._reasoning_model = reasoning_model
        self._embedder = embedder
        self._embedding_model = embedding_model

    def choose(
        self, task: TaskType = TaskType.CHAT, *, complex_request: bool = False
    ) -> ModelChoice:
        if self._local_llm is None or not self._chat_model:
            raise ModelNotConfiguredError("No local chat model is configured")
        if complex_request and self._reasoning_model:
            choice = ModelChoice(
                self._local_llm, self._reasoning_model, "complex request: local reasoning model"
            )
        else:
            choice = ModelChoice(
                self._local_llm,
                self._chat_model,
                f"{task.value}: local chat model (cloud models disabled)",
            )
        logger.info("model_routed", task=task.value, model=choice.label, reason=choice.reason)
        return choice

    def embedding(self) -> EmbeddingChoice | None:
        """None when no embedding model is configured (retrieval falls back to keywords)."""
        if self._embedder is None or not self._embedding_model:
            return None
        return EmbeddingChoice(self._embedder, self._embedding_model)
