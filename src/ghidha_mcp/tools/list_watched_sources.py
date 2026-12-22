from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import Jurisdiction, WatchedSources
from ghidha_mcp.tools.common import ToolContext, result


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="List allowed regulator sites",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def list_watched_sources(
        jurisdiction: Annotated[Jurisdiction | None, Field(description="One country, or omit for all")] = None,
    ) -> Annotated[CallToolResult, WatchedSources]:
        """Show which official sites may be read, how far each is trusted, and which pages are watched."""
        async with tools.call("list_watched_sources", "web.read"):
            found = tools.services.pages.watched_sources(jurisdiction)
        lines = [
            f"{s.jurisdiction} {s.host} (Tier {s.tier}: {s.allowed_use})"
            + "".join(f"\n   watches {u}" for u in s.watched_urls)
            for s in found.sources
        ]
        return result("\n".join(lines), found)
