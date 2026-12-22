"""What every tool shares: who is calling, may they, and turning known failures into tool errors."""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import CallToolResult, TextContent
from pydantic import BaseModel

from ghidha_mcp import telemetry
from ghidha_mcp.auth import require_scope
from ghidha_mcp.container import Services
from ghidha_mcp.errors import GhidhaError
from ghidha_mcp.models import Principal


@dataclass(frozen=True, slots=True)
class ToolContext:
    services: Services
    principal: Callable[[], Principal]
    stateless: bool = False

    @asynccontextmanager
    async def call(self, tool: str, scope: str) -> AsyncIterator[Principal]:
        outcome = "crash"
        try:
            who = self.principal()
            require_scope(who, scope)
            yield who
            outcome = "ok"
        except GhidhaError as exc:
            outcome = exc.code
            raise ToolError(str(exc)) from exc
        except ToolError:
            outcome = "tool_error"
            raise
        finally:
            telemetry.tool_calls_total.add(1, {"tool": tool, "outcome": outcome})


def result(text: str, data: BaseModel) -> CallToolResult:
    """Structured data for clients that read it, and text that is enough on its own for those that do not."""
    return CallToolResult(
        content=[TextContent(type="text", text=text)], structured_content=data.model_dump(mode="json")
    )
