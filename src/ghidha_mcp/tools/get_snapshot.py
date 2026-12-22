from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import PageResult
from ghidha_mcp.services.pages import page_result
from ghidha_mcp.tools.common import ToolContext, result
from ghidha_mcp.tools.fetch_official_page import describe


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Read a stored page version",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def get_snapshot(
        web_key: Annotated[str, Field(max_length=80, description="WEB: key from another tool")],
        offset: Annotated[int, Field(ge=0, description="Start here; use next_offset to read on")] = 0,
    ) -> Annotated[CallToolResult, PageResult]:
        """Read a stored version of an official page by its WEB: key, exactly as it was fetched. Free: no web call."""
        async with tools.call("get_snapshot", "web.read") as who:
            page = page_result(await tools.services.pages.stored(who, web_key), offset)
        return result(describe(page), page)
