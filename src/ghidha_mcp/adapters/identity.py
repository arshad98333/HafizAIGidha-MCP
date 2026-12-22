"""The one place that picks an Azure credential.

DefaultAzureCredential is deliberately not used: it would pick up a client secret from the environment.
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from typing import Any

from ghidha_mcp.settings import Settings


def azure_credential(settings: Settings) -> Any:
    """Async credential: the managed identity in Azure, `az login` / `azd auth login` on a laptop."""
    from azure.identity.aio import (
        AzureCliCredential,
        AzureDeveloperCliCredential,
        ChainedTokenCredential,
        ManagedIdentityCredential,
    )

    if settings.env == "azure":
        return ManagedIdentityCredential(client_id=settings.azure_client_id)
    tenant = settings.azure_tenant_id or ""
    return ChainedTokenCredential(AzureDeveloperCliCredential(tenant_id=tenant), AzureCliCredential(tenant_id=tenant))


def token_provider(credential: Any, scope: str) -> Callable[[], Awaitable[str]]:
    """Keeps a token until five minutes before it ends. The `az` and `azd` credentials keep nothing themselves and
    start a new process for every token, which takes seconds."""
    token, ends = "", 0.0
    lock = asyncio.Lock()

    async def get() -> str:
        nonlocal token, ends
        async with lock:
            if time.time() > ends - 300:
                new = await credential.get_token(scope)
                token, ends = str(new.token), float(new.expires_on)
            return token

    return get
