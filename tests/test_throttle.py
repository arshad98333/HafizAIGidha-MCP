"""Staying inside the Firecrawl plan."""

from __future__ import annotations

import asyncio
import json

import pytest

from ghidha_mcp.adapters import firecrawl
from ghidha_mcp.adapters.firecrawl import BACKGROUND_PATIENCE_S, Breaker, RateLimited, Throttle, patience
from tests.test_firecrawl import OK, client


@pytest.fixture
def clock(monkeypatch):
    """Time that moves only when someone sleeps."""
    state = {"now": 1000.0, "slept": []}

    async def sleep(seconds: float) -> None:
        state["now"] += seconds
        state["slept"].append(seconds)

    monkeypatch.setattr(firecrawl.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(firecrawl.asyncio, "sleep", sleep)
    return state


@pytest.fixture
def patient():
    token = patience.set(BACKGROUND_PATIENCE_S)
    yield
    patience.reset(token)


async def test_the_eleventh_call_waits_for_the_next_minute(clock, patient) -> None:
    c, seen = client([(200, OK)], throttle=Throttle(10, 2))
    for _ in range(11):
        await c.scrape("https://x/", max_age_s=0)
    assert len(seen) == 11 and clock["slept"] == [60]


async def test_a_person_is_told_instead_of_kept_waiting(clock) -> None:
    c, seen = client([(200, OK)], throttle=Throttle(2, 2))
    for _ in range(2):
        await c.scrape("https://x/", max_age_s=0)
    with pytest.raises(RateLimited, match="a minute"):
        await c.scrape("https://x/", max_age_s=0)
    assert len(seen) == 2


async def test_search_and_scrape_are_counted_apart(clock) -> None:
    c, _ = client([(200, OK)], throttle=Throttle(1, 2))
    await c.scrape("https://x/", max_age_s=0)
    await c.search("dairy", ["x"], 5)


async def test_429_is_waited_out_in_the_background(clock, patient) -> None:
    c, seen = client([(429, {}), (200, OK)])
    assert (await c.scrape("https://x/", max_age_s=0)).markdown == "text"
    assert len(seen) == 2 and clock["slept"] == [60]


async def test_rate_limits_never_open_the_breaker(clock) -> None:
    c, _ = client([(429, {}), (200, OK)], breaker=Breaker(threshold=1))
    with pytest.raises(RateLimited):
        await c.scrape("https://x/", max_age_s=0)
    clock["now"] += 61
    await c.scrape("https://x/", max_age_s=0)


async def test_no_more_calls_at_once_than_the_plan_allows() -> None:
    throttle, running, most = Throttle(100, 2), 0, 0

    async def one() -> None:
        nonlocal running, most
        async with throttle.turn("/v2/scrape"):
            running += 1
            most = max(most, running)
            await asyncio.sleep(0.01)
            running -= 1

    await asyncio.gather(*(one() for _ in range(8)))
    assert most == 2


async def test_slow_sites_get_more_time_in_the_background_and_scripts_get_rendered(patient) -> None:
    c, seen = client([(200, OK)])
    await c.scrape("https://x/", max_age_s=0, render=True)
    body = json.loads(seen[0].content)
    assert body["timeout"] == 120_000 and body["waitFor"] == 10_000 and body["onlyMainContent"] is False
