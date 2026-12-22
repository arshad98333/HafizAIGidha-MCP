"""Read-only access to GHIDHA's reviewed corpus: hybrid search (keywords + vectors + semantic ranker).

Query vectors come from the embedding deployment that built the index; another model would not match it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable
from typing import Any, Protocol

import httpx
from pydantic import BaseModel

from ghidha_mcp.errors import CorpusUnavailable
from ghidha_mcp.models import Jurisdiction

log = logging.getLogger(__name__)


class Passage(BaseModel):
    citation_key: str
    title: str
    text: str
    section: str = ""
    topics: list[str] = []
    source_url: str | None = None
    corpus_version: str = ""


class Corpus(Protocol):
    async def search(self, question: str, jurisdiction: Jurisdiction, top: int) -> list[Passage]: ...
    async def embed(self, texts: list[str]) -> list[list[float]]: ...


class AzureCorpus:
    API_VERSION = "2025-09-01"

    def __init__(
        self,
        http: httpx.AsyncClient,
        token: Callable[[], Awaitable[str]],
        openai: Any,
        *,
        indexes: list[str],
        deployment: str,
        dimensions: int,
    ) -> None:
        self._http, self._token, self._openai = http, token, openai
        self._indexes, self._deployment, self._dimensions = indexes, deployment, dimensions

    async def embed(self, texts: list[str]) -> list[list[float]]:
        vectors: list[list[float]] = []
        try:
            for i in range(0, len(texts), 64):
                r = await self._openai.embeddings.create(
                    model=self._deployment, input=texts[i : i + 64], dimensions=self._dimensions
                )
                vectors += [d.embedding for d in r.data]
        except Exception as exc:
            log.warning("embedding_failed", extra={"error": type(exc).__name__, "detail": str(exc)[:200]})
            raise CorpusUnavailable("The embedding model cannot be reached, so the corpus was not searched.") from exc
        return vectors

    async def search(self, question: str, jurisdiction: Jurisdiction, top: int) -> list[Passage]:
        vector = (await self.embed([question]))[0]
        body = {
            "search": question,
            "searchFields": "text,match_text,title",
            "select": "citation_key,title,text,section,topics,source_url,corpus_version",
            # Only what every GHIDHA user may read; jurisdiction is an enum, so it is safe in a filter.
            "filter": f"jurisdiction eq '{jurisdiction.value}' and visibility/any(v: v eq 'public')",
            "vectorQueries": [{"kind": "vector", "vector": vector, "fields": "text_vector", "k": 20}],
            "queryType": "semantic",
            "semanticConfiguration": "legal-semantic",
            "top": top,
        }
        for index in self._indexes:
            try:
                r = await self._http.post(
                    f"/indexes/{index}/docs/search",
                    params={"api-version": self.API_VERSION},
                    json=body,
                    headers={"authorization": f"Bearer {await self._token()}"},
                )
            except httpx.HTTPError as exc:
                raise CorpusUnavailable("GHIDHA's corpus search cannot be reached.") from exc
            if r.status_code == 404:
                continue
            if r.is_error:
                log.warning("corpus_search_failed", extra={"status": r.status_code, "body": r.text[:300]})
                hint = " The identity lacks Search Index Data Reader." if r.status_code == 403 else ""
                raise CorpusUnavailable(f"GHIDHA's corpus search answered HTTP {r.status_code}.{hint}")
            return [Passage.model_validate({k: v for k, v in d.items() if v is not None}) for d in r.json()["value"]]
        raise CorpusUnavailable(f"No corpus index found ({', '.join(self._indexes)}). Run GHIDHA's ingest job first.")
