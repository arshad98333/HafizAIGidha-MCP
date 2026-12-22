from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import PageResult
from ghidha_mcp.services.pages import page_result
from ghidha_mcp.tools.common import ToolContext, result


def describe(page: PageResult) -> str:
    more = f" Read on with get_snapshot(offset={page.next_offset})." if page.next_offset else ""
    return (
        f"{page.web_key} · {page.title or page.url} · Tier {page.tier} · {page.trust} · "
        f"fetched {page.fetched_at:%Y-%m-%d %H:%M} UTC.{more}\n{page.content}"
    )


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Read an official page",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True
        ),
    )
    async def fetch_official_page(
        url: Annotated[str, Field(max_length=2048, description="https URL on an allowlisted regulator site")],
    ) -> Annotated[CallToolResult, PageResult]:
        """Read one page or PDF from an official regulator website as clean text. Returns a WEB: key to cite.
        The text is live and unreviewed: say so whenever you use it. Sites off the allowlist are refused."""
        async with tools.call("fetch_official_page", "web.read") as who:
            page = page_result(await tools.services.pages.fetch(url, who))
        return result(describe(page), page)
