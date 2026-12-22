"""Wires settings to adapters. The only module that knows which backend is in use."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import httpx

from ghidha_mcp.adapters.azure_ai import (
    AzureOpenAIComparer,
    AzureOpenAIWriter,
    BriefWriter,
    Comparer,
    DiffOnlyWriter,
    NoShield,
    PromptShields,
    Shield,
    openai_client,
)
from ghidha_mcp.adapters.blobs import AzureBlobStore, BlobStore, LocalBlobStore
from ghidha_mcp.adapters.corpus import AzureCorpus, Corpus
from ghidha_mcp.adapters.credits import Counter, MemoryCounter, RedisCounter, WebCredits
from ghidha_mcp.adapters.db import Database, PostgresDatabase, SqliteDatabase
from ghidha_mcp.adapters.firecrawl import FirecrawlClient, Throttle, WebReader
from ghidha_mcp.adapters.ghidha import GhidhaClient
from ghidha_mcp.adapters.identity import azure_credential, token_provider
from ghidha_mcp.adapters.keys import LocalSigner, Signer, VaultSecrets, VaultSigner
from ghidha_mcp.allowlist import load_allowlist
from ghidha_mcp.guard import UrlGuard
from ghidha_mcp.repository import Repository
from ghidha_mcp.services.pages import PageService
from ghidha_mcp.services.reports import ReportService
from ghidha_mcp.services.verify import VerifyService
from ghidha_mcp.services.watch import WatchService, WatchWorker
from ghidha_mcp.settings import Settings

log = logging.getLogger(__name__)

REQUEST_STATE_SECRET = "mcp-request-state-keys"  # noqa: S105  the name of a Key Vault secret, not a secret
FIRECRAWL_SECRET = "firecrawl-api-key"  # noqa: S105


@dataclass(frozen=True, slots=True)
class Services:
    settings: Settings
    pages: PageService
    watch: WatchService
    reports: ReportService
    verify: VerifyService
    worker: WatchWorker
    repo: Repository
    signer: Signer
    request_state_keys: list[str] | None

    @contextlib.asynccontextmanager
    async def background(self) -> AsyncIterator[None]:
        """Watch pages and deliver candidates while the server runs; stop cleanly with it."""
        poll = 5.0 if self.settings.env == "azure" else 30.0
        tasks = [
            asyncio.create_task(self.worker.run_forever(poll), name="watch-worker"),
            asyncio.create_task(self.reports.run_forever(), name="candidate-outbox"),
        ]
        try:
            yield
        finally:
            for t in tasks:
                t.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


@contextlib.asynccontextmanager
async def open_services(
    settings: Settings,
    *,
    reader: WebReader | None = None,
    writer: BriefWriter | None = None,
    ghidha: GhidhaClient | None = None,
    corpus: Corpus | None = None,
    comparer: Comparer | None = None,
) -> AsyncIterator[Services]:
    """Open every backend, yield the services, close in reverse order. Keyword overrides are for tests."""
    async with contextlib.AsyncExitStack() as stack:
        credential: Any = None
        if (
            settings.env == "azure"
            or settings.azure_openai_endpoint
            or settings.content_safety_endpoint
            or settings.ghidha_api_url
            or settings.search_endpoint
        ):
            credential = azure_credential(settings)
            stack.push_async_callback(credential.close)

        def http(base_url: str, timeout: float = 20) -> httpx.AsyncClient:
            # No redirects: every host this service talks to directly is configured, not discovered.
            client = httpx.AsyncClient(base_url=base_url, timeout=timeout, follow_redirects=False)
            stack.push_async_callback(client.aclose)
            return client

        secrets: VaultSecrets | None = None
        signer: Signer
        state_keys: list[str] | None = None
        if settings.env == "azure":
            assert settings.key_vault_url
            secrets = VaultSecrets(settings.key_vault_url, credential)
            stack.push_async_callback(secrets.close)
            signer = VaultSigner(settings.key_vault_url, credential)
            ring = await secrets.get(REQUEST_STATE_SECRET)
            if not ring:
                raise RuntimeError(f"Key Vault secret '{REQUEST_STATE_SECRET}' is missing; run the postprovision step")
            state_keys = [k.strip() for k in ring.split(",") if k.strip()]
        else:
            signer = LocalSigner(settings.home / "webhook-signing.pem")
        stack.push_async_callback(signer.close)

        db = await _database(settings, credential)
        stack.push_async_callback(db.close)
        repo = Repository(db)
        await repo.migrate()

        blobs: BlobStore
        if settings.storage_account_url:
            blobs = AzureBlobStore(settings.storage_account_url, settings.storage_container, credential)
        else:
            blobs = LocalBlobStore(settings.home / "snapshots")
        stack.push_async_callback(blobs.close)

        counter: Counter
        if settings.redis_host and settings.redis_principal_id:
            counter = RedisCounter.for_azure(
                settings.redis_host, settings.redis_port, settings.redis_principal_id, credential
            )
        else:
            counter = MemoryCounter()
        credits = WebCredits(counter, daily=settings.web_credits_daily, monthly=settings.web_credits_monthly)
        stack.push_async_callback(credits.close)

        estimate = 5
        if reader is None:
            client = FirecrawlClient(
                http(settings.firecrawl_base_url, 130),
                _firecrawl_key(settings, secrets),
                enabled=settings.firecrawl_enabled,
                check_prompt_injection=settings.firecrawl_check_prompt_injection,
                redact_pii=settings.firecrawl_redact_pii,
                throttle=Throttle(settings.firecrawl_requests_per_minute, settings.firecrawl_at_once),
            )
            reader, estimate = client, client.refused_estimate()

        shield: Shield = NoShield()
        if settings.content_safety_endpoint:
            shield = PromptShields(
                http(settings.content_safety_endpoint, 10),
                token_provider(credential, "https://cognitiveservices.azure.com/.default"),
            )
        cognitive = "https://cognitiveservices.azure.com/.default"

        def openai(endpoint: str) -> Any:
            client = openai_client(endpoint, token_provider(credential, cognitive))
            stack.push_async_callback(client.close)
            return client

        chat = openai(settings.azure_openai_endpoint) if settings.azure_openai_endpoint else None
        if corpus is None and settings.search_endpoint and settings.embedding_endpoint:
            corpus = AzureCorpus(
                http(settings.search_endpoint, 20),
                token_provider(credential, "https://search.azure.com/.default"),
                openai(settings.embedding_endpoint),
                indexes=[i.strip() for i in settings.search_index.split(",") if i.strip()],
                deployment=settings.embedding_deployment,
                dimensions=settings.embedding_dimensions,
            )
        if comparer is None and chat and settings.azure_openai_deployment:
            comparer = AzureOpenAIComparer(chat, settings.azure_openai_deployment)
        if writer is None:
            if chat and settings.azure_openai_deployment:
                writer = AzureOpenAIWriter(chat, settings.azure_openai_deployment)
            else:
                writer = DiffOnlyWriter()
        if ghidha is None and settings.ghidha_api_url:
            audience = settings.ghidha_api_audience or settings.ghidha_api_url
            ghidha = GhidhaClient(
                http(settings.ghidha_api_url), token_provider(credential, f"{audience.rstrip('/')}/.default"), signer
            )

        allowlist = load_allowlist(settings.allowlist_path)
        resolve = settings.guard_resolve_dns
        pages = PageService(
            allowlist=allowlist,
            guard=UrlGuard(allowlist, resolve_dns=settings.self_hosted_firecrawl if resolve is None else resolve),
            reader=reader,
            shield=shield,
            repo=repo,
            blobs=blobs,
            credits=credits,
            cache_hours=settings.fetch_cache_hours,
            refused_estimate=estimate,
        )
        watch = WatchService(
            allowlist=allowlist,
            pages=pages,
            repo=repo,
            writer=writer,
            ghidha=ghidha,
            pages_per_jurisdiction=settings.watch_pages_per_jurisdiction,
        )
        reports = ReportService(repo, pages, watch, ghidha)
        worker = WatchWorker(watch, repo, reports.report, concurrency=settings.watch_concurrency)
        verify = VerifyService(corpus, comparer, pages)
        yield Services(settings, pages, watch, reports, verify, worker, repo, signer, state_keys)


async def _database(settings: Settings, credential: Any) -> Database:
    if not settings.postgres_host:
        return await SqliteDatabase.open(settings.home / "ghidha-mcp.db")
    assert settings.postgres_user
    password: str | Callable[[], Awaitable[str]]
    if settings.postgres_password:
        password = settings.postgres_password.get_secret_value()
    else:
        credential = credential or azure_credential(settings)
        password = token_provider(credential, "https://ossrdbms-aad.database.windows.net/.default")
    return await PostgresDatabase.open(
        host=settings.postgres_host,
        database=settings.postgres_database,
        user=settings.postgres_user,
        password=password,
        tls=settings.env == "azure",
    )


def _firecrawl_key(settings: Settings, secrets: VaultSecrets | None) -> Callable[[], Awaitable[str | None]]:
    async def get() -> str | None:
        if secrets is not None:
            key = await secrets.get(FIRECRAWL_SECRET)
            if key is None and not settings.self_hosted_firecrawl:
                log.error("firecrawl_key_missing", extra={"secret_name": FIRECRAWL_SECRET})
            return key
        # Without a key Firecrawl allows a small number of calls; fine for a first try on a laptop.
        return settings.firecrawl_api_key.get_secret_value() if settings.firecrawl_api_key else None

    return get
