"""The change desk: re-check watched pages, explain what changed, pass changes on.

A run is rows in the database, not a task in memory, so any replica can continue it after a restart.
"""

from __future__ import annotations

import asyncio
import logging
import re
from collections import Counter
from collections.abc import Awaitable, Callable
from urllib.parse import urlsplit

from ghidha_mcp import telemetry
from ghidha_mcp.adapters.azure_ai import BriefWriter
from ghidha_mcp.adapters.firecrawl import BACKGROUND_PATIENCE_S, patience
from ghidha_mcp.adapters.ghidha import GhidhaClient
from ghidha_mcp.allowlist import Allowlist, seed_sources
from ghidha_mcp.errors import CreditsExhausted, GhidhaError, InvalidInput, NotFound, WebUnavailable
from ghidha_mcp.models import (
    FreshnessResult,
    FreshnessStatus,
    Jurisdiction,
    PageChange,
    Principal,
    Source,
    Tier,
    WatchHandle,
    WatchStatus,
)
from ghidha_mcp.repository import MAX_ATTEMPTS, Repository, WatchItem, page_change
from ghidha_mcp.services.pages import PageService
from ghidha_mcp.text import fence, looks_truncated, make_diff

log = logging.getLogger(__name__)

MAX_PAGES_PER_KEY = 3
_HOME_PATHS = {"", "/", "/en", "/ar"}


class WatchService:
    def __init__(
        self,
        *,
        allowlist: Allowlist,
        pages: PageService,
        repo: Repository,
        writer: BriefWriter,
        ghidha: GhidhaClient | None,
        pages_per_jurisdiction: int,
    ) -> None:
        self._allowlist, self._pages, self._repo, self._writer = allowlist, pages, repo, writer
        self._ghidha, self._page_budget = ghidha, pages_per_jurisdiction
        self.wake = asyncio.Event()

    # --- which pages ---

    async def sources(self) -> list[Source]:
        """Corpus sources from GHIDHA (or the packaged copy) plus the watched paths of the allowlist."""
        corpus: list[Source] = []
        if self._ghidha:
            try:
                corpus = await self._ghidha.corpus_sources()
            except Exception as exc:  # any failure of the other project must not stop the watch
                log.warning("ghidha_sources_unavailable", extra={"error": type(exc).__name__})
        merged: dict[str, Source] = {}
        for s in (corpus or seed_sources()) + self._allowlist.watched():
            try:
                url = self._pages.target(self._allowlist.better(s.url)).url
            except GhidhaError:
                log.warning("source_not_on_allowlist", extra={"url": s.url})
                continue
            seen = merged.get(url)
            keys = sorted({*(seen.citation_keys if seen else []), *s.citation_keys})
            merged[url] = Source(url=url, jurisdiction=s.jurisdiction, citation_keys=keys)
        return list(merged.values())

    async def _watchable(self, jurisdictions: list[Jurisdiction]) -> list[Source]:
        wanted = set(jurisdictions) or set(Jurisdiction)
        chosen: list[Source] = []
        per: Counter[Jurisdiction] = Counter()
        for s in await self.sources():
            if s.jurisdiction not in wanted or self._pages.target(s.url).tier is not Tier.A:
                continue
            if urlsplit(s.url).path.rstrip("/") in _HOME_PATHS and not urlsplit(s.url).query:
                continue  # home pages change with every news item
            if s.url in self._allowlist.not_watched:
                continue
            if per[s.jurisdiction] < self._page_budget:
                per[s.jurisdiction] += 1
                chosen.append(s)
        return chosen

    # --- runs ---

    async def start(
        self, jurisdictions: list[Jurisdiction], who: Principal, *, auto_report: bool = False
    ) -> WatchHandle:
        sources = await self._watchable(jurisdictions)
        if not sources:
            raise InvalidInput(
                "No Tier A page is watched for this jurisdiction yet (GSO publishes standards "
                "without a public text). Try AE, SA, QA, KW, OM or BH."
            )
        handle = await self._repo.create_run(who, sources, auto_report=auto_report)
        await self._repo.audit(who, "start_watch", "ok", detail=f"{handle}: {len(sources)} pages")
        self.wake.set()
        return WatchHandle(
            handle=handle,
            pages=len(sources),
            status="running",
            next_step="Call get_watch_status with this handle in about 15 seconds.",
        )

    async def status(self, handle: str, who: Principal) -> WatchStatus:
        found = await self._repo.run(who.tenant_id, handle)
        if found is None:
            raise NotFound("No such watch run. Use the handle that start_watch returned.")
        created_at, rows = found
        done = [page_change(r) for r in rows if r["state"] == "done"]
        quiet = (FreshnessStatus.unchanged, FreshnessStatus.first_seen)
        return WatchStatus(
            handle=handle,
            status="done" if len(done) == len(rows) else "running",
            created_at=created_at,
            total=len(rows),
            finished=len(done),
            counts=dict(Counter(c.status.value for c in done)),
            changes=[_fenced(c) for c in done if c.status not in quiet],
        )

    # --- one page ---

    async def compare(self, source: Source, baseline_key: str | None, who: Principal) -> PageChange:
        page = await self._pages.fetch(source.url, who, fresh=True)
        new = page.snapshot
        change = PageChange(
            url=source.url,
            jurisdiction=source.jurisdiction,
            status=FreshnessStatus.unchanged,
            citation_keys=source.citation_keys,
            old_web_key=baseline_key,
            new_web_key=new.web_key,
        )
        if baseline_key is None:
            change.status = FreshnessStatus.first_seen
            change.detail = "First visit: this version is now the baseline."
            return change
        if baseline_key == new.web_key:
            return change
        old = await self._pages.stored(who, baseline_key)
        change.diff = await asyncio.to_thread(make_diff, old.text, page.text)
        if looks_truncated(old.text, page.text):
            change.status = FreshnessStatus.suspect
            change.detail = "Most of the text is gone. This looks like an outage or block page, so check it by hand."
            return change
        change.status = FreshnessStatus.changed
        change.brief = await self._writer.write(source, change.diff)
        return change

    async def freshness(self, citation_key: str, who: Principal) -> FreshnessResult:
        key = citation_key.strip()
        sources = await self.sources()
        # "X:section#2" is one part of a section; fall back to the whole section when the part is unknown.
        matching = (
            [s for s in sources if key in s.citation_keys]
            or [s for s in sources if key.split("#")[0] in {k.split("#")[0] for k in s.citation_keys}]
            or [s for s in sources if _loose(key) in {_loose(k) for k in s.citation_keys}]
        )
        if not matching:
            country = _loose(key)[0]
            near = sorted({k.split("#")[0] for s in sources for k in s.citation_keys if _loose(k)[0] == country})
            raise NotFound(
                f"No official page is recorded for '{citation_key[:80]}'. "
                + (f"Keys of {country}: {', '.join(near)}." if near else "Keys look like SA-PROFILE:import_clearance.")
            )
        # Pages with legal text first; home pages only when nothing better backs the key.
        matching.sort(key=lambda s: urlsplit(s.url).path.rstrip("/") in _HOME_PATHS)

        async def check(s: Source) -> PageChange:
            baseline = await self._repo.baseline(who.tenant_id, s.url)
            try:
                change = await self.compare(s, baseline, who)
            except (WebUnavailable, CreditsExhausted):
                raise
            except GhidhaError as exc:
                return _failed(s, baseline, str(exc))
            if change.status is FreshnessStatus.first_seen and change.new_web_key:
                await self._repo.set_first_baseline(who.tenant_id, s.url, change.new_web_key)
            return change

        pages = [_fenced(await check(s)) for s in matching[:MAX_PAGES_PER_KEY]]
        order = ("changed", "suspect", "failed", "first_seen", "unchanged")
        pages.sort(key=lambda p: order.index(p.status.value))
        return FreshnessResult(citation_key=citation_key, status=pages[0].status, pages=pages)


