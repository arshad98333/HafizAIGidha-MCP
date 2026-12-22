"""What in-memory tests cannot see: HTTP middleware, OAuth, and several replicas."""

from __future__ import annotations

import asyncio
import contextlib
import json
import time

import httpx
import httpx2
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client
from mcp_types import ElicitResult

from ghidha_mcp.container import open_services
from ghidha_mcp.demo import AFTER, BEFORE, FakeReader
from ghidha_mcp.server import http_app
from ghidha_mcp.settings import Settings
from tests.conftest import URL

TENANT, APP = "11111111-1111-1111-1111-111111111111", "22222222-2222-2222-2222-222222222222"
HOST = "mcp.test"
ROLES = {"web.read": "McpWeb.Read", "web.watch": "McpWeb.Watch", "web.report": "McpWeb.Report"}
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
OTHER = rsa.generate_private_key(public_exponent=65537, key_size=2048)


def token(*, key=KEY, alg="RS256", roles=("web.read", "web.watch", "web.report"), scp=None, **over) -> str:
    claims = {
        "iss": f"https://login.microsoftonline.com/{TENANT}/v2.0", "aud": APP, "tid": TENANT, "oid": "user-1",
        "azp": "client-1", "iat": int(time.time()), "exp": int(time.time()) + 600, "roles": [ROLES[r] for r in roles],
    }  # fmt: skip
    if scp is not None:
        claims["scp"] = scp
    return jwt.encode({k: v for k, v in (claims | over).items() if v is not None}, key, alg, headers={"kid": "k1"})


def entra() -> httpx.AsyncClient:
    jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(KEY.public_key())) | {"kid": "k1"}
    return httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(200, json={"keys": [jwk]})))


@contextlib.asynccontextmanager
async def replica(home, reader, *, state_key: str | None = "s" * 40):
    s = Settings(
        home=home, entra_tenant_id=TENANT, entra_client_id=APP, public_url=f"https://{HOST}/mcp",
        allowed_hosts=HOST, allowed_origins="https://app.test",
    )  # fmt: skip
    async with open_services(s, reader=reader) as services:
        import dataclasses

        services = dataclasses.replace(services, request_state_keys=[state_key] if state_key else None)
        app = http_app(services, auth_http=entra())
        async with app.router.lifespan_context(app):
            yield app, services


@pytest.fixture
async def server(tmp_path):
    reader = FakeReader({URL: BEFORE}, default=BEFORE)
    ready, stop = asyncio.get_running_loop().create_future(), asyncio.Event()

    async def live() -> None:  # one task enters and leaves the app's lifespan, as in a real server
        async with replica(tmp_path, reader) as (app, services):
            ready.set_result((app, services, reader))
            await stop.wait()

    task = asyncio.create_task(live())
    await asyncio.wait([ready, task], return_when=asyncio.FIRST_COMPLETED)
    yield ready.result() if ready.done() else await task
    stop.set()
    await task


def raw(app, **headers) -> httpx2.AsyncClient:
    return httpx2.AsyncClient(transport=httpx2.ASGITransport(app=app), base_url=f"https://{HOST}", headers=headers)


@contextlib.asynccontextmanager
async def mcp(app, bearer: str, **kw):
    async with (
        raw(app, authorization=f"Bearer {bearer}") as http,
        Client(streamable_http_client(f"https://{HOST}/mcp", http_client=http), **kw) as client,
    ):
        yield client


