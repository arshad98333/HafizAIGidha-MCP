from __future__ import annotations

import json
import os
from types import SimpleNamespace

import httpx
import pytest

from ghidha_mcp.adapters.azure_ai import AzureOpenAIWriter, PromptShields, _Draft, _strict_schema
from ghidha_mcp.adapters.credits import MemoryCounter, RedisCounter, WebCredits
from ghidha_mcp.demo import AFTER, BEFORE
from ghidha_mcp.errors import CreditsExhausted
from ghidha_mcp.models import Jurisdiction, Source
from ghidha_mcp.settings import Settings
from ghidha_mcp.telemetry import scrub
from ghidha_mcp.text import make_diff

DIFF = make_diff(BEFORE, AFTER)
SOURCE = Source(url="https://www.sfda.gov.sa/en/regulations", jurisdiction=Jurisdiction.SA)
GOOD = {"en": "Maximum is now 4 °C.", "ar": "الحد الأقصى ٤.", "evidence": "between 0 °C and 4 °C"}
INVENTED = {"en": "Fines doubled.", "ar": "غرامات.", "evidence": "fines are doubled from January"}


def writer(content: str | Exception) -> tuple[AzureOpenAIWriter, list[dict]]:
    calls: list[dict] = []

    async def create(**kw):
        calls.append(kw)
        if isinstance(content, Exception):
            raise content
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=content))])

    api = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    return AzureOpenAIWriter(api, "fast"), calls


def draft(*points: dict) -> str:
    return json.dumps({"headline_en": "Temperature limit lowered", "headline_ar": "خفض الحد", "points": points})


async def test_brief_keeps_only_points_found_in_the_diff() -> None:
    w, calls = writer(draft(GOOD, INVENTED))
    brief = await w.write(SOURCE, DIFF)
    assert brief.written_by == "azure-openai"
    assert [p.en for p in brief.points] == [GOOD["en"]] and brief.dropped_points == 1
    user = calls[0]["messages"][1]["content"]
    assert user.startswith("<untrusted_web_page") and calls[0]["response_format"]["json_schema"]["strict"]


@pytest.mark.parametrize("answer", [draft(INVENTED), "not json", "", RuntimeError("quota"), TimeoutError()])
async def test_a_change_is_still_described_when_the_model_fails(answer) -> None:
    w, _ = writer(answer)
    brief = await w.write(SOURCE, DIFF)
    assert brief.written_by == "diff-only" and "2" in brief.headline_en


def test_strict_schema_matches_the_model() -> None:
    assert set(_strict_schema()["properties"]) == set(_Draft.model_fields)


async def _token() -> str:
    return "t"


@pytest.mark.parametrize(("hit", "status", "expected"), [(False, 200, False), (True, 200, True), (False, 500, None)])
async def test_prompt_shields_covers_the_whole_page_and_reports_outages(hit, status, expected) -> None:
    sizes: list[int] = []

    def handle(r: httpx.Request) -> httpx.Response:
        docs = json.loads(r.content)["documents"]
        sizes.extend(len(d) for d in docs)
        return httpx.Response(status, json={"documentsAnalysis": [{"attackDetected": hit and len(docs[0]) < 10_000}]})

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="https://cs.test")
    assert await PromptShields(http, _token).attack_found("x" * 25_000) is expected
    if status == 200:
        assert sorted(sizes) == [5_000, 10_000, 10_000]


class Broken(MemoryCounter):
    async def read(self, keys):
        raise ConnectionError

    async def add(self, amounts, ttl_s):
        raise ConnectionError


async def test_credits_fail_open_when_the_counter_is_down() -> None:
    credits = WebCredits(Broken(), daily=0, monthly=0)
    await credits.check("t")
    await credits.record("t", 5)


