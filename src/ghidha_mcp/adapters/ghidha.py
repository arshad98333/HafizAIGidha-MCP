"""The two calls this service makes to GHIDHA: read corpus sources, send corpus candidates."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any

import httpx
from pydantic import BaseModel

from ghidha_mcp.adapters.keys import Signer, detached_jws
from ghidha_mcp.models import Source


class DeliveryError(Exception):
    def __init__(self, message: str, *, permanent: bool) -> None:
        super().__init__(message)
        self.permanent = permanent


class _Sources(BaseModel):
    corpus_version: str
    sources: list[Source]


class GhidhaClient:
    def __init__(self, http: httpx.AsyncClient, token: Callable[[], Awaitable[str]], signer: Signer) -> None:
        self._http, self._token, self._signer = http, token, signer

    async def corpus_sources(self) -> list[Source]:
        response = await self._http.get("/v1/corpus/sources", headers=await self._auth())
        response.raise_for_status()
        return _Sources.model_validate_json(response.content).sources

    async def send_candidate(self, idempotency_key: str, body: bytes) -> None:
        headers = await self._auth() | {
            "content-type": "application/json",
            "idempotency-key": idempotency_key,
            "x-ghidha-signature": await detached_jws(self._signer, body),
        }
        try:
            response = await self._http.post("/v1/corpus/candidates", content=body, headers=headers)
        except httpx.HTTPError as exc:
            raise DeliveryError(f"{type(exc).__name__}", permanent=False) from exc
        if response.is_success or response.status_code == 409:  # 409: GHIDHA already has this candidate
            return
        # 401/403/404 are deployment mistakes someone will fix, so keep retrying; a bad body never heals.
        raise DeliveryError(f"HTTP {response.status_code}", permanent=response.status_code in (400, 413, 422))

    async def _auth(self) -> dict[str, Any]:
        return {"authorization": f"Bearer {await self._token()}"}
