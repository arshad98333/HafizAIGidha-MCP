from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import Jurisdiction, SearchResult
from ghidha_mcp.text import fence
from ghidha_mcp.tools.common import ToolContext, result


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Search official regulator sites",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=False, open_world_hint=True
        ),
    )
    async def search_official_web(
        keywords: Annotated[
            list[str],
            Field(
                min_length=1,
                max_length=8,
                description="Topic words of 1 to 4 words each, e.g. ['chilled dairy', 'import']. No names or IDs.",
            ),
        ],
        jurisdictions: Annotated[list[Jurisdiction], Field(min_length=1, description="Countries to search in")],
    ) -> Annotated[CallToolResult, SearchResult]:
        """Find pages on official GCC food regulators' websites. Returns up to 5 links; read one with
        fetch_official_page before relying on it. Never put personal or shipment data in the keywords."""
        async with tools.call("search_official_web", "web.read") as who:
            found = await tools.services.pages.search(keywords, jurisdictions, who)
        lines = [f"{i}. {h.title}\n   {h.url}\n   {h.snippet}" for i, h in enumerate(found.hits, 1)]
        listing = fence("\n".join(lines), key="search", url="search results") if lines else "No official page matched."
        return result(f"{len(found.hits)} official pages (UNVERIFIED_WEB) for: {found.query}\n{listing}", found)
