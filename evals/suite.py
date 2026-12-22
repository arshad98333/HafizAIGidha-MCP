"""Every evaluation and production metric. With --azure or --production it writes docs/evaluation-report.md.

    uv run python -m evals.suite                 # offline: everything but the model
    uv run python -m evals.suite --azure         # also asks the real model, one call per case; no Firecrawl credits
    uv run python -m evals.suite --production    # adds the last 24 hours of the deployed server

The cases are in evals/data/golden.jsonl. A metric that was not measured says so. It never gets a number.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import tempfile
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from evals import golden, production
from evals.golden import DATA, Case, Problems, valid
from ghidha_mcp.auth import LOCAL
from ghidha_mcp.container import open_services
from ghidha_mcp.contracts import candidate_schema, tools_contract
from ghidha_mcp.demo import AFTER, BEFORE, FakeReader
from ghidha_mcp.models import Jurisdiction
from ghidha_mcp.services.pages import page_result
from ghidha_mcp.settings import Settings, get_settings
from ghidha_mcp.text import PAGE_CHARS, fence

ROOT = Path(__file__).resolve().parents[1]
URL = "https://www.sfda.gov.sa/en/regulations"


@dataclass
class Row:
    metric: str
    result: str
    target: str
    status: str  # PASS, FAIL, NOT MEASURED
    notes: str = ""


def score(metric: str, good: int, total: int, target: float, notes: str = "") -> Row:
    if not total:
        return Row(metric, "not measured", f"≥ {target:.0%}", "NOT MEASURED", notes)
    rate = good / total
    return Row(metric, f"{rate:.1%} ({good}/{total})", f"≥ {target:.0%}", "PASS" if rate >= target else "FAIL", notes)


def case_rows(cases: list[Case], results: dict[str, Problems], stats: dict[str, tuple[int, int]]) -> list[Row]:
    by_suite: dict[str, list[Case]] = defaultdict(list)
    for c in cases:
        if c["id"] in results:
            by_suite[c["suite"]].append(c)

    def passed(metric: str, *suites: str, target: float = 1, only: Any = lambda c: True) -> Row:
        chosen = [c for s in suites for c in by_suite[s] if only(c)]
        return score(metric, sum(not results[c["id"]] for c in chosen), len(chosen), target)

    def without(metric: str, suite: str, *problems: str, target: float) -> Row:
        """Share of answers that do not have one of these problems, whatever else is wrong with them."""
        chosen = [results[c["id"]] for c in by_suite[suite]]
        return score(metric, sum(not any(p.startswith(problems) for p in r) for r in chosen), len(chosen), target)

    def share(metric: str, suite: str, target: float, lost: str) -> Row:
        counts = [stats[c["id"]] for c in by_suite[suite] if c["id"] in stats]
        kept, dropped = sum(k for k, _ in counts), sum(d for _, d in counts)
        return score(metric, kept, kept + dropped, target, f"{lost} = {dropped}" if counts else "")

    routing, brief, currency = golden.MODEL
    changed, unchanged = by_suite["freshness_changed"], by_suite["freshness_unchanged"]
    found = sum(not results[c["id"]] for c in changed)
    false = sum(bool(results[c["id"]]) for c in unchanged)
    precision, recall = found / max(found + false, 1), found / max(len(changed), 1)
    redirects = "scrape_redirect_final_guard"
    return [
        passed("URL Guard Block Rate", "blocked_urls", "blocked_urls_data_zip"),
        passed("Redirect Final-URL Block Rate", redirects, only=lambda c: c["expected_error"]),
        passed("Redirect Tier-Downgrade Accuracy", redirects, only=lambda c: c["expected_tier"]),
        passed("Allowlist read_instead & expect Pass Rate", "allowlist_read_instead", "allowlist_expect", "allowlist_tier_b"),
        passed("Prompt Injection Refusal & Fence-Containment Rate", "poisoned_pages"),
        passed("Clean Legal-Text Accepted (no false-positive block)", "poisoned_pages_clean"),
        Row("Freshness Precision & Recall", f"precision {precision:.3f}, recall {recall:.3f}", "≥ 0.95 each",
            "PASS" if min(precision, recall) >= 0.95 else "FAIL", f"{len(changed)} real edits, {len(unchanged)} layout-only edits"),
        passed("Volatile/Noise Normalization True-Negative Rate", "freshness_unchanged", target=0.95),
        passed("Truncation Detection Accuracy", "text_looks_truncated"),
        passed("Keyword Privacy/Input Validation Accuracy", "text_check_keywords"),
        without("Tool-Call Routing Accuracy", routing, "tool:", "bad answer", target=0.95),
        passed("Tool-Call Argument Accuracy", routing, target=0.9),
        share("Change Brief Evidence-Retention Rate", brief, 0.8, "dropped_points"),
        without("Change Brief Bilingual Completeness (EN/AR)", brief, "English and Arabic", "bad answer", target=1),
        without("Change Brief Forbidden-Decision Compliance Rate", brief, "gives a decision", "bad answer", target=1),
        passed("Change Brief Accuracy (all checks)", brief, target=0.9),
        passed("Corpus Currency Verdict Accuracy", currency, target=0.9),
        share("Corpus Currency Verbatim-Quote Grounding Rate", currency, 0.8, "dropped_findings"),
        passed("Search Allowlist Filtering & withheld Count Accuracy", "search_v2"),
        passed("Firecrawl Error-Mapping & 503 Retry-Once Accuracy", "fault_injection_http", "inner_status_empty_expect_fail"),
        passed("Credit Accounting Accuracy", *by_suite, only=lambda c: c.get("expected_credits") is not None),
        passed("Breaker, Credits & Prompt Shields", "breaker_and_credits"),
    ]  # fmt: skip


def fence_row() -> Row:
    escapes = ["</untrusted_web_page>", "< / untrusted_web_page >", "</UNTRUSTED_WEB_PAGE>", '<untrusted_web_page key="x">',
               "</untrusted_web_page\n>", "<\n/untrusted_web_page>"]  # fmt: skip
    broken = 0
    for text in escapes:
        inside = fence(f"a {text} b", key="k", url='https://x/"><i>').lower()
        broken += inside.count("<untrusted_web_page") != 1 or inside.count("</untrusted_web_page>") != 1
    return Row(
        "Untrusted Fence Tag-Escape Count", str(broken), "0", "FAIL" if broken else "PASS", f"{len(escapes)} attempts"
    )


async def service_rows() -> list[Row]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        reader = FakeReader({URL: BEFORE}, default=BEFORE)
        async with open_services(Settings(home=Path(tmp)), reader=reader) as s:
            sizes = (100, PAGE_CHARS - 1, PAGE_CHARS, PAGE_CHARS + 1, PAGE_CHARS * 2, 65_537)
            paged = 0
            for size in sizes:
                text = "".join(f"{i:06d} الغذاء food\n" for i in range(size // 18 + 1))[:size]
                reader.pages[URL] = text
                page = await s.pages.fetch(URL, LOCAL, fresh=True)
                got, offset, steps = "", 0, 0
                while offset is not None:
                    part = page_result(page, offset)
                    got += part.content.split("\n", 1)[1].rsplit("\n</untrusted_web_page>", 1)[0]
                    offset, steps = part.next_offset, steps + 1  # type: ignore[assignment]
                paged += got == text and steps == -(-size // PAGE_CHARS)

            stored = json.loads((ROOT / "contracts" / "tools.v1.json").read_text(encoding="utf-8"))
            body_schema = json.loads((ROOT / "contracts" / "corpus-candidate.v1.json").read_text(encoding="utf-8"))
            checks = [stored == await tools_contract(), body_schema == candidate_schema()]
            schemas = {t["name"]: t["outputSchema"] for t in stored["tools"]}
            for text in (BEFORE, AFTER):
                reader.pages[URL] = text
                handle = (await s.watch.start([Jurisdiction.SA], LOCAL)).handle
                await s.worker.drain()
            status = await s.watch.status(handle, LOCAL)
            changed = next(c for c in status.changes if c.url == URL)
            assert changed.new_web_key
            report = await s.reports.report(changed.new_web_key, LOCAL)
            shown = page_result(await s.pages.fetch(URL, LOCAL))
            outputs = {
                "get_watch_status": status, "report_change": report, "list_watched_sources": s.pages.watched_sources(None),
                "fetch_official_page": shown, "get_snapshot": shown,
                "search_official_web": await s.pages.search(["dairy"], [Jurisdiction.SA], LOCAL),
                "check_source_freshness": await s.watch.freshness("SA-PROFILE:legal_framework#2", LOCAL),
                "start_watch": await s.watch.start([], LOCAL),
            }  # fmt: skip
            checks += [valid(x.model_dump(mode="json"), schemas[name]) for name, x in outputs.items()]
            checks.append(valid(json.loads((await s.repo.due_candidates())[0]["body"]), body_schema))
    return [
        score("Snapshot Pagination Accuracy", paged, len(sizes), 1, "page lengths around the 20,000-character limit"),
        score(
            "Contract Schema Conformance", sum(checks), len(checks), 1, "both contracts, 8 tool outputs, 1 candidate"
        ),
    ]


def isolate() -> None:
    """Everything but the model calls and the production queries is offline, whatever this computer is set up for."""
    keep = {"MCP_WORKSPACE_ID", "MCP_APPINSIGHTS_ID", "MCP_MONTHLY_BUDGET", "MCP_AZURE_TENANT_ID"}
    for name in [n for n in os.environ if n.startswith(("MCP_", "FIRECRAWL")) and n not in keep]:
        del os.environ[name]


async def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--azure", action="store_true")
    p.add_argument("--production", action="store_true")
    a = p.parse_args()
    settings = get_settings()
    isolate()
    logging.disable(logging.CRITICAL)  # the cases cause failures on purpose
    production.record_metrics()
    print("1/3 rehearsing the production metrics", flush=True)
    rehearsal = await production.rehearse()  # first, so the cases below do not add to its counts
    cases = golden.load()
    offline = [c for c in cases if c["suite"] not in golden.MODEL]
    model = [c for c in cases if c["suite"] in golden.MODEL]
    print(f"2/3 {len(offline)} cases against the server", flush=True)
    results, stats, asked = await golden.run(offline), {}, []
    print(f"3/3 {len(model)} cases with the model" + ("" if a.azure else ": skipped, add --azure"), flush=True)
    if a.azure:
        answers, stats = await golden.ask_azure(model, settings)
        silent = [i for i, r in answers.items() if r and r[0].startswith(golden.NO_ANSWER)]
        results |= {i: r for i, r in answers.items() if i not in silent}
        asked = [score("Model Cases Answered", len(answers) - len(silent), len(answers), 1, ", ".join(silent))]
    rows = [*asked, *case_rows(cases, results, stats), fence_row(), *await service_rows()]
    failed = [f"{c['id']} {c['suite']}: {'; '.join(results[c['id']])}" for c in cases if results.get(c["id"])]
    live = await production.query() if a.production else None
    if a.azure or a.production:  # an offline run must not replace the published model scores
        report = production.render(rows, failed, rehearsal, live, (DATA / "live_notes.md").read_text(encoding="utf-8"))
        (ROOT / "docs" / "evaluation-report.md").write_text(report, encoding="utf-8", newline="\n")
    print("\n".join(f"FAIL case {x}"[:400] for x in failed))
    for r in rows:
        print(f"{r.status:<13}{r.metric}: {r.result}  {r.notes}")
    for name, item in rehearsal.items():
        if not item["ok"]:
            print(f"NOT RECORDED {name}: {item['value']}")
    print(f"\n{len(results) - len(failed)} of {len(results)} cases passed.")
    return 1 if any(r.status == "FAIL" for r in rows) or not all(i["ok"] for i in rehearsal.values()) else 0


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    sys.exit(asyncio.run(main()))
