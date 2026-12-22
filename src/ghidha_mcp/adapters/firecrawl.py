"""The only Firecrawl client. Two endpoints: /v2/search and /v2/scrape."""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from ghidha_mcp import telemetry
from ghidha_mcp.errors import PageUnusable, PromptInjection, WebUnavailable

log = logging.getLogger(__name__)

# How long the current task may wait for its turn. A person at a chat window waits a little; the background watch
# can wait out a rate limit. Set with `patience.set(...)`; child tasks inherit it.
patience: ContextVar[float] = ContextVar("patience", default=45.0)
BACKGROUND_PATIENCE_S = 150.0

KeyProvider = Callable[[], Awaitable[str | None]]


@dataclass(frozen=True, slots=True)
class RawPage:
    markdown: str
    title: str
    final_url: str | None
    status_code: int
    request_id: str
    credits: int


@dataclass(frozen=True, slots=True)
class RawHit:
    url: str
    title: str
    snippet: str


@dataclass(frozen=True, slots=True)
class RawSearch:
    hits: list[RawHit]
    credits: int


class WebReader(Protocol):
    async def scrape(self, url: str, *, max_age_s: int, render: bool = False) -> RawPage: ...
    async def search(self, query: str, hosts: list[str], limit: int) -> RawSearch: ...


# Firecrawl reports these with status 500, but its own service is fine: the regulator's site is not.
_SITE_FAULTS = {"SCRAPE_SITE_ERROR", "SCRAPE_DNS_RESOLUTION_ERROR", "SCRAPE_SSL_ERROR", "SCRAPE_ALL_ENGINES_FAILED"}


class RateLimited(WebUnavailable):
    """The plan's limit, not a fault: it never opens the breaker."""


class Throttle:
    """Keeps this process inside the Firecrawl plan: calls per minute for each endpoint, and calls at once.

    Calls beyond the plan's browsers would wait in Firecrawl's queue, where the wait counts against the page's
    timeout and a healthy site looks dead. So they wait here instead.
    """

    def __init__(self, per_minute: int, at_once: int) -> None:
        self._per_minute = per_minute
        self._slots = asyncio.Semaphore(at_once)
        self._calls: dict[str, deque[float]] = {}
        self._paused_until = 0.0

    def pause(self, seconds: float) -> None:
        """Firecrawl said 429: another program shares the key, or the plan is smaller than configured."""
        self._paused_until = max(self._paused_until, time.monotonic() + seconds)

    @asynccontextmanager
    async def turn(self, endpoint: str) -> AsyncIterator[None]:
        deadline = time.monotonic() + patience.get()
        calls = self._calls.setdefault(endpoint, deque())
        try:
            async with asyncio.timeout(max(deadline - time.monotonic(), 0.01)):
                await self._slots.acquire()
        except TimeoutError as exc:
            raise RateLimited(_BUSY) from exc
        try:
            while True:
                now = time.monotonic()
                while calls and now - calls[0] >= 60:
                    calls.popleft()
                wait = self._paused_until - now
                if len(calls) >= self._per_minute:
                    wait = max(wait, 60 - (now - calls[0]))
                if wait <= 0:
                    break
                if now + wait > deadline:
                    raise RateLimited(_BUSY)
                await asyncio.sleep(wait)
            calls.append(time.monotonic())
            yield
        finally:
            self._slots.release()


_BUSY = "The web reader's limit for this minute is reached. Try again in a minute."


class Breaker:
    """Open after `threshold` consecutive failures; after `cooldown_s`, let one probe through."""

    def __init__(self, threshold: int = 3, cooldown_s: float = 30.0) -> None:
        self._threshold, self._cooldown = threshold, cooldown_s
        self._failures = 0
        self._open_until = 0.0
        self._probing = False

    def before(self) -> None:
        if self._failures < self._threshold:
            return
        if time.monotonic() < self._open_until or self._probing:
            raise WebUnavailable("Live web access is paused after repeated failures. Try again in 30 seconds.")
        self._probing = True

    def record(self, ok: bool) -> None:
        self._probing = False
        self._failures = 0 if ok else self._failures + 1
        if self._failures >= self._threshold:
            telemetry.breaker_open_total.add(1)
            self._open_until = time.monotonic() + self._cooldown

    def release(self) -> None:
        """The call was cancelled: neither a success nor a failure."""
        self._probing = False


