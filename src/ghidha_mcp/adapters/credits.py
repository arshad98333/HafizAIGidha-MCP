"""Per-tenant web credits: checked before a call, recorded after it, open when the counter is down."""

from __future__ import annotations

import logging
from collections import defaultdict
from datetime import datetime
from typing import Any, Protocol

from ghidha_mcp import telemetry
from ghidha_mcp.errors import CreditsExhausted
from ghidha_mcp.models import now

log = logging.getLogger(__name__)


class Counter(Protocol):
    async def read(self, keys: list[str]) -> list[int]: ...
    async def add(self, amounts: dict[str, int], ttl_s: int) -> None: ...
    async def close(self) -> None: ...


class MemoryCounter:
    def __init__(self) -> None:
        self._values: defaultdict[str, int] = defaultdict(int)

    async def read(self, keys: list[str]) -> list[int]:
        return [self._values[k] for k in keys]

    async def add(self, amounts: dict[str, int], ttl_s: int) -> None:
        for key, amount in amounts.items():
            self._values[key] += amount

    async def close(self) -> None:
        return None


class RedisCounter:
    def __init__(self, client: Any) -> None:
        self._redis = client

    @classmethod
    def for_azure(cls, host: str, port: int, principal_id: str, credential: Any) -> RedisCounter:
        """Entra-only sign-in: each new connection asks for a current token."""
        from redis.asyncio import Redis
        from redis.credentials import CredentialProvider

        class EntraProvider(CredentialProvider):
            def get_credentials(self) -> tuple[str, str]:
                raise NotImplementedError("async only")

            async def get_credentials_async(self) -> tuple[str, str]:
                token = await credential.get_token("https://redis.azure.com/.default")
                return principal_id, token.token

        return cls(
            Redis(
                host=host,
                port=port,
                ssl=True,
                credential_provider=EntraProvider(),
                socket_timeout=2,
                socket_connect_timeout=3,
                health_check_interval=30,
            )
        )

    async def read(self, keys: list[str]) -> list[int]:
        return [int(v or 0) for v in await self._redis.mget(keys)]

    async def add(self, amounts: dict[str, int], ttl_s: int) -> None:
        async with self._redis.pipeline(transaction=False) as pipe:
            for key, amount in amounts.items():
                pipe.incrby(key, amount)
                pipe.expire(key, ttl_s)
            await pipe.execute()

    async def close(self) -> None:
        await self._redis.aclose()


class WebCredits:
    def __init__(self, counter: Counter, *, daily: int, monthly: int) -> None:
        self._counter, self._daily, self._monthly = counter, daily, monthly

    @staticmethod
    def _keys(tenant: str, at: datetime) -> tuple[str, str]:
        return f"mcp:credits:{tenant}:{at:%Y-%m-%d}", f"mcp:credits:{tenant}:{at:%Y-%m}"

    async def check(self, tenant: str) -> None:
        try:
            day, month = await self._counter.read(list(self._keys(tenant, now())))
        except Exception:
            log.warning("credit_counter_down", exc_info=True)
            telemetry.credit_counter_errors.add(1)
            return
        if day >= self._daily:
            raise CreditsExhausted("Today's web budget is used up. It resets at 00:00 UTC; stored pages still work.")
        if month >= self._monthly:
            raise CreditsExhausted("This month's web budget is used up. Stored pages still work.")

    async def record(self, tenant: str, credits: int) -> None:
        telemetry.web_credits_used.add(credits, {"tenant": tenant})
        try:
            await self._counter.add(dict.fromkeys(self._keys(tenant, now()), credits), ttl_s=40 * 86_400)
        except Exception:
            log.warning("credit_counter_down", exc_info=True)
            telemetry.credit_counter_errors.add(1)

    async def close(self) -> None:
        await self._counter.close()
