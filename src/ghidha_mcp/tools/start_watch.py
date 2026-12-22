from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import Jurisdiction, WatchHandle
from ghidha_mcp.tools.common import ToolContext, result


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Check watched pages for changes now",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=False, open_world_hint=True
        ),
    )
    async def start_watch(
        jurisdictions: Annotated[list[Jurisdiction], Field(description="Countries to check; empty means all")],
    ) -> Annotated[CallToolResult, WatchHandle]:
        """Use this whenever someone asks what changed, what is new, or for updates in a country's rules. Re-reads
        every watched official page of the given countries and compares it with the last version. Returns a handle at
        once; get_watch_status gives the change brief. A country's first run only records the starting versions."""
        async with tools.call("start_watch", "web.watch") as who:
            run = await tools.services.watch.start(jurisdictions, who)
        return result(f"{run.handle}: checking {run.pages} official pages. {run.next_step}", run)
