"""OAuth 2.1 resource server for Microsoft Entra ID.

What a caller may do:
- a service (app-only token): its app roles;
- a person (delegated token): the scopes the client asked for AND the roles their Entra group holds.
"""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

import httpx
import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken

from ghidha_mcp.errors import Forbidden
from ghidha_mcp.models import Principal

log = logging.getLogger(__name__)

SCOPES = ("web.read", "web.watch", "web.report")
# Entra does not let an app role and a delegated scope of one API share a name, so roles have their own.
ROLES = {"McpWeb.Read": "web.read", "McpWeb.Watch": "web.watch", "McpWeb.Report": "web.report"}
LOCAL = Principal(tenant_id="local", user_id="local", client_id="local", scopes=frozenset(SCOPES))


class EntraTokenVerifier:
    KEY_TTL_S = 24 * 3600
    MIN_REFRESH_S = 60  # an attacker sending random key ids must not make us hammer Entra

    def __init__(self, tenant_id: str, client_id: str, http: httpx.AsyncClient, *, audiences: list[str]) -> None:
        self._tenant, self._http = tenant_id, http
        self._audiences = list(dict.fromkeys([client_id, f"api://{client_id}", *audiences]))
        self._issuer = f"https://login.microsoftonline.com/{tenant_id}/v2.0"
        self._keys: dict[str, jwt.PyJWK] = {}
        self._loaded_at = float("-inf")
        self._lock = asyncio.Lock()

    async def verify_token(self, token: str) -> AccessToken | None:
        """None means 401. The reason goes to the log, never to the caller."""
        try:
            kid = jwt.get_unverified_header(token).get("kid")
            key = await self._key(str(kid))
            if key is None:
                raise jwt.InvalidKeyError("unknown signing key")
            claims: dict[str, Any] = jwt.decode(
                token,
                key.key,
                algorithms=["RS256"],
                audience=self._audiences,
                issuer=self._issuer,
                leeway=60,
                options={"require": ["exp", "iat", "aud", "iss", "tid", "oid"]},
            )
            if claims["tid"] != self._tenant:
                raise jwt.InvalidIssuerError("wrong tenant")
        except jwt.PyJWTError as exc:
            log.info("token_rejected", extra={"reason": type(exc).__name__})
            return None
        except httpx.HTTPError as exc:
            log.error("entra_keys_unavailable", extra={"error": type(exc).__name__})
            return None
        delegated = "scp" in claims
        roles = {ROLES[r] for r in claims.get("roles") or [] if r in ROLES}
        granted = roles & set(str(claims["scp"]).split()) if delegated else roles
        return AccessToken(
            token=token,
            client_id=str(claims.get("azp") or claims["oid"]),
            scopes=[s for s in SCOPES if s in granted],
            expires_at=int(claims["exp"]),
            subject=str(claims["oid"]),
            claims={"iss": claims["iss"], "tid": claims["tid"], "service": not delegated},
        )

    async def _key(self, kid: str) -> jwt.PyJWK | None:
        age = time.monotonic() - self._loaded_at
        if age > self.KEY_TTL_S or (kid not in self._keys and age > self.MIN_REFRESH_S):
            async with self._lock:
                if time.monotonic() - self._loaded_at >= min(age, self.MIN_REFRESH_S):
                    try:
                        await self._load()
                    except httpx.HTTPError:
                        if kid not in self._keys:
                            raise
        return self._keys.get(kid)

    async def _load(self) -> None:
        r = await self._http.get(f"https://login.microsoftonline.com/{self._tenant}/discovery/v2.0/keys")
        r.raise_for_status()
        self._keys = {k["kid"]: jwt.PyJWK(k, algorithm="RS256") for k in r.json()["keys"] if k.get("kty") == "RSA"}
        self._loaded_at = time.monotonic()


def current_principal(*, auth_enabled: bool) -> Principal:
    if not auth_enabled:
        return LOCAL
    token = get_access_token()
    if token is None or not token.claims or not token.subject:
        raise Forbidden("Sign in first.")
    return Principal(
        tenant_id=token.claims["tid"],
        user_id=token.subject,
        client_id=token.client_id,
        scopes=frozenset(token.scopes),
        is_service=bool(token.claims["service"]),
    )


def require_scope(who: Principal, scope: str) -> None:
    if scope not in who.scopes:
        raise Forbidden(f"This needs the {scope} permission. Ask your administrator for the matching role.")
