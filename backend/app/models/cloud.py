"""Each family's (or business's) own cloud AI key (BUILD_SPEC §17-18, ADR 0009).

Two switches are still needed: the operator allows cloud models on this server
(`ALLOW_CLOUD_MODELS`), and the tenant's owner or an admin adds the tenant's own key for
one provider (Claude or OpenAI) and chooses a policy. Usage is billed to that account.

* The key is checked with the provider before it's saved, sealed to the tenant, and
  never returned. Only its last four characters are kept in the clear.
* One provider at a time: adding a key for the other provider replaces the current one.
* Removing the key also turns the cloud policy back off.
"""

import hashlib
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

import structlog
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.errors import AppError, PermissionDeniedError
from app.audit.service import record
from app.config.settings import Settings
from app.database.entities import Tenant, TenantAiKey
from app.integrations.secrets import SecretBox, SecretMismatchError
from app.models.base import LLMProvider
from app.tenancy.catalogue import P
from app.tenancy.context import TenantContext
from app.tenancy.permissions import require

logger = structlog.get_logger(__name__)


@dataclass(frozen=True, slots=True)
class ProviderInfo:
    label: str
    console: str  # where to create a key
    models: dict[str, str]  # id -> label, most capable first

    @property
    def default_model(self) -> str:
        return next(iter(self.models))


PROVIDERS: dict[str, ProviderInfo] = {
    "anthropic": ProviderInfo(
        label="Claude (Anthropic)",
        console="platform.claude.com",
        models={
            "claude-opus-5": "Claude Opus 5 (most capable)",
            "claude-sonnet-5": "Claude Sonnet 5 (faster, cheaper)",
            "claude-haiku-4-5": "Claude Haiku 4.5 (fastest, cheapest)",
        },
    ),
    "openai": ProviderInfo(
        label="ChatGPT (OpenAI)",
        console="platform.openai.com",
        models={
            "gpt-5.5": "GPT-5.5 (most capable)",
            "gpt-5.4-mini": "GPT-5.4 mini (faster, cheaper)",
            "gpt-5.4-nano": "GPT-5.4 nano (fastest, cheapest)",
        },
    ),
}
# Labels of cloud answers are "<provider>/<model>" (conversations checks these).
CLOUD_PROVIDER_NAMES = tuple(PROVIDERS)


class InvalidCloudKeyError(AppError):
    code = "INVALID_AI_KEY"
    message = "That API key couldn't be used."


class CloudDisabledError(AppError):
    status_code = 403
    code = "CLOUD_AI_DISABLED"
    message = "Cloud AI is switched off on this Jarvis server."


class CloudProvider(LLMProvider, Protocol):
    async def check(self, model: str) -> str | None:
        """None if the key works with `model`, else a message safe to show."""
        ...


def _key_problem(provider: str, key: str) -> str | None:
    """A quick format check, so a key pasted under the wrong provider is caught early."""
    if provider == "anthropic" and not key.startswith("sk-ant-"):
        return "Claude API keys start with sk-ant-."
    if provider == "openai" and (not key.startswith("sk-") or key.startswith("sk-ant-")):
        return "OpenAI API keys start with sk- (and not sk-ant-, which is a Claude key)."
    return None


def _build(provider: str, api_key: str) -> CloudProvider:
    if provider == "openai":
        from app.models.openai_provider import OpenAIProvider

        return OpenAIProvider(api_key)
    from app.models.anthropic_provider import AnthropicProvider

    return AnthropicProvider(api_key)


class CloudProviders:
    """One provider client per key (Claude's is kept so tool turns replay exactly)."""

    def __init__(self, factory: Callable[[str, str], CloudProvider] = _build) -> None:
        self._factory = factory
        self._cache: OrderedDict[bytes, CloudProvider] = OrderedDict()

    def provider(self, provider: str, api_key: str) -> CloudProvider:
        digest = hashlib.sha256(f"{provider}:{api_key}".encode()).digest()
        found = self._cache.get(digest)
        if found is None:
            found = self._cache[digest] = self._factory(provider, api_key)
            while len(self._cache) > 64:
                self._cache.popitem(last=False)
        self._cache.move_to_end(digest)
        return found


