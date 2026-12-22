from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import FreshnessResult, PageChange
from ghidha_mcp.tools.common import ToolContext, result


def describe_change(change: PageChange) -> str:
    lines = [f"[{change.status}] {change.url}"]
    if change.citation_keys:
        shown = ", ".join(change.citation_keys[:6])
        rest = len(change.citation_keys) - 6
        lines.append(f"  corpus keys: {shown}" + (f" and {rest} more" if rest > 0 else ""))
    if change.new_web_key and change.status != "unchanged":
        lines.append(f"  new version: {change.new_web_key}   old version: {change.old_web_key or 'none'}")
    if change.detail:
        lines.append(f"  {change.detail}")
    if brief := change.brief:
        lines.append(f"  brief ({brief.written_by}): {brief.headline_en}")
        if brief.headline_ar:
            lines.append(f"  {brief.headline_ar}")
        lines += [f"  - {p.en}\n    {p.ar}" for p in brief.points]
    if change.diff:
        lines.append(change.diff)
    return "\n".join(lines)


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Has the page behind a citation changed?",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
    )
    async def check_source_freshness(
        citation_key: Annotated[
            str, Field(max_length=200, description="<country>-PROFILE:<section>, e.g. SA-PROFILE:import_clearance")
        ],
    ) -> Annotated[CallToolResult, FreshnessResult]:
        """Has the official page behind a citation or corpus section changed? Use it when the user asks whether a
        source, page or citation was changed, edited or updated, or about its freshness. Compares the live page with
        the last version on file. Never make up a key for one rule, fine or law: ask verify_corpus_currency. A
        change is a reason to warn a person; it never changes a compliance outcome."""
        async with tools.call("check_source_freshness", "web.read") as who:
            found = await tools.services.watch.freshness(citation_key, who)
        text = "\n".join(describe_change(p) for p in found.pages)
        return result(f"{citation_key}: {found.status} ({found.trust})\n{text}", found)
