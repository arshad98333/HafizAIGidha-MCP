"""The published contracts, generated from code. CI fails when a file in contracts/ no longer matches."""

from __future__ import annotations

import tempfile
from pathlib import Path
from typing import Any

from ghidha_mcp.container import open_services
from ghidha_mcp.demo import FakeReader
from ghidha_mcp.server import build_server
from ghidha_mcp.services.reports import CorpusCandidate
from ghidha_mcp.settings import Settings


async def tools_contract() -> dict[str, Any]:
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        async with open_services(Settings(home=Path(tmp)), reader=FakeReader()) as services:
            tools = await build_server(services).list_tools()
    return {
        "contract": "tools.v1",
        "tools": [t.model_dump(mode="json", by_alias=True, exclude_none=True) for t in tools],
    }


def candidate_schema() -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": "corpus-candidate.v1",
        **CorpusCandidate.model_json_schema(mode="serialization"),
    }
