"""Is the reviewed corpus still the latest? Corpus passages (RAG) against live official pages.

The model only pairs up quotes. Code checks that both quotes exist and derives the verdict from them.
"""

from __future__ import annotations

import asyncio
import logging
import math
import re
from typing import Literal

from ghidha_mcp import telemetry
from ghidha_mcp.adapters.azure_ai import Comparer, QuotedPair
from ghidha_mcp.adapters.corpus import Corpus, Passage
from ghidha_mcp.errors import CorpusUnavailable, CreditsExhausted, GhidhaError, InvalidInput, NotFound
from ghidha_mcp.models import (
    CurrencyFinding,
    CurrencyResult,
    CurrencyVerdict,
    Jurisdiction,
    LivePage,
    PassageCheck,
    Principal,
)
from ghidha_mcp.services.pages import Page, PageService
from ghidha_mcp.text import quotes, words

log = logging.getLogger(__name__)

FoundBy = Literal["corpus source", "official search"]
PASSAGES = 3
SOURCE_PAGES = 2
SEARCH_PAGES = 2
EXCERPTS = 10
CHUNK = 1_200
MAX_CHUNKS = 160  # per page; keeps one long law from using the whole embedding quota
COUNTRY = {
    Jurisdiction.AE: "UAE", Jurisdiction.SA: "Saudi Arabia", Jurisdiction.QA: "Qatar",
    Jurisdiction.KW: "Kuwait", Jurisdiction.OM: "Oman", Jurisdiction.BH: "Bahrain", Jurisdiction.GSO: "GCC",
}  # fmt: skip
MEANING = {
    CurrencyVerdict.appears_current: "Live official text agrees with the corpus on the quoted points, and nothing "
    "quoted contradicts it. Points without a quote were not confirmed.",
    CurrencyVerdict.possibly_outdated: "Live official text differs from the corpus on at least one quoted point. "
    "A person must compare the two before relying on the corpus.",
    CurrencyVerdict.not_confirmed: "The official pages were read but did not state the same points, so this check "
    "says nothing about whether the corpus is current.",
    CurrencyVerdict.source_unavailable: "No official page could be read, so nothing was checked.",
}


def split(text: str) -> list[str]:
    """Paragraph-aligned chunks of about CHUNK characters."""
    chunks, current = [], ""
    for block in re.split(r"\n\s*\n|\n(?=#|\s*(?:Article|المادة|مادة)\b)", text):
        for piece in (block[i : i + CHUNK] for i in range(0, len(block), CHUNK)):
            if current and len(current) + len(piece) > CHUNK:
                chunks.append(current)
                current = ""
            current = f"{current}\n{piece}".strip()
    if current:
        chunks.append(current)
    return [c for c in chunks if len(c) >= 40][:MAX_CHUNKS]


def cosine(a: list[float], b: list[float]) -> float:
    norm = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(y * y for y in b))
    return sum(x * y for x, y in zip(a, b, strict=True)) / norm if norm else 0.0


def verdict_for(findings: list[CurrencyFinding]) -> CurrencyVerdict:
    if any(f.relation == "different" for f in findings):
        return CurrencyVerdict.possibly_outdated
    return CurrencyVerdict.appears_current if findings else CurrencyVerdict.not_confirmed


