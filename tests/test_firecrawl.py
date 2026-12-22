from __future__ import annotations

import json

import httpx
import pytest

from ghidha_mcp.adapters import firecrawl
from ghidha_mcp.adapters.firecrawl import Breaker, FirecrawlClient
from ghidha_mcp.errors import PageUnusable, PromptInjection, WebUnavailable
from ghidha_mcp.settings import Settings

OK = {
    "success": True,
    "data": {"markdown": "text", "metadata": {"title": ["T"], "url": "https://x/", "statusCode": 200}},
}


def client(answers: list, *, key: str | None = "fc-secret", **kw) -> tuple[FirecrawlClient, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        a = answers.pop(0) if len(answers) > 1 else answers[0]
        if isinstance(a, Exception):
            raise a
        return httpx.Response(a[0], json=a[1])

    async def get_key() -> str | None:
        return key

    http = httpx.AsyncClient(transport=httpx.MockTransport(handle), base_url="https://fc.test")
    return FirecrawlClient(http, get_key, **kw), seen


@pytest.fixture(autouse=True)
def _no_sleep(monkeypatch) -> None:
    async def instant(_: float) -> None: ...

    monkeypatch.setattr(firecrawl.asyncio, "sleep", instant)


async def test_scrape_sends_the_safe_options() -> None:
    c, seen = client([(200, OK)])
    page = await c.scrape("https://x/", max_age_s=30 * 24 * 3600)
    body = json.loads(seen[0].content)
    assert seen[0].url.path == "/v2/scrape"
    assert body["checkPromptInjection"] is True and body["redactPII"] is True and body["onlyMainContent"] is True
    assert body["maxAge"] == 7 * 24 * 3600 * 1000
    assert not {"actions", "headers", "proxy"} & set(body)
    assert (page.title, page.final_url, page.credits) == ("T", "https://x/", 9)


async def test_a_change_check_asks_for_an_uncached_page() -> None:
    c, seen = client([(200, OK)])
    await c.scrape("https://x/", max_age_s=0)
    assert json.loads(seen[0].content)["maxAge"] == 0


async def test_request_id_is_new_for_each_call_and_shared_by_its_retry() -> None:
    c, seen = client([(503, {"error": "request_unresolved"}), (200, OK)])
    await c.scrape("https://x/", max_age_s=0)
    await c.scrape("https://x/", max_age_s=0)
    ids = [r.headers["x-request-id"] for r in seen]
    assert len(ids) == 3 and ids[0] == ids[1] != ids[2]


async def test_no_key_means_no_authorization_header() -> None:
    c, seen = client([(200, OK)], key=None)
    await c.scrape("https://x/", max_age_s=0)
    assert "authorization" not in seen[0].headers


@pytest.mark.parametrize(
    ("status", "body", "error", "calls"),
    [
        (402, {}, WebUnavailable, 1),
        (429, {}, WebUnavailable, 1),
        (401, {}, WebUnavailable, 1),
        (500, {}, WebUnavailable, 1),
        (503, {}, WebUnavailable, 2),
        (408, {}, PageUnusable, 1),
        (403, {"code": "SCRAPE_PROMPT_INJECTION_DETECTED"}, PromptInjection, 1),
        (200, {"success": False}, PageUnusable, 1),
        (200, {"success": True, "data": None}, WebUnavailable, 1),
    ],
)
async def test_errors_are_mapped_and_rarely_retried(status, body, error, calls) -> None:
    c, seen = client([(status, body)])
    with pytest.raises(error):
        await c.scrape("https://x/", max_age_s=0)
    assert len(seen) == calls


async def test_breaker_opens_after_three_failures_then_probes(monkeypatch) -> None:
    clock = [100.0]
    monkeypatch.setattr(firecrawl.time, "monotonic", lambda: clock[0])
    c, seen = client([(500, {})] * 3 + [(200, OK)], breaker=Breaker())
    for _ in range(3):
        with pytest.raises(WebUnavailable):
            await c.scrape("https://x/", max_age_s=0)
    with pytest.raises(WebUnavailable, match="paused"):
        await c.scrape("https://x/", max_age_s=0)
    assert len(seen) == 3
    clock[0] += 31
    await c.scrape("https://x/", max_age_s=0)
    await c.scrape("https://x/", max_age_s=0)


async def test_bad_pages_do_not_open_the_breaker() -> None:
    c, seen = client([(403, {"code": "SCRAPE_PROMPT_INJECTION_DETECTED"})])
    for _ in range(5):
        with pytest.raises(PromptInjection):
            await c.scrape("https://x/", max_age_s=0)
    assert len(seen) == 5


async def test_timeout_and_connection_errors() -> None:
    for exc in (httpx.ReadTimeout("t"), httpx.ConnectError("c")):
        c, _ = client([exc])
        with pytest.raises(WebUnavailable):
            await c.scrape("https://x/", max_age_s=0)


async def test_switched_off_makes_no_call() -> None:
    c, seen = client([(200, OK)], enabled=False)
    with pytest.raises(WebUnavailable):
        await c.search("a", [], 5)
    assert not seen


async def test_search_is_limited_to_the_given_hosts() -> None:
    c, seen = client(
        [(200, {"success": True, "creditsUsed": 3, "data": {"web": [{"url": "u", "title": "t", "description": "d"}]}})]
    )
    found = await c.search("dairy", ["sfda.gov.sa"], 5)
    body = json.loads(seen[0].content)
    assert body["includeDomains"] == ["sfda.gov.sa"] and body["limit"] == 5 and "scrapeOptions" not in body
    assert found.credits == 3 and found.hits[0].url == "u"


def test_public_law_pages_are_read_without_the_redaction_charge() -> None:
    client = FirecrawlClient(None, None, redact_pii=Settings().firecrawl_redact_pii)  # type: ignore[arg-type]
    assert client.scrape_estimate() == 5 and client.scrape_estimate({"numPages": 30}) == 35
