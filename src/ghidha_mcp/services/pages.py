"""Reading official pages: guard, budget, fetch, screen, store, audit."""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass
from datetime import timedelta

from ghidha_mcp import telemetry
from ghidha_mcp.adapters.azure_ai import Shield
from ghidha_mcp.adapters.blobs import BlobStore
from ghidha_mcp.adapters.credits import WebCredits
from ghidha_mcp.adapters.firecrawl import WebReader
from ghidha_mcp.allowlist import Allowlist
from ghidha_mcp.errors import GhidhaError, InvalidInput, NotFound, PageUnusable, PromptInjection
from ghidha_mcp.guard import Target, UrlGuard
from ghidha_mcp.models import (
    Jurisdiction,
    PageResult,
    Principal,
    SearchHit,
    SearchResult,
    Snapshot,
    Tier,
    WatchedSource,
    WatchedSources,
    now,
)
from ghidha_mcp.repository import Repository
from ghidha_mcp.text import PAGE_CHARS, check_keywords, comparable, fence, find_injection, sha256, web_key

log = logging.getLogger(__name__)

SEARCH_LIMIT = 5
MIN_PAGE_CHARS = 80


@dataclass(frozen=True, slots=True)
class Page:
    snapshot: Snapshot
    text: str
    from_cache: bool