class VerifyService:
    def __init__(self, corpus: Corpus | None, comparer: Comparer | None, pages: PageService) -> None:
        self._corpus, self._comparer, self._pages = corpus, comparer, pages

    async def check(self, question: str, jurisdiction: Jurisdiction, who: Principal) -> CurrencyResult:
        if self._corpus is None or self._comparer is None:
            raise CorpusUnavailable(
                "The corpus connection is not configured. Set MCP_SEARCH_ENDPOINT, MCP_EMBEDDING_ENDPOINT, "
                "MCP_AZURE_OPENAI_ENDPOINT and MCP_AZURE_OPENAI_DEPLOYMENT."
            )
        if len(question.strip()) < 3:
            raise InvalidInput("Ask about a topic, for example 'health certificate for chilled dairy'.")
        passages = await self._corpus.search(question, jurisdiction, PASSAGES)
        if not passages:
            raise NotFound(f"The reviewed corpus has nothing on this for {jurisdiction}.")
        pages, texts = await self._live_pages(passages, jurisdiction, who)
        checks: list[PassageCheck] = []
        if texts:
            excerpts = await self._closest(question, passages, texts)
            pairs = await self._pair(passages, excerpts)
            checks = [self._judge(i, p, pairs, excerpts) for i, p in enumerate(passages)]
        else:
            down = CurrencyVerdict.source_unavailable
            checks = [PassageCheck(citation_key=p.citation_key, title=p.title, verdict=down) for p in passages]
        found = {c.verdict for c in checks}
        overall = next(v for v in (
            CurrencyVerdict.possibly_outdated, CurrencyVerdict.appears_current,
            CurrencyVerdict.not_confirmed, CurrencyVerdict.source_unavailable,
        ) if v in found)  # fmt: skip
        telemetry.currency_verdict_total.add(1, {"verdict": overall.value})
        telemetry.model_claims_total.add(sum(len(c.findings) for c in checks), {"kind": "currency", "kept": True})
        telemetry.model_claims_total.add(sum(c.dropped_findings for c in checks), {"kind": "currency", "kept": False})
        return CurrencyResult(
            verdict=overall,
            meaning=MEANING[overall],
            jurisdiction=jurisdiction,
            corpus_version=passages[0].corpus_version,
            passages=checks,
            pages=pages,
        )

    async def _live_pages(
        self, passages: list[Passage], jurisdiction: Jurisdiction, who: Principal
    ) -> tuple[list[LivePage], list[Page]]:
        cited = dict.fromkeys(self._pages.better_source(p.source_url) for p in passages if p.source_url)
        sources = list(cited)[:SOURCE_PAGES]
        found: list[str] = []
        try:
            # Words from the corpus, never from the question: the question stays inside our Azure tenant.
            topic = passages[0].section.split(".")[0].replace("_", " ")
            words = [COUNTRY[jurisdiction], "food", topic[:50], *passages[0].topics[:2]]
            hits = await self._pages.search([w for w in words if w], [jurisdiction], who)
            found = [h.url for h in hits.hits if h.url not in sources][:SEARCH_PAGES]
        except CreditsExhausted:
            raise
        except GhidhaError as exc:
            log.info("currency_search_skipped", extra={"reason": exc.code})
        wanted: list[tuple[str, FoundBy]] = [(u, "corpus source") for u in sources]
        wanted += [(u, "official search") for u in found]

        async def read(url: str) -> Page | GhidhaError:
            try:
                return await self._pages.fetch(url, who, fresh=True)
            except GhidhaError as exc:
                return exc

        results = await asyncio.gather(*(read(u) for u, _ in wanted))
        listing, texts = [], []
        for (url, how), r in zip(wanted, results, strict=True):
            if isinstance(r, Page):
                s = r.snapshot
                texts.append(r)
                listing.append(
                    LivePage(url=s.url, status="read", found_by=how, web_key=s.web_key, fetched_at=s.last_seen_at)
                )
            else:
                listing.append(LivePage(url=url, status="failed", found_by=how, detail=str(r)))
        return listing, texts

    async def _closest(self, question: str, passages: list[Passage], pages: list[Page]) -> list[tuple[Page, str]]:
        """The live excerpts nearest to the question or a passage, by the corpus's own embedding model."""
        assert self._corpus
        chunks = [(page, chunk) for page in pages for chunk in split(page.text)]
        if len(chunks) <= EXCERPTS:
            return chunks
        wanted = [question, *(p.text[:6000] for p in passages)]
        vectors = await self._corpus.embed(wanted + [c for _, c in chunks])
        targets, rest = vectors[: len(wanted)], vectors[len(wanted) :]

        def rank() -> list[int]:
            score = [max(cosine(t, v) for t in targets) for v in rest]
            return sorted(range(len(rest)), key=lambda i: -score[i])[:EXCERPTS]

        return [chunks[i] for i in await asyncio.to_thread(rank)]

    async def _pair(self, passages: list[Passage], excerpts: list[tuple[Page, str]]) -> list[QuotedPair]:
        assert self._comparer
        try:
            return await self._comparer.compare(
                [f"[{p.citation_key}] {p.text}" for p in passages],
                [(page.snapshot.web_key, page.snapshot.url, text) for page, text in excerpts],
            )
        except Exception as exc:
            # "We could not compare" must never read as "nothing changed".
            log.warning("currency_compare_failed", extra={"error": type(exc).__name__})
            raise CorpusUnavailable("The comparison model did not answer, so nothing was checked. Try again.") from exc

    @staticmethod
    def _judge(
        number: int, passage: Passage, pairs: list[QuotedPair], excerpts: list[tuple[Page, str]]
    ) -> PassageCheck:
        kept, dropped = [], 0
        for pair in (p for p in pairs if p.passage == number):
            real = (
                0 <= pair.excerpt < len(excerpts)
                and min(len(pair.corpus_quote.strip()), len(pair.live_quote.strip())) >= 4
                and quotes(passage.text, pair.corpus_quote)
                and quotes(excerpts[pair.excerpt][1], pair.live_quote)
                and not (pair.relation == "different" and words(pair.corpus_quote) == words(pair.live_quote))
            )
            if not real:
                dropped += 1
                log.info("currency_pair_dropped", extra=pair.model_dump(exclude={"note_en", "note_ar"}))
                continue
            s = excerpts[pair.excerpt][0].snapshot
            kept.append(
                CurrencyFinding(
                    relation=pair.relation,
                    corpus_quote=pair.corpus_quote,
                    live_quote=pair.live_quote,
                    web_key=s.web_key,
                    url=s.url,
                    note_en=pair.note_en,
                    note_ar=pair.note_ar,
                )
            )
        return PassageCheck(
            citation_key=passage.citation_key,
            title=passage.title,
            verdict=verdict_for(kept),
            findings=kept,
            dropped_findings=dropped,
        )