def _can_manage(ctx: TenantContext) -> None:
    if ctx.is_child:
        raise PermissionDeniedError
    require(ctx, P.TENANT_MANAGE)


async def tenant_key(session: AsyncSession, ctx: TenantContext) -> TenantAiKey | None:
    return (
        await session.execute(select(TenantAiKey).where(TenantAiKey.tenant_id == ctx.tenant_id))
    ).scalar_one_or_none()


def _open(box: SecretBox, row: TenantAiKey) -> str:
    secret: str = box.open(row.tenant_id, row.id, row.secret_ciphertext)["api_key"]
    return secret


async def tenant_cloud(
    session: AsyncSession,
    ctx: TenantContext,
    settings: Settings,
    box: SecretBox,
    providers: CloudProviders,
) -> tuple[CloudProvider, str] | None:
    """The tenant's cloud provider and model, or None (not allowed here, or no key)."""
    if not settings.allow_cloud_models:
        return None
    row = await tenant_key(session, ctx)
    if row is None or row.provider not in PROVIDERS:
        return None
    try:
        return providers.provider(row.provider, _open(box, row)), row.model
    except SecretMismatchError:
        logger.warning("tenant_ai_key_unreadable", tenant_id=str(ctx.tenant_id))
        return None


async def save_key(
    session: AsyncSession,
    ctx: TenantContext,
    settings: Settings,
    box: SecretBox,
    providers: CloudProviders,
    *,
    provider: str,
    api_key: str | None,
    model: str,
) -> TenantAiKey:
    """Add or replace the key (possibly for the other provider), or just change the model."""
    _can_manage(ctx)
    if not settings.allow_cloud_models:
        raise CloudDisabledError
    info = PROVIDERS.get(provider)
    if info is None:
        raise InvalidCloudKeyError("Choose Claude or OpenAI.")
    if model not in info.models:
        raise InvalidCloudKeyError("Choose one of the listed models.")
    row = await tenant_key(session, ctx)
    new_key = (api_key or "").strip() or None
    if new_key is None and (row is None or row.provider != provider):
        raise InvalidCloudKeyError(f"Enter an API key for {info.label}.")
    if new_key is not None and (problem := _key_problem(provider, new_key)):
        raise InvalidCloudKeyError(problem)
    key = new_key or _open(box, row)  # pyright: ignore[reportArgumentType]
    problem = await providers.provider(provider, key).check(model)
    if problem:
        raise InvalidCloudKeyError(problem)
    if row is None:
        row = TenantAiKey(
            tenant_id=ctx.tenant_id,
            provider=provider,
            model=model,
            secret_ciphertext=b"",
            key_hint=key[-4:],
            set_by_membership_id=ctx.membership_id,
        )
        session.add(row)
        await session.flush()  # the id the seal is bound to
    replaced = new_key is not None
    if replaced:
        row.secret_ciphertext = box.seal(ctx.tenant_id, row.id, {"api_key": key})
        row.key_hint = key[-4:]
        row.set_by_membership_id = ctx.membership_id
    row.provider = provider
    row.model = model
    await session.flush()
    await record(
        session,
        ctx,
        "ai.key_set" if replaced else "ai.model_changed",
        resource_type="tenant",
        resource_id=ctx.tenant_id,
        metadata={"provider": provider, "model": model},
    )
    return row


async def remove_key(session: AsyncSession, ctx: TenantContext) -> None:
    _can_manage(ctx)
    await session.execute(delete(TenantAiKey).where(TenantAiKey.tenant_id == ctx.tenant_id))
    tenant = (await session.execute(select(Tenant).where(Tenant.id == ctx.tenant_id))).scalar_one()
    tenant.settings = {**(tenant.settings or {}), "cloud_ai": "off"}
    await record(session, ctx, "ai.key_removed", resource_type="tenant", resource_id=ctx.tenant_id)
    await session.flush()