LIST = {"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}
ACCEPT = {"accept": "application/json, text/event-stream"}


async def test_no_token_is_401_and_says_where_to_sign_in(server) -> None:
    app, *_ = server
    async with raw(app, **ACCEPT) as http:
        r = await http.post("/mcp", json=LIST)
        assert r.status_code == 401
        challenge = r.headers["www-authenticate"]
        metadata = f"https://{HOST}/.well-known/oauth-protected-resource/mcp"
        assert metadata in challenge
        doc = (await http.get(metadata)).json()
    assert doc["resource"] == f"https://{HOST}/mcp"
    assert doc["authorization_servers"] == [f"https://login.microsoftonline.com/{TENANT}/v2.0"]
    assert f"api://{APP}/web.read" in doc["scopes_supported"]


@pytest.mark.parametrize(
    "bad",
    [
        token(aud="someone-else"), token(iss="https://login.microsoftonline.com/x/v2.0"), token(tid="other"),
        token(exp=int(time.time()) - 600), token(key=OTHER), token(oid=None), "garbage",
        jwt.encode({"aud": APP}, "x" * 32, "HS256", headers={"kid": "k1"}),
        jwt.encode({"aud": APP}, None, "none", headers={"kid": "k1"}),
    ],
)  # fmt: skip
async def test_rejects_wrong_audience_and_other_bad_tokens(server, bad) -> None:
    app, *_ = server
    async with raw(app, authorization=f"Bearer {bad}", **ACCEPT) as http:
        assert (await http.post("/mcp", json=LIST)).status_code == 401


async def test_token_without_read_permission_is_403(server) -> None:
    app, *_ = server
    async with raw(app, authorization=f"Bearer {token(roles=())}", **ACCEPT) as http:
        assert (await http.post("/mcp", json=LIST)).status_code == 403


async def test_wrong_host_is_421_and_wrong_origin_is_403(server) -> None:
    app, *_ = server
    auth = {"authorization": f"Bearer {token()}", **ACCEPT}
    async with raw(app, **auth) as http:
        assert (await http.post("/mcp", json=LIST, headers={"host": "evil.test"})).status_code == 421
        assert (await http.post("/mcp", json=LIST, headers={"origin": "https://evil.test"})).status_code == 403


async def test_health_ready_and_signing_key_are_public(server) -> None:
    app, services, _ = server
    async with raw(app) as http:
        assert (await http.get("/health")).status_code == 200
        assert (await http.get("/ready", headers={"host": "10.0.0.7:8000"})).status_code == 200  # probes use the IP
        key = (await http.get("/.well-known/jwks.json")).json()["keys"][0]
    assert key == await services.signer.jwk() and "d" not in key


@pytest.mark.parametrize("mode", ["auto", "legacy"])
async def test_both_protocol_generations_work(server, mode) -> None:
    app, *_ = server
    async with mcp(app, token(), mode=mode) as client:
        assert len((await client.list_tools()).tools) == 9
        r = await client.call_tool("fetch_official_page", {"url": URL})
        assert not r.is_error and r.structured_content["web_key"]


async def test_scopes_are_checked_per_tool(server) -> None:
    app, *_ = server
    async with mcp(app, token(roles=("web.read",))) as client:
        r = await client.call_tool("start_watch", {"jurisdictions": ["SA"]})
        assert r.is_error and "web.watch" in r.content[0].text


async def test_a_person_needs_both_the_consented_scope_and_the_role(server) -> None:
    app, *_ = server
    for roles, scp in ((("web.read",), "web.read web.watch"), (("web.read", "web.watch"), "web.read")):
        async with mcp(app, token(roles=roles, scp=scp)) as client:
            assert (await client.call_tool("start_watch", {"jurisdictions": ["SA"]})).is_error


async def test_tenant_from_token_only(server) -> None:
    app, services, _ = server
    async with mcp(app, token()) as client:
        key = (await client.call_tool("fetch_official_page", {"url": URL})).structured_content["web_key"]
    snapshot = await services.repo.snapshot(TENANT, key)
    assert (snapshot.tenant_id, snapshot.user_id, snapshot.client_id) == (TENANT, "user-1", "client-1")


async def found_change(services, reader) -> str:
    from ghidha_mcp.models import Jurisdiction, Principal

    who = Principal(tenant_id=TENANT, user_id="w", client_id="w", scopes=frozenset())
    for text in (BEFORE, AFTER):
        reader.pages[URL] = text
        handle = (await services.watch.start([Jurisdiction.SA], who)).handle
        while (status := await services.watch.status(handle, who)).status == "running":
            await services.worker.drain()
    return next(c.new_web_key for c in status.changes)


class RoundRobin:
    """Two replicas behind one address; every request goes to the next one."""

    def __init__(self, *apps) -> None:
        self.apps, self.n, self.served = apps, 0, []

    async def __call__(self, scope, receive, send) -> None:
        self.n += 1
        self.served.append(self.n % len(self.apps))
        await self.apps[self.n % len(self.apps)](scope, receive, send)


@pytest.mark.parametrize("shared", [True, False])
async def test_confirmation_survives_a_change_of_replica_only_with_shared_keys(tmp_path, shared) -> None:
    reader = FakeReader({URL: BEFORE}, default=BEFORE)

    async def yes(_ctx, _params):
        return ElicitResult(action="accept", content={"send": True})

    second = "s" * 40 if shared else "t" * 40
    async with replica(tmp_path, reader) as (a, services), replica(tmp_path, reader, state_key=second) as (b, _):
        key = await found_change(services, reader)
        lb = RoundRobin(a, b)
        person = token(scp="web.read web.watch web.report")
        async with mcp(lb, person, elicitation_callback=yes) as client:
            if shared:
                r = await client.call_tool("report_change", {"web_key": key})
                assert r.structured_content["status"] == "queued" and set(lb.served) == {0, 1}
            else:
                with pytest.raises(Exception, match="requestState"):
                    await client.call_tool("report_change", {"web_key": key})


async def test_service_with_the_role_reports_without_a_question(server) -> None:
    app, services, reader = server
    key = await found_change(services, reader)
    async with mcp(app, token()) as client:
        r = await client.call_tool("report_change", {"web_key": key})
        assert r.structured_content["status"] == "queued"


async def test_person_on_a_legacy_client_is_not_reported_silently(server) -> None:
    app, services, reader = server
    key = await found_change(services, reader)

    async def yes(_ctx, _params):
        return ElicitResult(action="accept", content={"send": True})

    async with mcp(app, token(scp="web.read web.report"), mode="legacy", elicitation_callback=yes) as client:
        r = await client.call_tool("report_change", {"web_key": key})
        assert r.is_error and "cannot show a confirmation" in r.content[0].text


async def test_oversized_body_is_refused(server) -> None:
    app, *_ = server
    async with raw(app, authorization=f"Bearer {token()}", **ACCEPT) as http:
        assert (await http.post("/mcp", content=b"x" * 300_000)).status_code == 413