class FirecrawlClient:
    SCRAPE_TIMEOUT_S = 60.0  # government sites and long PDFs regularly need more than 20 s
    BACKGROUND_TIMEOUT_S = 120.0
    RENDER_WAIT_MS = 10_000
    SEARCH_TIMEOUT_S = 20.0
    MAX_AGE_CAP_S = 7 * 24 * 3600

    def __init__(
        self,
        http: httpx.AsyncClient,
        key: KeyProvider,
        *,
        enabled: bool = True,
        check_prompt_injection: bool = True,
        redact_pii: bool = True,
        breaker: Breaker | None = None,
        throttle: Throttle | None = None,
    ) -> None:
        self._http, self._key, self._enabled = http, key, enabled
        self._check_injection, self._redact_pii = check_prompt_injection, redact_pii
        self._breaker = breaker or Breaker()
        self._throttle = throttle or Throttle(per_minute=10, at_once=2)

    async def scrape(self, url: str, *, max_age_s: int, render: bool = False) -> RawPage:
        """`render` waits for scripts and keeps the whole page, for portals that build their text in the browser."""
        timeout_s = self.BACKGROUND_TIMEOUT_S if patience.get() >= BACKGROUND_PATIENCE_S else self.SCRAPE_TIMEOUT_S
        body: dict[str, Any] = {
            "url": url,
            "formats": ["markdown"],
            "onlyMainContent": not render,
            "maxAge": min(max_age_s, self.MAX_AGE_CAP_S) * 1000,
            "timeout": int(timeout_s * 1000),
            "blockAds": True,
            "checkPromptInjection": self._check_injection,
            "redactPII": self._redact_pii,
        }
        if render:
            body["waitFor"] = self.RENDER_WAIT_MS
        # The extra time lets Firecrawl report its own timeout instead of us hanging up first.
        payload, request_id = await self._post("/v2/scrape", body, timeout_s + 5)
        data = payload["data"]
        meta = data["metadata"]
        used = meta.get("creditsUsed")
        return RawPage(
            markdown=str(data.get("markdown") or ""),
            title=_first(meta.get("title")),
            final_url=meta.get("url") if isinstance(meta.get("url"), str) else None,
            status_code=int(meta.get("statusCode") or 0),
            request_id=str(meta.get("scrapeId") or request_id),
            credits=used if isinstance(used, int) else self.scrape_estimate(meta),
        )

    async def search(self, query: str, hosts: list[str], limit: int) -> RawSearch:
        body = {
            "query": query[:500],
            "limit": limit,
            "sources": [{"type": "web"}],
            "includeDomains": hosts,
            "timeout": int(self.SEARCH_TIMEOUT_S * 1000),
        }
        payload, _ = await self._post("/v2/search", body, self.SEARCH_TIMEOUT_S + 3)
        data = payload.get("data")
        web = data.get("web") if isinstance(data, dict) else None
        hits = [
            RawHit(str(h.get("url") or ""), _first(h.get("title")), str(h.get("description") or ""))
            for h in (web or [])
            if isinstance(h, dict)
        ]
        used = payload.get("creditsUsed")
        return RawSearch(hits, used if isinstance(used, int) else 2)

    def scrape_estimate(self, meta: dict[str, Any] | None = None) -> int:
        """Used when the response does not state its cost (docs.firecrawl.dev/billing, 2026-12-22): 1 for the scrape,
        1 per PDF page, 4 for the injection check, and 4 for PII redaction on every page, PDF pages included."""
        pages = (meta or {}).get("numPages")
        pdf = pages if isinstance(pages, int) and pages > 0 else 0
        return 1 + pdf + (4 if self._check_injection else 0) + (4 * max(pdf, 1) if self._redact_pii else 0)

    def refused_estimate(self) -> int:
        """A page that Firecrawl's injection check refused: the scrape and the check, nothing else (same page)."""
        return 5 if self._check_injection else 1

    async def _post(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[dict[str, Any], str]:
        if not self._enabled:
            raise WebUnavailable("Live web access is switched off (MCP_FIRECRAWL_ENABLED=false).")
        self._breaker.before()
        try:
            payload, request_id = await self._post_with_retry(path, body, timeout_s)
            data = payload.get("data")
            if path == "/v2/scrape" and not (isinstance(data, dict) and isinstance(data.get("metadata"), dict)):
                raise WebUnavailable("The web reader returned an unexpected answer.")
        except RateLimited:
            self._breaker.release()
            raise
        except WebUnavailable:
            self._breaker.record(ok=False)
            raise
        except (PageUnusable, PromptInjection):
            self._breaker.record(ok=True)  # the service works; this page does not
            raise
        except BaseException:
            self._breaker.release()
            raise
        self._breaker.record(ok=True)
        return payload, request_id

    async def _post_with_retry(self, path: str, body: dict[str, Any], timeout_s: float) -> tuple[dict[str, Any], str]:
        # New for every logical call, shared by its one retry. A per-URL id would make Firecrawl replay
        # the first answer for ever, and a changed page would never be seen.
        request_id = uuid.uuid4().hex
        headers = {"x-request-id": request_id}
        if key := await self._key():
            headers["authorization"] = f"Bearer {key}"
        for attempt in (0, 1):
            try:
                async with self._throttle.turn(path), asyncio.timeout(timeout_s):
                    response = await self._http.post(path, json=body, headers=headers)
            except (TimeoutError, httpx.TimeoutException) as exc:
                raise WebUnavailable("The official site did not answer in time.") from exc
            except httpx.HTTPError as exc:
                raise WebUnavailable("The web reader cannot be reached.") from exc
            if response.status_code == 503 and attempt == 0:
                await asyncio.sleep(0.5)
                continue
            if response.status_code == 429:
                self._throttle.pause(_retry_after(response))
                if attempt == 0:
                    continue  # waits for its turn again, or gives up if that is longer than the caller can wait
                raise RateLimited(_BUSY)
            return self._decode(response), request_id
        raise AssertionError("unreachable")

    @staticmethod
    def _decode(response: httpx.Response) -> dict[str, Any]:
        try:
            payload = response.json()
        except (json.JSONDecodeError, UnicodeDecodeError):
            payload = {}
        payload = payload if isinstance(payload, dict) else {}
        status = response.status_code
        if status == 200 and payload.get("success") is not False:
            return payload
        code = str(payload.get("code") or "")
        log.warning("firecrawl_error", extra={"status": status, "code": code})
        if status == 403 and "PROMPT_INJECTION" in f"{code} {payload.get('error') or ''}".upper().replace(
            "PROMPT INJECTION", "PROMPT_INJECTION"
        ):
            raise PromptInjection("This page contains text aimed at AI models, so it was refused.")
        if code in _SITE_FAULTS:
            raise PageUnusable("The official site itself failed to deliver the page.")
        if status == 408:
            raise PageUnusable("The official site did not deliver the page in time.")
        if status in (400, 404, 413, 422) or status == 200:
            raise PageUnusable(f"The page could not be read (reader status {status}).")
        reason = {
            401: "The Firecrawl key was rejected. Check MCP_FIRECRAWL_API_KEY or the Key Vault secret.",
            402: "The Firecrawl account has no credits left. Tell the operator; do not retry.",
            403: "The web reader refused this request.",
        }.get(status, "The web reader is temporarily unavailable.")
        raise WebUnavailable(reason)


def _retry_after(response: httpx.Response) -> float:
    try:
        return min(max(float(response.headers.get("retry-after", "")), 1.0), 120.0)
    except ValueError:
        return 60.0  # the limits are per minute


def _first(value: Any) -> str:
    """Pages with repeated meta tags come back as lists."""
    if isinstance(value, list):
        value = value[0] if value else ""
    return str(value or "")[:300]
