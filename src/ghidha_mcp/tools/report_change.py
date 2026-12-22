# No `from __future__ import annotations` here: the SDK evaluates the tool's annotations, and `confirm` is local.
from typing import Annotated

from mcp.server.mcpserver import AcceptedElicitation, Context, Elicit, ElicitationResult, MCPServer, Resolve
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, ToolAnnotations
from mcp_types.version import is_version_at_least
from pydantic import BaseModel, Field

from ghidha_mcp import telemetry
from ghidha_mcp.installer import shell_command
from ghidha_mcp.models import ReportResult
from ghidha_mcp.tools.common import ToolContext, result


class Confirmation(BaseModel):
    send: bool = Field(description="Send this change to GHIDHA for human review")


def register(mcp: MCPServer, tools: ToolContext) -> None:
    async def confirm(web_key: str, ctx: Context) -> Confirmation | Elicit[Confirmation]:
        """A person confirms on screen. The model cannot answer for them; services with the role skip it."""
        async with tools.call("report_change.confirm", "web.report") as who:
            page, change = await tools.services.reports.preview(web_key, who)
            if who.is_service:
                return Confirmation(send=True)
            asks = ctx.client_capabilities is not None and ctx.client_capabilities.elicitation is not None
            # Over stateless HTTP only 2026-07-28 clients can be asked a question.
            if tools.stateless and not (
                ctx.protocol_version and is_version_at_least(ctx.protocol_version, "2026-07-28")
            ):
                asks = False
            if not asks:
                how = (
                    "Use a client that supports MCP 2026-07-28 elicitation."
                    if tools.stateless
                    else f"Ask the user to run this in a terminal: {shell_command(f'report {page.snapshot.web_key}')}"
                )
                raise ToolError(f"This client cannot show a confirmation, so nothing was sent. {how}")
        n = len(change.source.citation_keys)
        return Elicit(
            f"Send this change to GHIDHA for review?\n{page.snapshot.url}\nIt affects {n} corpus "
            f"key{'' if n == 1 else 's'}. A Corpus.Admin decides whether it becomes citable law.",
            Confirmation,
        )

    @mcp.tool(
        title="Report a change to GHIDHA",
        annotations=ToolAnnotations(
            read_only_hint=False, destructive_hint=False, idempotent_hint=True, open_world_hint=False
        ),
    )
    async def report_change(
        web_key: Annotated[str, Field(max_length=80, description="new_web_key of a page whose status is 'changed'")],
        answer: Annotated[ElicitationResult[Confirmation], Resolve(confirm)],
    ) -> Annotated[CallToolResult, ReportResult]:
        """Send a detected change to GHIDHA as a corpus candidate for human review. The user is asked to confirm.
        This proposes a change to the legal corpus; it does not make one."""
        async with tools.call("report_change", "web.report") as who:
            if isinstance(answer, AcceptedElicitation) and answer.data.send:
                report = await tools.services.reports.report(web_key, who)
            else:
                telemetry.candidates_sent_total.add(1, {"result": "declined"})
                report = ReportResult(status="declined", web_key=web_key, detail="The user declined. Nothing was sent.")
        return result(f"{report.status}: {report.detail}", report)