OnChange = Callable[[str, Principal], Awaitable[object]]


class WatchWorker:
    """Works through open pages. Runs inside every server process and in the daily job."""

    def __init__(self, watch: WatchService, repo: Repository, on_change: OnChange, *, concurrency: int) -> None:
        self._watch, self._repo, self._on_change, self._n = watch, repo, on_change, concurrency

    async def drain(self) -> int:
        """Process everything that is open now; returns the number of pages done."""

        async def lane() -> int:
            done = 0
            while item := await self._repo.claim_item():
                await self._process(item)
                done += 1
            return done

        async with asyncio.TaskGroup() as group:
            lanes = [group.create_task(lane()) for _ in range(self._n)]
        return sum(t.result() for t in lanes)

    async def run_forever(self, poll_s: float) -> None:
        while True:
            self._watch.wake.clear()
            try:
                await self.drain()
            except Exception:
                log.exception("watch_worker_error")
                await asyncio.sleep(5)
            try:
                async with asyncio.timeout(poll_s):
                    await self._watch.wake.wait()
            except TimeoutError:
                pass

    async def _process(self, item: WatchItem) -> None:
        patience.set(BACKGROUND_PATIENCE_S)
        try:
            if item.attempts > MAX_ATTEMPTS:
                change = _failed(item.source, item.baseline_key, "Gave up after three interrupted attempts.")
            else:
                change = await self._watch.compare(item.source, item.baseline_key, item.principal)
        except asyncio.CancelledError:
            await asyncio.shield(self._repo.release_item(item))  # let another replica continue at once
            raise
        except GhidhaError as exc:
            change = _failed(item.source, item.baseline_key, str(exc))
        except Exception:
            log.exception("watch_page_error", extra={"url": item.source.url})
            change = _failed(item.source, item.baseline_key, "Internal error; see the server log.")
        await self._repo.finish_item(item, change)
        telemetry.watch_pages_total.add(1, {"outcome": change.status.value})
        log.info("watch_page_done", extra={"url": item.source.url, "outcome": change.status.value})
        if item.auto_report and change.status is FreshnessStatus.changed and change.new_web_key:
            try:
                await self._on_change(change.new_web_key, item.principal)
            except Exception:
                log.exception("auto_report_failed", extra={"web_key": change.new_web_key})


def _loose(key: str) -> tuple[str, str]:
    """Country and section name only. Models shorten KW-PROFILE:legal_framework.operative_regulation#1 to
    KW:operative_regulation; the answer lists the full keys, so a reader sees what was checked."""
    m = re.match(r"\s*([A-Za-z]{2,3})(?:-PROFILE)?\s*[:-]\s*(.+)", key, re.IGNORECASE)
    if not m:
        return "", key
    name = m[2].split("#")[0].split(".")[-1].strip().lower().replace("_and_", "_")
    return m[1].upper(), name


def _failed(source: Source, baseline: str | None, why: str) -> PageChange:
    return PageChange(
        url=source.url,
        jurisdiction=source.jurisdiction,
        status=FreshnessStatus.failed,
        citation_keys=source.citation_keys,
        old_web_key=baseline,
        detail=why,
    )


def _fenced(change: PageChange) -> PageChange:
    if not change.diff:
        return change
    return change.model_copy(update={"diff": fence(change.diff, key=change.new_web_key or "", url=change.url)})
