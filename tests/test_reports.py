from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import httpx
import jsonschema
import jwt
import pytest

from ghidha_mcp import repository
from ghidha_mcp.adapters.ghidha import GhidhaClient
from ghidha_mcp.adapters.keys import LocalSigner, b64u
from ghidha_mcp.container import open_services
from ghidha_mcp.demo import AFTER, BEFORE, FakeReader
from ghidha_mcp.errors import InvalidInput
from ghidha_mcp.models import Jurisdiction
from ghidha_mcp.settings import Settings
from tests.conftest import URL, person

WHO = person()
SNIPPET = Path("docs/integration.md").read_text(encoding="utf-8").split("```python")[1].split("```")[0]
CONTRACT = json.loads(Path("contracts/corpus-candidate.v1.json").read_text(encoding="utf-8"))


class Ghidha:
    """GHIDHA's side of the contract."""

    def __init__(self) -> None:
        self.status = 202
        self.requests: list[httpx.Request] = []
        self.sources = {
            "corpus_version": "x",
            "sources": [{"url": URL, "jurisdiction": "SA", "citation_keys": ["SA-PROFILE:new"]}],
        }

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET":
            return httpx.Response(200 if self.sources else 500, json=self.sources)
        self.requests.append(request)
        return httpx.Response(self.status)


@pytest.fixture
async def desk(tmp_path):
    ghidha = Ghidha()
    signer = LocalSigner(tmp_path / "key.pem")

    async def token() -> str:
        return "managed-identity-token"

    http = httpx.AsyncClient(transport=httpx.MockTransport(ghidha), base_url="https://ghidha.test")
    reader = FakeReader({URL: BEFORE}, default=BEFORE)
    async with open_services(Settings(home=tmp_path), reader=reader, ghidha=GhidhaClient(http, token, signer)) as s:
        yield s, reader, ghidha, signer


async def watch_with_change(s, reader, *, auto: bool) -> str:
    for text in (BEFORE, AFTER):
        reader.pages[URL] = text
        handle = (await s.watch.start([Jurisdiction.SA], WHO, auto_report=auto)).handle
        await s.worker.drain()
    return next(c.new_web_key for c in (await s.watch.status(handle, WHO)).changes)


async def test_daily_job_sends_a_signed_candidate_that_matches_the_contract(desk) -> None:
    s, reader, ghidha, signer = desk
    await watch_with_change(s, reader, auto=True)
    assert len(ghidha.requests) == 1  # first_seen and unchanged pages are not reported
    request = ghidha.requests[0]
    body = json.loads(request.content)
    jsonschema.validate(body, CONTRACT)
    assert body["citation_keys"] == ["SA-PROFILE:new"] and "4 °C" in body["diff"]
    assert request.headers["authorization"] == "Bearer managed-identity-token"
    assert request.headers["idempotency-key"] == body["idempotency_key"]

    # Verified as GHIDHA would: public key only.
    key = jwt.PyJWK(await signer.jwk()).key
    header, _, signature = request.headers["x-ghidha-signature"].split(".")
    jwt.api_jws.decode(f"{header}.{b64u(request.content)}.{signature}", key, algorithms=["ES256"])
    with pytest.raises(jwt.InvalidSignatureError):
        jwt.api_jws.decode(f"{header}.{b64u(request.content + b' ')}.{signature}", key, algorithms=["ES256"])


async def test_candidate_waits_while_ghidha_is_down_and_keeps_its_key(desk, monkeypatch) -> None:
    s, reader, ghidha, _ = desk
    ghidha.status = 503
    key = await watch_with_change(s, reader, auto=False)
    first = await s.reports.report(key, WHO)
    assert first.status == "queued"
    await s.reports.deliver()
    assert len(ghidha.requests) == 1  # backing off
    ghidha.status = 202
    real_now = repository.now
    monkeypatch.setattr(repository, "now", lambda: real_now() + timedelta(minutes=5))
    assert await s.reports.deliver() == 1
    assert ghidha.requests[0].headers["idempotency-key"] == ghidha.requests[1].headers["idempotency-key"]
    assert (await s.reports.report(key, WHO)).status == "sent"
    assert len(ghidha.requests) == 2  # already delivered


@pytest.mark.parametrize(("status", "state"), [(409, "sent"), (422, "failed"), (403, "queued")])
async def test_delivery_outcomes(desk, status, state) -> None:
    s, reader, ghidha, _ = desk
    ghidha.status = status
    r = await s.reports.report(await watch_with_change(s, reader, auto=False), WHO)
    assert await s.repo.candidate_state(WHO.tenant_id, r.idempotency_key) == state


async def test_only_recorded_changes_can_be_reported(desk) -> None:
    s, _reader, ghidha, _ = desk
    page = await s.pages.fetch(URL, WHO)
    with pytest.raises(InvalidInput, match="No change is recorded"):
        await s.reports.report(page.snapshot.web_key, WHO)
    assert not ghidha.requests


async def test_tier_b_never_becomes_a_candidate(desk) -> None:
    s, *_ = desk
    page = await s.pages.fetch("https://www.ecolex.org/x", WHO)
    with pytest.raises(InvalidInput, match="Tier B"):
        await s.reports.report(page.snapshot.web_key, WHO)


async def test_change_found_by_a_freshness_check_can_be_reported(desk) -> None:
    s, reader, _ghidha, _ = desk
    await s.watch.freshness("SA-PROFILE:new", WHO)
    reader.pages[URL] = AFTER
    found = await s.watch.freshness("SA-PROFILE:new", WHO)
    assert (await s.reports.report(found.pages[0].new_web_key, WHO)).status == "sent"


async def test_packaged_sources_are_used_when_ghidha_cannot_answer(desk) -> None:
    s, _, ghidha, _ = desk
    ghidha.sources = None
    keys = {k for x in await s.watch.sources() for k in x.citation_keys}
    assert "SA-PROFILE:legal_framework#2" in keys


async def test_daily_job_reports_a_change_a_person_found_but_did_not_report(desk) -> None:
    s, reader, ghidha, _ = desk
    await watch_with_change(s, reader, auto=False)
    assert not ghidha.requests
    await s.watch.start([Jurisdiction.SA], WHO, auto_report=True)
    await s.worker.drain()
    assert not ghidha.requests  # the baseline has moved, so the page itself looks unchanged
    assert await s.reports.report_missed(WHO) == 1
    assert await s.reports.report_missed(WHO) == 0
    assert await s.reports.report_missed(person("tenant-b")) == 0
    assert len(ghidha.requests) == 1


async def test_the_verification_code_given_to_ghidha_works(desk, monkeypatch) -> None:
    """Runs the snippet in docs/integration.md against a real request."""
    s, reader, ghidha, signer = desk
    await watch_with_change(s, reader, auto=True)
    request = ghidha.requests[0]
    jwk = await signer.jwk()

    class Keys:
        def __init__(self, _url) -> None: ...
        def get_signing_key(self, kid):
            assert kid == jwk["kid"]
            return jwt.PyJWK(jwk)

    monkeypatch.setattr(jwt, "PyJWKClient", Keys)
    exec(SNIPPET, {"request": request, "body": request.content, "JWKS_URL": "x"})
    with pytest.raises(jwt.InvalidSignatureError):
        exec(SNIPPET, {"request": request, "body": b"{}", "JWKS_URL": "x"})
