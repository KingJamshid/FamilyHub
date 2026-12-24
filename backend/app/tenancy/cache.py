"""Cache keys that can never collide across tenant or user boundaries.

There is no cache backend yet; anything cached later must build its key here.
"""

from typing import Literal

from app.tenancy.context import TenantContext


def tenant_cache_key(
    ctx: TenantContext, scope: Literal["user", "tenant"], name: str, *parts: str
) -> str:
    """Build a cache key.

    `user` scope: data visible only to this member (the default choice).
    `tenant` scope: data identical for every member of the tenant who may see it.
    The tenant ID is always included.
    """
    prefix = f"t:{ctx.tenant_id}"
    if scope == "user":
        prefix += f":m:{ctx.membership_id}"
    return ":".join((prefix, name, *parts))
