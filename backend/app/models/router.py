"""Model router (BUILD_SPEC §17, §49): decides which provider and model serve a request.

Chat goes to the local chat model by default. A cloud model (Claude) is a candidate
only when the family has its own key on a server that allows cloud models (cloud.py);
whether a given turn may use it is decided by the caller from the family's cloud policy
and the data involved (§18, §44, conversations.service). Every decision carries a
reason that is logged and shown.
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
        self,
        task: TaskType = TaskType.CHAT,
        *,
        complex_request: bool = False,
        cloud: tuple[LLMProvider, str] | None = None,
        cloud_reason: str | None = None,
        local_note: str | None = None,
    ) -> ModelChoice:
        """`cloud` is the family's own cloud model, if it has one. `cloud_reason` set means
        the caller has checked this turn may go to it; `local_note` says why a turn stayed
        local when a cloud model exists."""
        if cloud_reason and cloud is not None:
            choice = ModelChoice(cloud[0], cloud[1], f"{task.value}: {cloud_reason}")
            logger.info("model_routed", task=task.value, model=choice.label, reason=choice.reason)
            return choice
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
                f"{task.value}: local chat model"
                + (f" ({local_note})" if local_note and cloud else "")
                + ("" if cloud else " (cloud models disabled)"),
            )
        logger.info("model_routed", task=task.value, model=choice.label, reason=choice.reason)
        return choice

    def embedding(self) -> EmbeddingChoice | None:
        """None when no embedding model is configured (retrieval falls back to keywords)."""
        if self._embedder is None or not self._embedding_model:
            return None
        return EmbeddingChoice(self._embedder, self._embedding_model)
