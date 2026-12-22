from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import CurrencyResult, Jurisdiction
from ghidha_mcp.text import fence
from ghidha_mcp.tools.common import ToolContext, result


def describe_currency(r: CurrencyResult) -> str:
    lines = [f"{r.jurisdiction}: {r.verdict} (corpus {r.corpus_version}, {r.trust})", r.meaning]
    for p in r.passages:
        lines.append(f"\n{p.citation_key}: {p.verdict}")
        for f in p.findings:
            lines += [
                f"- {f.relation}: {f.note_en}\n  {f.note_ar}",
                f"  corpus: {f.corpus_quote}",
                f"  live: {fence(f.live_quote, key=f.web_key, url=f.url)}",
            ]
    lines.append("\nPages")
    lines += [f"- {p.status}: {p.url} ({p.found_by}) {p.web_key or p.detail}" for p in r.pages]
    return "\n".join(lines)


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Is the reviewed corpus still the latest?",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True
        ),
    )
    async def verify_corpus_currency(
        question: Annotated[
            str, Field(max_length=500, description="Topic, e.g. 'documents to import chilled meat'. No personal data.")
        ],
        jurisdiction: Annotated[Jurisdiction, Field(description="Country whose rules to check")],
    ) -> Annotated[CallToolResult, CurrencyResult]:
        """Check whether what GHIDHA already has on a topic ("our corpus", "our stored rules") is still the latest, by
        comparing it with the live official pages. Also for "is this rule, fine, ban or date still in force?".
        For "what changed?" use start_watch instead.
        Each finding quotes both texts. 'not_confirmed' means the pages did not cover the point, not that it is
        wrong. Takes up to a minute and uses about 25 web credits."""
        async with tools.call("verify_corpus_currency", "web.read") as who:
            found = await tools.services.verify.check(question, jurisdiction, who)
        return result(describe_currency(found), found)
