from __future__ import annotations

from typing import Annotated

from mcp.server.mcpserver import MCPServer
from mcp_types import CallToolResult, ToolAnnotations
from pydantic import Field

from ghidha_mcp.models import WatchStatus
from ghidha_mcp.tools.check_source_freshness import describe_change
from ghidha_mcp.tools.common import ToolContext, result


def describe_status(s: WatchStatus) -> str:
    counts = ", ".join(f"{n} {name}" for name, n in sorted(s.counts.items())) or "nothing finished yet"
    head = f"{s.handle}: {s.status}, {s.finished} of {s.total} pages checked ({counts}). {s.trust}"
    if s.status == "running":
        head += " Ask again in about 10 seconds."
    return "\n\n".join([head, *(describe_change(c) for c in s.changes)])


def register(mcp: MCPServer, tools: ToolContext) -> None:
    @mcp.tool(
        title="Get the change brief of a watch run",
        annotations=ToolAnnotations(
            read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def get_watch_status(
        handle: Annotated[str, Field(max_length=80, description="Handle returned by start_watch")],
    ) -> Annotated[CallToolResult, WatchStatus]:
        """Progress of a watch run and the change brief: for each changed page the diff, a bilingual summary,
        the corpus keys that rest on it, and the new WEB: key to pass to report_change."""
        async with tools.call("get_watch_status", "web.read") as who:
            status = await tools.services.watch.status(handle, who)
        return result(describe_status(status), status)
