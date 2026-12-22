from __future__ import annotations

import os
from collections.abc import AsyncIterator

import pytest

from ghidha_mcp.container import Services, open_services
from ghidha_mcp.demo import BEFORE, FakeReader
from ghidha_mcp.models import Principal
from ghidha_mcp.settings import Settings

URL = "https://www.sfda.gov.sa/en/regulations"
PG = os.environ.get("MCP_TEST_POSTGRES")  # user@host/database, trust auth


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [n for n in os.environ if n.startswith(("MCP_", "FIRECRAWL")) and not n.startswith("MCP_TEST_")]:
        monkeypatch.delenv(name)


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(home=tmp_path)


@pytest.fixture
def reader() -> FakeReader:
    return FakeReader({URL: BEFORE}, default=BEFORE.replace("Regulations", "Other law"))


@pytest.fixture
async def services(settings: Settings, reader: FakeReader) -> AsyncIterator[Services]:
    async with open_services(settings, reader=reader) as s:
        yield s


def person(tenant: str = "tenant-a", scopes: tuple[str, ...] = ("web.read", "web.watch", "web.report")) -> Principal:
    return Principal(tenant_id=tenant, user_id=f"user-{tenant}", client_id="client", scopes=frozenset(scopes))
