from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import httpx
import pytest

SPEC = importlib.util.spec_from_file_location("deploy", Path("infra/scripts/deploy.py"))
deploy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(deploy)

OWNER, CUSTOMERS = "54deff92-0000-4000-8000-000000000000", "ebca6e54-0000-4000-8000-000000000000"


def test_tenant_is_the_one_that_owns_the_subscription(monkeypatch) -> None:
    challenge = f'Bearer authorization_uri="https://login.windows.net/{OWNER}", error="invalid_token"'
    monkeypatch.setattr(httpx, "get", lambda *_a, **_k: httpx.Response(401, headers={"www-authenticate": challenge}))
    assert deploy.tenant_of("sub") == OWNER
    monkeypatch.setattr(httpx, "get", lambda *_a, **_k: httpx.Response(404))
    with pytest.raises(deploy.Failed, match="--tenant"):
        deploy.tenant_of("sub")


def test_ghidha_addresses_come_from_its_azd_environment(tmp_path) -> None:
    env = tmp_path / ".azure" / "dev"
    env.mkdir(parents=True)
    (tmp_path / ".azure" / "config.json").write_text(json.dumps({"defaultEnvironment": "dev"}))
    (env / ".env").write_text(
        'AZURE_SUBSCRIPTION_ID="s"\nAZURE_LOCATION="uaenorth"\nAZURE_RESOURCE_GROUP="rg"\n'
        'GHIDHA_SEARCH_ENDPOINT="https://srch-x.search.windows.net"\n'
        'GHIDHA_CONTENT_SAFETY_ENDPOINT="https://ais-x.cognitiveservices.azure.com/"\n'
        f'GHIDHA_SIGNIN_AUTHORITY="https://c.ciamlogin.com/{CUSTOMERS}/v2.0"\n'
        'GHIDHA_OWNER_EMAIL="owner@example.com"\n'
    )
    v = deploy.ghidha_settings(tmp_path)
    assert v["MCP_GHIDHA_SEARCH_NAME"] == "srch-x" and v["MCP_GHIDHA_AI_NAME"] == "ais-x"
    assert CUSTOMERS not in str(v)
    assert v["MCP_OWNER_EMAIL"] == "owner@example.com"  # alerts and the budget are only created with an address


def test_log_never_holds_a_key(tmp_path, capsys) -> None:
    deploy.Log(tmp_path / "logs" / "x.log")("key fc-abcdef1234567890")
    assert "567890" not in (tmp_path / "logs" / "x.log").read_text() + capsys.readouterr().out


class Search:
    """Just enough of Azure AI Search to fill an index."""

    def __init__(self, documents: int | None) -> None:
        self.docs = None if documents is None else {str(i): {} for i in range(documents)}
        self.puts: list[str] = []

    def __call__(self, r: httpx.Request) -> httpx.Response:
        body = json.loads(r.content)
        if r.method == "PUT":
            self.puts.append(r.url.path)
            if r.url.path.startswith("/indexes/"):
                self.docs = self.docs or {}
            return httpx.Response(201)
        if self.docs is None or r.url.path.startswith("/indexes/legal-corpus/"):
            return httpx.Response(404)
        if r.url.path.endswith("/docs/index"):
            self.docs |= {d["id"]: d for d in body["value"]}
            return httpx.Response(200, json={"value": [{"status": True} for _ in body["value"]]})
        return httpx.Response(200, json={"@odata.count": len(self.docs), "value": []})


@pytest.mark.parametrize(("existing", "filled"), [(None, True), (0, True), (110, False)])
async def test_index_is_filled_only_when_missing_or_empty(tmp_path, monkeypatch, existing, filled) -> None:
    from types import SimpleNamespace

    from ghidha_mcp.adapters import azure_ai, identity

    corpus = tmp_path / "corpus" / "v1"
    corpus.mkdir(parents=True)
    (tmp_path / "corpus" / "LATEST").write_text("v1\n")
    fields = [{"name": "id"}, {"name": "text", "synonymMaps": ["m"]}, {"name": "text_vector", "dimensions": 3}]
    (corpus / "index.json").write_text(json.dumps({"name": "legal-corpus-v1", "fields": fields}))
    (corpus / "synonyms.txt").write_text("a => b")
    (corpus / "chunks.jsonl").write_text(
        "\n".join(json.dumps({"id": f"n{i}", "text": f"t{i}", "json_paths": ["x"]}) for i in range(40)),
        encoding="utf-8",
    )
    search = Search(existing)
    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **k: real(transport=httpx.MockTransport(search), **k))

    async def token() -> str:
        return "t"

    async def create(input, **_):
        return SimpleNamespace(data=[SimpleNamespace(embedding=[1, 2, 3]) for _ in input])

    ai = SimpleNamespace(embeddings=SimpleNamespace(create=create))
    ai.with_options = lambda **_: ai
    monkeypatch.setattr(identity, "token_provider", lambda *_: token)
    monkeypatch.setattr(azure_ai, "openai_client", lambda *_: ai)
    names = {"MCP_GHIDHA_SEARCH_NAME": "s", "MCP_GHIDHA_AI_NAME": "a"}
    await deploy.ensure_index(lambda _: None, names, tmp_path, "00000000-0000-0000-0000-000000000000")
    assert bool(search.puts) is filled
    if filled:
        assert len(search.docs) == 40 and search.docs["n39"]["text_vector"] == [1, 2, 3]
        assert "json_paths" not in search.docs["n39"]


