"""A self-contained run of the use case. The page text is invented; no network or account is needed."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from ghidha_mcp.adapters.firecrawl import RawHit, RawPage, RawSearch
from ghidha_mcp.auth import LOCAL
from ghidha_mcp.container import open_services
from ghidha_mcp.models import Jurisdiction
from ghidha_mcp.settings import Settings
from ghidha_mcp.tools.check_source_freshness import describe_change

BEFORE = """# Regulations (SIMULATED TEXT, NOT REAL LAW)

## Import of chilled dairy products
Article 4. Chilled milk and dairy products shall be transported at a temperature between 0 °C and 5 °C.
Article 5. Each consignment shall carry a health certificate issued by the competent authority of the country of origin.
Article 6. The remaining shelf life on arrival shall be at least 50% of the total shelf life.

Visitors: 120,553
Last updated: 01/12/2026
"""
AFTER = (
    BEFORE.replace("between 0 °C and 5 °C", "between 0 °C and 4 °C")
    .replace(
        "Article 6.",
        "Article 5 bis. A continuous temperature record shall accompany each consignment from loading to arrival.\n"
        "Article 6.",
    )
    .replace("120,553", "121,008")
    .replace("01/12/2026", "22/12/2026")
)


class FakeReader:
    """Stands in for Firecrawl in the demo, the tests and the evals."""

    def __init__(self, pages: dict[str, str] | None = None, default: str | None = None) -> None:
        self.pages, self.default = pages or {}, default
        self.rendered: dict[str, str] = {}  # what a script-built page shows once its scripts ran
        self.final: dict[str, str] = {}
        self.status: dict[str, int] = {}
        self.scraped: list[str] = []
        self.hits: list[RawHit] = []
        self.queries: list[tuple[str, list[str]]] = []

    async def scrape(self, url: str, *, max_age_s: int, render: bool = False) -> RawPage:
        self.scraped.append(url)
        text = self.rendered.get(url, "") if render else self.pages.get(url, self.default or "")
        final, status = self.final.get(url, url), self.status.get(url, 200)
        return RawPage(text, "Regulations", final, status, f"demo-{len(self.scraped)}", 5)

    async def search(self, query: str, hosts: list[str], limit: int) -> RawSearch:
        self.queries.append((query, hosts))
        return RawSearch(self.hits[:limit], 2)


async def run_demo(out: Callable[[str], None]) -> None:
    url = "https://www.sfda.gov.sa/en/regulations"
    reader = FakeReader({url: BEFORE}, default=BEFORE.replace("Regulations", "Law"))
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        settings = Settings(home=Path(tmp), ghidha_api_url=None, postgres_host=None, storage_account_url=None)
        async with open_services(settings, reader=reader) as s:
            out("DEMO: the page text below is invented. Nothing leaves this computer.\n")
            out("Day 1. First check of Saudi Arabia records the starting versions.")
            first = await s.watch.start([Jurisdiction.SA], LOCAL)
            await s.worker.drain()
            out(f"  {(await s.watch.status(first.handle, LOCAL)).counts}\n")

            out("Overnight the regulator edits one page (and its visitor counter, which must not count).\n")
            reader.pages[url] = AFTER

            out('Day 2. An assistant is asked "What changed in Saudi food rules?" and calls start_watch.')
            second = await s.watch.start([Jurisdiction.SA], LOCAL)
            await s.worker.drain()
            status = await s.watch.status(second.handle, LOCAL)
            out(f"  {status.counts}\n")
            for change in status.changes:
                out(describe_change(change) + "\n")

            key = status.changes[0].new_web_key
            assert key
            out("The compliance officer agrees to report it, and the assistant calls report_change.")
            report = await s.reports.report(key, LOCAL)
            out(f"  {report.status}: {report.detail}")
