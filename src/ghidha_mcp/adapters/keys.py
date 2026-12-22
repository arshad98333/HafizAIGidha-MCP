"""Secrets and the webhook signing key.

GHIDHA and this service share no secret, so webhook bodies are signed with a private key that never
leaves Key Vault (ES256). GHIDHA verifies them with the public key at /.well-known/jwks.json.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Protocol

log = logging.getLogger(__name__)


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode().rstrip("=")


class VaultSecrets:
    """Reads a secret once and keeps it for `ttl_s`, so a rotated key is picked up without a restart."""

    def __init__(self, vault_url: str, credential: Any, ttl_s: float = 900) -> None:
        from azure.keyvault.secrets.aio import SecretClient

        self._client = SecretClient(vault_url, credential)
        self._ttl = ttl_s
        self._cache: dict[str, tuple[float, str]] = {}
        self._lock = asyncio.Lock()

    async def get(self, name: str) -> str | None:
        from azure.core.exceptions import ResourceNotFoundError

        async with self._lock:
            hit = self._cache.get(name)
            if hit and time.monotonic() - hit[0] < self._ttl:
                return hit[1]
            try:
                value = (await self._client.get_secret(name)).value
            except ResourceNotFoundError:
                return None
            except Exception:
                if hit:
                    log.warning("key_vault_unavailable_using_cached_secret", extra={"secret_name": name})
                    return hit[1]
                raise
            if value:
                self._cache[name] = (time.monotonic(), value)
            return value

    async def close(self) -> None:
        await self._client.close()


class Signer(Protocol):
    async def jwk(self) -> dict[str, str]: ...
    async def sign_digest(self, digest: bytes) -> bytes: ...
    async def close(self) -> None: ...


async def detached_jws(signer: Signer, body: bytes) -> str:
    """Compact JWS with the payload left out (RFC 7515 appendix F): the HTTP body is the payload."""
    header = {"alg": "ES256", "kid": (await signer.jwk())["kid"], "iat": int(time.time())}
    protected = b64u(json.dumps(header, separators=(",", ":")).encode())
    digest = hashlib.sha256(f"{protected}.{b64u(body)}".encode()).digest()
    return f"{protected}..{b64u(await signer.sign_digest(digest))}"


def _jwk(x: bytes, y: bytes) -> dict[str, str]:
    core = {"crv": "P-256", "kty": "EC", "x": b64u(x), "y": b64u(y)}
    thumbprint = hashlib.sha256(json.dumps(core, separators=(",", ":"), sort_keys=True).encode()).digest()
    return core | {"kid": b64u(thumbprint), "alg": "ES256", "use": "sig"}


class VaultSigner:
    def __init__(self, vault_url: str, credential: Any, key_name: str = "webhook-signing") -> None:
        from azure.keyvault.keys.aio import KeyClient

        self._keys = KeyClient(vault_url, credential)
        self._name, self._credential = key_name, credential
        self._crypto: Any = None
        self._public: dict[str, str] | None = None
        self._lock = asyncio.Lock()

    async def _load(self) -> None:
        async with self._lock:
            if self._crypto is None:
                from azure.keyvault.keys.crypto.aio import CryptographyClient

                key = await self._keys.get_key(self._name)
                self._public = _jwk(*(getattr(key.key, axis).rjust(32, b"\0") for axis in ("x", "y")))
                self._crypto = CryptographyClient(key, self._credential)

    async def jwk(self) -> dict[str, str]:
        await self._load()
        assert self._public is not None
        return self._public

    async def sign_digest(self, digest: bytes) -> bytes:
        from azure.keyvault.keys.crypto import SignatureAlgorithm

        await self._load()
        return bytes((await self._crypto.sign(SignatureAlgorithm.es256, digest)).signature)

    async def close(self) -> None:
        if self._crypto is not None:
            await self._crypto.close()
        await self._keys.close()


class LocalSigner:
    """A key file for one laptop, created on first use."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._key: Any = None

    def _load(self) -> Any:
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric import ec

        if self._key is None:
            if self._path.exists():
                self._key = serialization.load_pem_private_key(self._path.read_bytes(), None)
            else:
                self._key = ec.generate_private_key(ec.SECP256R1())
                self._path.parent.mkdir(parents=True, exist_ok=True)
                pem = self._key.private_bytes(
                    serialization.Encoding.PEM,
                    serialization.PrivateFormat.PKCS8,
                    serialization.NoEncryption(),
                )
                self._path.touch(mode=0o600)
                self._path.write_bytes(pem)
        return self._key

    async def jwk(self) -> dict[str, str]:
        numbers = self._load().public_key().public_numbers()
        return _jwk(numbers.x.to_bytes(32), numbers.y.to_bytes(32))

    async def sign_digest(self, digest: bytes) -> bytes:
        from cryptography.hazmat.primitives import hashes
        from cryptography.hazmat.primitives.asymmetric import ec, utils

        der = self._load().sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256())))
        r, s = utils.decode_dss_signature(der)
        return r.to_bytes(32) + s.to_bytes(32)

    async def close(self) -> None:
        return None