class PageService:
    def __init__(
        self,
        *,
        allowlist: Allowlist,
        guard: UrlGuard,
        reader: WebReader,
        shield: Shield,
        repo: Repository,
        blobs: BlobStore,
        credits: WebCredits,
        cache_hours: int,
        refused_estimate: int = 5,
    ) -> None:
        self._allowlist, self._guard, self._reader, self._shield = allowlist, guard, reader, shield
        self._repo, self._blobs, self._credits = repo, blobs, credits
        self._cache = timedelta(hours=cache_hours)
        self._refused = refused_estimate

    def better_source(self, url: str) -> str:
        return self._allowlist.better(url)

    def target(self, url: str) -> Target:
        return self._guard.check(url)

    async def fetch(self, url: str, who: Principal, *, fresh: bool = False) -> Page:
        """`fresh` skips both caches: a change check against a cached page would always say "unchanged"."""
        try:
            target = self._guard.check(url)
        except GhidhaError as exc:
            telemetry.web_fetch_total.add(1, {"tier": "none", "outcome": exc.code})
            await self._repo.audit(who, "fetch", exc.code, url=url[:500])
            raise
        if not fresh:
            stored = await self._repo.latest_snapshot(who.tenant_id, target.url)
            hit = stored is not None and now() - stored.last_seen_at < self._cache
            telemetry.web_cache_total.add(1, {"hit": hit})
            if stored and hit:
                return Page(stored, await self._blobs.get(stored.content_hash), from_cache=True)
        outcome, page = "error", None
        try:
            page = await self._fetch_live(target, who, fresh)
            outcome = "ok"
            return page
        except GhidhaError as exc:
            outcome = exc.code
            if isinstance(exc, PromptInjection):
                telemetry.web_injection_blocked_total.add(1)
            raise
        finally:
            telemetry.web_fetch_total.add(1, {"tier": target.tier.value, "outcome": outcome})
            s = page.snapshot if page else None
            await self._repo.audit(
                who,
                "fetch",
                outcome,
                url=target.url,
                final_url=s.final_url if s else None,
                content_hash=s.content_hash if s else None,
                request_id=s.request_id if s else None,
            )

    async def _fetch_live(self, target: Target, who: Principal, fresh: bool) -> Page:
        await self._credits.check(who.tenant_id)
        await self._guard.check_dns(target)
        max_age_s = 0 if fresh else int(self._cache.total_seconds())
        try:
            render = target.url in self._allowlist.render
            raw = await self._reader.scrape(target.url, max_age_s=max_age_s, render=render)
            if not render and raw.status_code < 400 and self._is_shell(target, comparable(raw.markdown)):
                # Perhaps the page builds its text with scripts: look once more, slower.
                await self._credits.record(who.tenant_id, raw.credits)
                self._guard.check_final(target, raw.final_url)  # do not pay twice for a page that must be refused
                raw = await self._reader.scrape(target.url, max_age_s=max_age_s, render=True)
        except PromptInjection:
            await self._credits.record(who.tenant_id, self._refused)  # a refused page is billed too
            raise
        await self._credits.record(who.tenant_id, raw.credits)

        final = self._guard.check_final(target, raw.final_url)
        if raw.status_code >= 400:
            raise PageUnusable(f"The official site answered with HTTP {raw.status_code}. The page may have moved.")
        normal = comparable(raw.markdown)
        if self._is_shell(target, normal):
            log.warning("page_without_text", extra={"url": target.url, "chars": len(normal), "start": normal[:200]})
            if len(normal) < MIN_PAGE_CHARS:
                raise PageUnusable("The page came back almost empty; the site may be blocking automated readers.")
            raise PageUnusable("The site sent a page without the legal text (an empty shell or a block page).")
        screened_by = await self._screen(f"{raw.title}\n{raw.markdown}")

        at = now()
        snapshot = Snapshot(
            tenant_id=who.tenant_id,
            web_key=web_key(target.url, sha256(normal)),
            content_hash=await self._blobs.put(raw.markdown),
            compare_hash=sha256(normal),
            url=target.url,
            final_url=final.url,
            tier=final.tier,
            jurisdiction=target.jurisdiction,
            title=raw.title,
            http_status=raw.status_code,
            fetched_at=at,
            last_seen_at=at,
            user_id=who.user_id,
            client_id=who.client_id,
            request_id=raw.request_id,
            chars=len(raw.markdown),
            screened_by=screened_by,
        )
        await self._repo.save_snapshot(snapshot)
        # The same comparable text may already be stored under an earlier content hash; keep that row's data.
        stored = await self._repo.snapshot(who.tenant_id, snapshot.web_key)
        return Page(stored or snapshot, raw.markdown, from_cache=False)

    def _is_shell(self, target: Target, normal: str) -> bool:
        return len(normal) < MIN_PAGE_CHARS or self._allowlist.lacks_expected(target.url, normal)

    async def _screen(self, text: str) -> str:
        if await asyncio.to_thread(find_injection, text):
            raise PromptInjection("This page contains text aimed at AI models, so it was refused. Tell the operator.")
        verdict = await self._shield.attack_found(text)
        if verdict:
            raise PromptInjection("Azure Prompt Shields flagged this page, so it was refused. Tell the operator.")
        return "patterns" if verdict is None else "patterns,prompt-shields"

    async def stored(self, who: Principal, key: str) -> Page:
        by_hash = len(key) == 64
        snapshot = await (
            self._repo.snapshot_by_hash(who.tenant_id, key) if by_hash else self._repo.snapshot(who.tenant_id, key)
        )
        if snapshot is None:
            raise NotFound(f"No stored snapshot {key[:80]}. Use a WEB: key returned by another tool.")
        return Page(snapshot, await self._blobs.get(snapshot.content_hash), from_cache=True)

    async def search(self, keywords: list[str], jurisdictions: list[Jurisdiction], who: Principal) -> SearchResult:
        query = check_keywords(keywords)
        if not jurisdictions:
            raise InvalidInput(f"Give at least one jurisdiction: {', '.join(Jurisdiction)}.")
        await self._credits.check(who.tenant_id)
        outcome = "error"
        try:
            found = await self._reader.search(query, self._allowlist.tier_a_hosts(jurisdictions), SEARCH_LIMIT)
            outcome = "ok"
        except GhidhaError as exc:
            outcome = exc.code
            raise
        finally:
            await self._repo.audit(who, "search", outcome, detail=f"{query} [{','.join(jurisdictions)}]")
        await self._credits.record(who.tenant_id, found.credits)
        hits: list[SearchHit] = []
        for h in found.hits:
            try:
                t = self._guard.check(h.url)
            except GhidhaError:
                continue
            if t.tier is not Tier.A or find_injection(f"{h.title}\n{h.snippet}"):
                continue
            hits.append(
                SearchHit(
                    url=t.url, title=h.title[:200], snippet=h.snippet[:300], tier=t.tier, jurisdiction=t.jurisdiction
                )
            )
        return SearchResult(query=query, hits=hits[:SEARCH_LIMIT], withheld=len(found.hits) - len(hits))

    def watched_sources(self, jurisdiction: Jurisdiction | None) -> WatchedSources:
        wanted = {jurisdiction, Jurisdiction.GSO} if jurisdiction else set(Jurisdiction)
        uses = {Tier.A: "search, fetch, watch, report", Tier.B: "fetch only; never a corpus candidate"}
        return WatchedSources(
            allowlist_version=self._allowlist.version,
            sources=[
                WatchedSource(
                    host=e.host,
                    tier=e.tier,
                    jurisdiction=e.jurisdiction,
                    allowed_use=uses[e.tier],
                    watched_urls=e.watch,
                )
                for e in self._allowlist.entries
                if e.jurisdiction in wanted
            ],
        )


def page_result(page: Page, offset: int = 0) -> PageResult:
    if offset < 0 or (offset and offset >= len(page.text)):
        raise InvalidInput(f"offset must be between 0 and {max(len(page.text) - 1, 0)}.")
    s, end = page.snapshot, offset + PAGE_CHARS
    return PageResult(
        **s.model_dump(include=set(PageResult.model_fields) & set(Snapshot.model_fields)),
        from_cache=page.from_cache,
        offset=offset,
        total_chars=len(page.text),
        next_offset=end if end < len(page.text) else None,
        content=fence(page.text[offset:end], key=s.web_key, url=s.url),
    )