def fake_tools(tmp_path, monkeypatch, *names: str, signed_in: bool = True) -> tuple[list[str], list[str]]:
    """Tools that exist only in a standard folder, not on PATH."""
    folder = tmp_path / "standard"
    folder.mkdir()
    for name in names:
        tool = folder / (f"{name}.exe" if sys.platform == "win32" else name)
        tool.write_text("")
        tool.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setattr(deploy, "standard_folders", lambda: [folder])
    state, ran, lines = {"in": signed_in}, [], []

    def run(_log, *command, **_):
        ran.append(" ".join(command[:3]))
        if "login" in command:
            state["in"] = True
        return "token" if state["in"] else ""

    monkeypatch.setattr(deploy, "run", run)
    return ran, lines


def test_azd_is_found_when_the_terminal_does_not_know_it(tmp_path, monkeypatch) -> None:
    ran, lines = fake_tools(tmp_path, monkeypatch, "azd", "az")
    deploy.sign_in(lines.append, "t", need_azd=True)
    assert ran == ["azd auth token"] and "Found azd" in lines[0]
    assert deploy.shutil.which("azd")  # child processes and azure-identity find it too


def test_live_tests_work_with_az_alone_but_deploying_says_what_to_install(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("AZURE_CORE_LOGIN_EXPERIENCE_V2", "")
    ran, lines = fake_tools(tmp_path, monkeypatch, "az", signed_in=False)
    deploy.sign_in(lines.append, "t", need_azd=False)
    assert ran == ["az account get-access-token", "az login --tenant", "az account get-access-token"]
    with pytest.raises(deploy.Failed, match=r"winget install microsoft\.azd"):
        deploy.sign_in(lines.append, "t", need_azd=True)


def test_no_tool_stops_with_a_reason(monkeypatch) -> None:
    monkeypatch.setattr(deploy, "find_tools", lambda _: set())
    with pytest.raises(deploy.Failed, match="winget"):
        deploy.sign_in(lambda _: None, "t", need_azd=False)


def test_server_log_lines_go_to_the_file_and_not_the_screen(tmp_path, capsys) -> None:
    path = tmp_path / "logs" / "x.log"
    code = """print('{"time": "now", "message": "noise"}'); print("PASS  a check")"""
    deploy.run(deploy.Log(path), sys.executable, "-c", code)
    shown = capsys.readouterr().out.splitlines()
    assert "PASS  a check" in shown and not any(x.startswith('{"time"') for x in shown)
    assert "noise" in path.read_text(encoding="utf-8").splitlines()[-2]


@pytest.mark.parametrize(("errors", "calls", "ok"), [(1, 2, True), (5, 5, False)])
@pytest.mark.parametrize("reason", deploy.PASSING)
def test_errors_of_azure_that_pass_are_tried_again(monkeypatch, errors, calls, ok, reason) -> None:
    seen: list[tuple[str, ...]] = []

    def run(_, *command, **__) -> str:
        seen.append(command)
        if len(seen) <= errors:
            exc = deploy.Failed("azd provision failed")
            exc.output = f"{reason}: Cannot complete operation"
            raise exc
        return ""

    monkeypatch.setattr(deploy, "run", run)
    monkeypatch.setattr(deploy.time, "sleep", lambda _: None)
    if ok:
        deploy.provision(print, "dev")
    else:
        with pytest.raises(deploy.Failed, match="--database-size"):
            deploy.provision(print, "dev")
    assert len(seen) == calls


def test_other_provisioning_errors_stop_at_once(monkeypatch) -> None:
    calls = []

    def run(*command, **_) -> str:
        calls.append(command)
        raise deploy.Failed("AuthorizationFailed")

    monkeypatch.setattr(deploy, "run", run)
    with pytest.raises(deploy.Failed, match="AuthorizationFailed"):
        deploy.provision(print, "dev")
    assert len(calls) == 1
