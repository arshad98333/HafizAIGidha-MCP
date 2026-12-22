from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from ghidha_mcp import repository
from ghidha_mcp.adapters.db import PostgresDatabase, SqliteDatabase
from ghidha_mcp.container import open_services
from ghidha_mcp.demo import AFTER, BEFORE, FakeReader
from ghidha_mcp.errors import CreditsExhausted, NotFound, PageUnusable, WebUnavailable
from ghidha_mcp.models import Jurisdiction
from ghidha_mcp.settings import Settings
from tests.conftest import PG, URL, person

SA = [Jurisdiction.SA]
WHO = person()


@pytest.fixture(params=["sqlite", "postgres"])
async def services(request, tmp_path, reader):
    """The same behaviour on both databases."""
    extra = {}
    if request.param == "postgres":
        if not PG:
            pytest.skip("MCP_TEST_POSTGRES is not set")
        user, rest = PG.split("@")
        host, database = rest.split("/")
        db = await PostgresDatabase.open(host=host, database=database, user=user, password="x", tls=False)
        await db.script("DROP SCHEMA public CASCADE; CREATE SCHEMA public")
        await db.close()
        extra = {"postgres_host": host, "postgres_database": database, "postgres_user": user, "postgres_password": "x"}
    async with open_services(Settings(home=tmp_path, **extra), reader=reader) as s:
        yield s


async def run(services, who=WHO) -> dict[str, int]:
    handle = (await services.watch.start(SA, who)).handle
    await services.worker.drain()
    return (await services.watch.status(handle, who)).counts


async def test_changes_are_found_once(services, reader) -> None:
    assert await run(services) == {"first_seen": 2}
    assert await run(services) == {"unchanged": 2}
    reader.pages[URL] = AFTER
    assert await run(services) == {"changed": 1, "unchanged": 1}
    assert await run(services) == {"unchanged": 2}
    reader.pages[URL] = BEFORE  # the regulator reverts the edit: that is news too
    assert await run(services) == {"changed": 1, "unchanged": 1}


async def test_reading_a_page_does_not_hide_its_change_from_the_watch(services, reader) -> None:
    await run(services)
    reader.pages[URL] = AFTER
    await services.pages.fetch(URL, WHO, fresh=True)
    await services.watch.freshness("SA-PROFILE:legal_framework#2", WHO)
    assert (await run(services))["changed"] == 1


async def test_a_run_survives_a_crash_without_losing_the_change(services, reader, monkeypatch) -> None:
    await run(services)
    reader.pages[URL] = AFTER
    handle = (await services.watch.start(SA, WHO)).handle
    # A worker reads the page, stores the new version, and dies before recording the result.
    items = [await services.repo.claim_item(), await services.repo.claim_item()]
    for item in items:
        await services.watch.compare(item.source, item.baseline_key, item.principal)
    await services.worker.drain()
    assert (await services.watch.status(handle, WHO)).status == "running"  # leases still held
    real_now = repository.now
    monkeypatch.setattr(repository, "now", lambda: real_now() + repository.LEASE + timedelta(seconds=1))
    await services.worker.drain()
    assert (await services.watch.status(handle, WHO)).counts == {"changed": 1, "unchanged": 1}


async def test_a_page_that_keeps_crashing_workers_is_given_up(services, monkeypatch) -> None:
    handle = (await services.watch.start(SA, WHO)).handle
    clock = [repository.now()]
    monkeypatch.setattr(repository, "now", lambda: clock[0])
    for _ in range(repository.MAX_ATTEMPTS):
        while await services.repo.claim_item():
            pass
        clock[0] += repository.LEASE + timedelta(seconds=1)
    await services.worker.drain()
    assert (await services.watch.status(handle, WHO)).counts == {"failed": 2}


async def test_two_workers_never_take_the_same_page(services) -> None:
    await services.watch.start([], WHO)
    items = await asyncio.gather(*(services.repo.claim_item() for _ in range(25)))
    urls = [i.source.url for i in items if i]
    assert len(urls) == len(set(urls)) > 5


async def test_block_page_is_suspect_and_keeps_the_baseline(services, reader) -> None:
    law = "Article. The importer shall keep records of each consignment.\n" * 60
    reader.pages[URL] = law
    await run(services)
    reader.pages[URL] = "Service unavailable. Please come back later while we complete scheduled maintenance work here."
    assert (await run(services))["suspect"] == 1
    reader.pages[URL] = law
    assert await run(services) == {"unchanged": 2}


async def test_error_page_is_a_failure_not_a_change(services, reader) -> None:
    await run(services)
    reader.status[URL] = 404
    assert await run(services) == {"failed": 1, "unchanged": 1}


async def test_redirect_off_allowlist_is_discarded(services, reader) -> None:
    reader.final[URL] = "https://evil.com/"
    assert await run(services) == {"failed": 1, "first_seen": 1}
    assert await services.repo.latest_snapshot(WHO.tenant_id, URL) is None


