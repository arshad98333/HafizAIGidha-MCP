"""Corpus candidates: build the versioned body, queue it, deliver it. GHIDHA decides what happens next."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta
from typing import Literal

from pydantic import BaseModel

from ghidha_mcp import telemetry
from ghidha_mcp.adapters.ghidha import DeliveryError, GhidhaClient
from ghidha_mcp.errors import GhidhaError, InvalidInput
from ghidha_mcp.models import Jurisdiction, Principal, ReportResult, Source, Tier, now
from ghidha_mcp.repository import RecordedChange, Repository
from ghidha_mcp.services.pages import Page, PageService
from ghidha_mcp.services.watch import WatchService
from ghidha_mcp.text import make_diff, sha256

log = logging.getLogger(__name__)


class Version(BaseModel):
    web_key: str
    content_hash: str
    fetched_at: datetime
    snapshot_uri: str


class Reporter(BaseModel):
    tenant_id: str
    user_id: str
    client_id: str


class CorpusCandidate(BaseModel):
    """Contract `corpus-candidate.v1` (contracts/corpus-candidate.v1.json). Changing it means a v2."""

    schema_version: Literal["corpus-candidate.v1"] = "corpus-candidate.v1"
    idempotency_key: str
    trust: Literal["UNVERIFIED_WEB"] = "UNVERIFIED_WEB"
    url: str
    final_url: str
    tier: Literal["A"] = "A"
    jurisdiction: Jurisdiction
    title: str
    citation_keys: list[str]
    previous: Version
    current: Version
    diff: str
    reported_by: Reporter
    reported_at: datetime


class ReportService:
    def __init__(self, repo: Repository, pages: PageService, watch: WatchService, ghidha: GhidhaClient | None) -> None:
        self._repo, self._pages, self._watch, self._ghidha = repo, pages, watch, ghidha

    async def preview(self, key: str, who: Principal) -> tuple[Page, RecordedChange]:
        """The change behind a WEB: key, or an error that says why it cannot be reported."""
        page = await self._pages.stored(who, key)
        s = page.snapshot
        if s.tier is not Tier.A:
            raise InvalidInput("Only Tier A official pages can become corpus candidates; this one is Tier B.")
        change = await self._repo.recorded_change(who.tenant_id, s.web_key)
        if change is None:
            baseline = await self._repo.baseline(who.tenant_id, s.url)
            if baseline is None or baseline == s.web_key:
                raise InvalidInput(
                    "No change is recorded for this snapshot. Run start_watch or check_source_freshness first "
                    "and report the new_web_key of a page whose status is 'changed'."
                )
            old = await self._pages.stored(who, baseline)
            source = next((x for x in await self._watch.sources() if x.url == s.url), None)
            change = RecordedChange(
                source=source or Source(url=s.url, jurisdiction=s.jurisdiction),
                old_key=baseline,
                diff=await asyncio.to_thread(make_diff, old.text, page.text),
            )
        return page, change

    async def report(self, key: str, who: Principal) -> ReportResult:
        page, change = await self.preview(key, who)
        old = await self._pages.stored(who, change.old_key)
        s = page.snapshot
        idempotency_key = sha256(f"{s.url}|{change.old_key}|{s.web_key}")
        body = CorpusCandidate(
            idempotency_key=idempotency_key,
            url=s.url,
            final_url=s.final_url,
            jurisdiction=change.source.jurisdiction,
            title=s.title,
            citation_keys=change.source.citation_keys,
            previous=_version(old),
            current=_version(page),
            diff=change.diff,
            reported_by=Reporter(tenant_id=who.tenant_id, user_id=who.user_id, client_id=who.client_id),
            reported_at=now(),
        ).model_dump_json()
        await self._repo.queue_candidate(who.tenant_id, idempotency_key, s.web_key, body)
        await self._repo.audit(
            who, "report_change", "queued", url=s.url, final_url=s.final_url, content_hash=s.content_hash,
            request_id=s.request_id, detail=idempotency_key,
        )  # fmt: skip
        telemetry.candidates_sent_total.add(1, {"result": "queued"})
        await self.deliver()
        state = await self._repo.candidate_state(who.tenant_id, idempotency_key)
        if state == "sent":
            detail = "GHIDHA has the change. A Corpus.Admin must approve it before it becomes citable law."
        elif self._ghidha is None:
            detail = "Saved. No GHIDHA address is configured (MCP_GHIDHA_API_URL), so it waits in the local queue."
        elif state == "failed":
            detail = "GHIDHA rejected the format of this report. It is kept for the operator to inspect."
        else:
            detail = "Saved. GHIDHA did not accept it yet; delivery is retried automatically."
        return ReportResult(
            status="sent" if state == "sent" else "queued",
            idempotency_key=idempotency_key,
            web_key=s.web_key,
            citation_keys=change.source.citation_keys,
            detail=detail,
        )

    async def report_missed(self, who: Principal, days: int = 30) -> int:
        """Changes found by a person's run move the baseline, so the daily job would not see them again.
        This sends the ones nobody reported, and those lost when a worker stopped between finding and reporting."""
        reported = 0
        for key in await self._repo.unreported_changes(who.tenant_id, now() - timedelta(days=days)):
            try:
                await self.report(key, who)
                reported += 1
            except GhidhaError as exc:  # e.g. the page redirected to a Tier B host
                log.warning("change_not_reportable", extra={"web_key": key, "reason": str(exc)})
        return reported

    async def deliver(self) -> int:
        """Send what is due. Failures stay queued with a growing delay."""
        if self._ghidha is None:
            return 0
        sent = 0
        for row in await self._repo.due_candidates():
            try:
                await self._ghidha.send_candidate(row["idempotency_key"], row["body"].encode())
            except DeliveryError as exc:
                await self._repo.candidate_result(row, error=str(exc), permanent=exc.permanent)
                result = "rejected" if exc.permanent else "retry"
            except Exception as exc:  # token or signing failure
                log.warning("candidate_delivery_error", exc_info=True)
                await self._repo.candidate_result(row, error=type(exc).__name__)
                result = "retry"
            else:
                await self._repo.candidate_result(row)
                result = "sent"
                sent += 1
            telemetry.candidates_sent_total.add(1, {"result": result})
        return sent

    async def run_forever(self, poll_s: float = 60) -> None:
        while True:
            try:
                await self.deliver()
                telemetry.candidates_waiting.set(await self._repo.candidates_waiting())
            except Exception:
                log.exception("candidate_outbox_error")
            await asyncio.sleep(poll_s)


def _version(page: Page) -> Version:
    s = page.snapshot
    return Version(
        web_key=s.web_key,
        content_hash=s.content_hash,
        fetched_at=s.fetched_at,
        snapshot_uri=f"ghidha-mcp://snapshot/{s.content_hash}",
    )