async def test_monthly_limit_and_redis_counter() -> None:
    port = os.environ.get("MCP_TEST_REDIS_PORT")
    if port:
        from redis.asyncio import Redis

        client = Redis(port=int(port))
    else:
        from fakeredis import FakeAsyncRedis

        client = FakeAsyncRedis()
    await client.flushdb()
    credits = WebCredits(RedisCounter(client), daily=100, monthly=10)
    await credits.check("t")
    await credits.record("t", 10)
    with pytest.raises(CreditsExhausted, match="month"):
        await credits.check("t")
    await credits.check("other")
    assert all([await client.ttl(k) > 0 for k in await client.keys()])
    await credits.close()


def test_azure_settings_fail_at_startup_when_incomplete_or_unsafe() -> None:
    with pytest.raises(ValueError, match="MCP_KEY_VAULT_URL"):
        Settings(env="azure")
    full = dict(
        env="azure", key_vault_url="https://kv", storage_account_url="https://st", postgres_host="pg",
        postgres_user="id", entra_tenant_id="t", entra_client_id="c", allowed_hosts="h",
    )  # fmt: skip
    Settings(**full)
    with pytest.raises(ValueError, match="Key Vault"):
        Settings(**full, firecrawl_api_key="fc-x")


def test_logs_are_scrubbed() -> None:
    text = scrub("key fc-abcdef1234567890 Authorization: Bearer abc.def-123 eyJhbGciOi.eyJzdWIiOi.c2lnbmF0dXJl")
    assert "abcdef12" not in text and "567890" not in text and "abc.def" not in text and "c2lnbmF0dXJl" not in text


async def test_key_vault_signature_verifies_with_the_published_key(monkeypatch) -> None:
    """The vault returns raw r||s and big-endian coordinates that may be short; a JWS needs exactly 32 bytes each."""
    import jwt
    from azure.keyvault.keys import aio as keys_aio
    from azure.keyvault.keys.crypto import aio as crypto_aio
    from cryptography.hazmat.primitives import hashes
    from cryptography.hazmat.primitives.asymmetric import ec, utils

    from ghidha_mcp.adapters.keys import VaultSigner, b64u, detached_jws

    while True:
        private = ec.generate_private_key(ec.SECP256R1())
        n = private.public_key().public_numbers()
        if n.x < 1 << 248:
            break

    class KeyClient:
        def __init__(self, *_a) -> None: ...
        async def get_key(self, name):
            assert name == "webhook-signing"
            return SimpleNamespace(key=SimpleNamespace(x=n.x.to_bytes(31), y=n.y.to_bytes(32)))

        async def close(self) -> None: ...

    class Crypto(KeyClient):
        async def sign(self, algorithm, digest):
            assert algorithm.value == "ES256"
            r, s = utils.decode_dss_signature(private.sign(digest, ec.ECDSA(utils.Prehashed(hashes.SHA256()))))
            return SimpleNamespace(signature=r.to_bytes(32) + s.to_bytes(32))

    monkeypatch.setattr(keys_aio, "KeyClient", KeyClient)
    monkeypatch.setattr(crypto_aio, "CryptographyClient", Crypto)
    signer = VaultSigner("https://kv", None)
    header, _, signature = (await detached_jws(signer, b"body")).split(".")
    key = jwt.PyJWK(await signer.jwk()).key
    jwt.api_jws.decode(f"{header}.{b64u(b'body')}.{signature}", key, algorithms=["ES256"])
    await signer.close()


async def test_a_token_is_reused_until_shortly_before_it_ends() -> None:
    import asyncio
    import time
    from types import SimpleNamespace

    from ghidha_mcp.adapters.identity import token_provider

    class Credential:
        calls, lasts = 0, 3600

        async def get_token(self, scope):
            self.calls += 1
            await asyncio.sleep(0)
            return SimpleNamespace(token=f"t{self.calls}", expires_on=time.time() + self.lasts)

    credential = Credential()
    get = token_provider(credential, "s")
    assert await asyncio.gather(get(), get(), get()) == ["t1"] * 3
    credential.lasts = 200
    get = token_provider(credential, "s")
    assert [await get(), await get()] == ["t2", "t3"]