async def test_tenants_do_not_see_each_other(services) -> None:
    handle = (await services.watch.start(SA, WHO)).handle
    await services.worker.drain()
    key = (await services.repo.latest_snapshot(WHO.tenant_id, URL)).web_key
    other = person("tenant-b")
    for attempt in (services.watch.status(handle, other), services.pages.stored(other, key)):
        with pytest.raises(Exception, match="No s"):
            await attempt
    assert await run(services, other) == {"first_seen": 2}


async def test_empty_page_is_refused(services, reader) -> None:
    reader.pages[URL] = "   "
    with pytest.raises(PageUnusable):
        await services.pages.fetch(URL, WHO)


async def test_every_fetch_is_audited_and_the_log_only_grows(services) -> None:
    await services.pages.fetch(URL, WHO)
    with pytest.raises(Exception, match="allowlist"):
        await services.pages.fetch("https://evil.com/", WHO)
    db = services.repo._db
    rows = await db.fetch("SELECT * FROM audit_log ORDER BY at")
    assert [(r["outcome"], r["user_id"]) for r in rows] == [("ok", WHO.user_id), ("blocked_url", WHO.user_id)]
    assert rows[0]["content_hash"] and rows[0]["request_id"]
    for sql in ("DELETE FROM audit_log", "UPDATE audit_log SET outcome = 'x'"):
        with pytest.raises(Exception, match="append-only"):
            await db.fetch(sql)


async def test_web_credits_block_at_limit(tmp_path) -> None:
    reader = FakeReader(default=BEFORE)
    async with open_services(Settings(home=tmp_path, web_credits_daily=10, fetch_cache_hours=0), reader=reader) as s:
        for _ in range(2):
            await s.pages.fetch(URL, WHO)
        with pytest.raises(CreditsExhausted):
            await s.pages.fetch(URL, WHO)
        await s.pages.fetch(URL, person("tenant-b"))
    assert len(reader.scraped) == 3


async def test_sqlite_is_shared_by_several_ai_tools(tmp_path) -> None:
    one, two = await SqliteDatabase.open(tmp_path / "x.db"), await SqliteDatabase.open(tmp_path / "x.db")
    repos = [repository.Repository(one), repository.Repository(two)]
    await repos[0].migrate()
    await repos[1].migrate()
    await asyncio.gather(*(repos[i % 2].audit(WHO, "fetch", "ok") for i in range(60)))
    assert (await one.fetch("SELECT count(*) AS n FROM audit_log"))[0]["n"] == 60
    await one.close()
    await two.close()


async def test_reader_down_is_reported_not_raised_in_a_run(services, reader, monkeypatch) -> None:
    async def down(*_a, **_k):
        raise WebUnavailable("down")

    monkeypatch.setattr(reader, "scrape", down)
    assert await run(services) == {"failed": 2}


async def test_every_country_is_watched_and_citations_follow_the_better_page(services) -> None:
    chosen = await services.watch._watchable([])
    assert {s.jurisdiction.value for s in chosen} == {"AE", "SA", "QA", "KW", "OM", "BH"}
    by_url = {s.url: s.citation_keys for s in chosen}
    assert len(by_url["https://uaelegislation.gov.ae/en/legislations/1161/download"]) >= 17
    assert "SA-PROFILE:import_clearance" in by_url[URL]
    assert not any("decree.om" in u or "ecolex" in u for u in by_url)


async def test_a_shell_without_the_law_is_not_stored_as_the_law(services, reader) -> None:
    law = "https://uaelegislation.gov.ae/en/legislations/1161/download"
    shell = "Legislation portal. Please enable scripts to view this page. " * 5
    reader.pages[law] = reader.rendered[law] = shell
    with pytest.raises(PageUnusable, match="without the legal text"):
        await services.pages.fetch(law, WHO)
    assert await services.repo.latest_snapshot(WHO.tenant_id, law) is None


async def test_a_page_built_by_scripts_is_read_with_a_second_slower_look(services, reader) -> None:
    law = "https://uaelegislation.gov.ae/en/legislations/1161/download"
    reader.pages[law] = "Please enable scripts to view this page. " * 5
    reader.rendered[law] = "Article 8 Import. The importer shall obtain approval before the first import. " * 5
    page = await services.pages.fetch(law, WHO)
    assert "Article 8" in page.text and reader.scraped == [law, law]


async def test_pages_without_rules_are_not_watched(services) -> None:
    assert not any("AboutUs" in s.url for s in await services.watch._watchable([]))


@pytest.mark.parametrize(
    "key", ["KW:operative_regulation", "KW-operative_regulation#1", "kw-profile:legal_framework.operative_regulation"]
)
async def test_a_shortened_citation_key_finds_the_same_pages(services, key) -> None:
    full = await services.watch.freshness("KW-PROFILE:legal_framework.operative_regulation#1", person())
    short = await services.watch.freshness(key, person())
    assert [p.url for p in short.pages] == [p.url for p in full.pages]
    with pytest.raises(NotFound, match="KW-PROFILE:halal_requirements"):  # the answer lists keys that exist
        await services.watch.freshness("KW:article64_fine", person())
