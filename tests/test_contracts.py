from __future__ import annotations

import asyncio
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from mcp.client import Client
from mcp.client.stdio import StdioServerParameters

from ghidha_mcp.contracts import candidate_schema, tools_contract
from ghidha_mcp.demo import run_demo


def test_published_contracts_match_the_code() -> None:
    """If this fails on purpose: `uv run ghidha-mcp export-contracts`, and tell GHIDHA's owners."""
    assert json.loads(Path("contracts/tools.v1.json").read_text(encoding="utf-8")) == asyncio.run(tools_contract())
    assert json.loads(Path("contracts/corpus-candidate.v1.json").read_text(encoding="utf-8")) == candidate_schema()


def test_ghidha_sources_contract_is_the_shape_the_reader_accepts() -> None:
    from ghidha_mcp.adapters.ghidha import _Sources

    spec = yaml.safe_load(Path("contracts/ghidha-sources.v1.yaml").read_text(encoding="utf-8"))
    body = spec["paths"]["/v1/corpus/sources"]["get"]["responses"]["200"]["content"]["application/json"]
    _Sources.model_validate(body["example"])


async def test_demo_runs_offline() -> None:
    lines: list[str] = []
    await run_demo(lines.append)
    text = "\n".join(lines)
    assert "'changed': 1" in text and "4 °C" in text and "queued" in text


async def test_real_stdio_process_speaks_only_protocol_on_stdout(tmp_path) -> None:
    env = {**os.environ, "MCP_HOME": str(tmp_path), "MCP_FIRECRAWL_ENABLED": "false"}
    params = StdioServerParameters(command=sys.executable, args=["-m", "ghidha_mcp", "serve"], env=env)
    for mode in ("auto", "legacy"):
        async with Client(params, mode=mode) as client:
            assert len((await client.list_tools()).tools) == 9
            r = await client.call_tool("fetch_official_page", {"url": "https://www.sfda.gov.sa/en"})
            assert r.is_error and "switched off" in r.content[0].text


def test_http_server_refuses_to_be_public_without_sign_in(tmp_path) -> None:
    env = {**os.environ, "MCP_HOME": str(tmp_path), "MCP_HTTP_HOST": "0.0.0.0"}
    done = subprocess.run(
        [sys.executable, "-m", "ghidha_mcp", "serve", "--http"], env=env, capture_output=True, timeout=30
    )
    assert done.returncode == 2 and b"Refusing" in done.stderr


def test_no_keys_in_infrastructure() -> None:
    files = [
        p for root in ("infra", ".github", "src") for p in Path(root).rglob("*") if p.is_file() and p.suffix != ".pyc"
    ]
    if not any(p.suffix == ".bicep" for p in files):
        pytest.fail("infra is missing")
    for p in files:
        text = p.read_text(encoding="utf-8")
        for banned in (
            "listKeys(",
            "listCredentials(",
            "AccountKey=",
            "SharedAccessSignature",
            "adminUserEnabled: true",
            "client_secret=",
        ):
            assert banned not in text, f"{banned} in {p}"
    bicep = "\n".join(p.read_text(encoding="utf-8") for p in files if p.suffix == ".bicep")
    for required in (
        "allowSharedKeyAccess: false",
        "passwordAuth: 'Disabled'",
        "disableLocalAuth: true",
        "accessKeysAuthentication: 'Disabled'",
        "DisableLocalAuth: true",
    ):
        assert required in bicep, required


def test_no_real_key_in_the_repository_and_secret_files_stay_out_of_it() -> None:
    skip = {".venv", ".git", "deploy-logs", "dist", "__pycache__", ".azure"}
    real = re.compile(r"fc-[0-9a-f]{32}|AKIA[0-9A-Z]{16}|gh[pousr]_\w{30,}|BEGIN (?:EC |RSA )?PRIVATE KEY")
    for p in Path().rglob("*"):
        if p.is_file() and not skip & set(p.parts) and p.name != ".env" and p.suffix not in (".pyc", ".lock"):
            text = p.read_text(encoding="utf-8", errors="ignore")
            assert not real.search(text), f"a key in {p}"
            assert chr(0x2014) not in text, f"an em dash in {p}"
    for name in (".gitignore", ".dockerignore"):
        assert ".env" in Path(name).read_text().split(), f"{name} lets .env through"
