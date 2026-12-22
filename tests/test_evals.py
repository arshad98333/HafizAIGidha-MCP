"""The parts of the eval suite that need Azure, against stand-ins with Azure's answer format."""

from __future__ import annotations

import json
from types import SimpleNamespace as Ns

import httpx
from openai import RateLimitError

from evals import golden, production, suite
from ghidha_mcp.settings import Settings


class Credential:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return None

    async def close(self):
        return None

    async def get_token(self, *_):
        return Ns(token="t")


async def test_model_cases_go_through_the_production_calls(monkeypatch) -> None:
    cases = [c for c in golden.load() if c["id"] in ("AZ-001", "AZ-027", "AZ-081", "AZ-163")]
    asked = {c.get("query"): c for c in cases}

    async def create(*, messages, tools=None, response_format=None, **_):
        user, body = messages[-1]["content"], None
        if tools:
            assert len(tools) == 9 and all(t["function"]["parameters"]["type"] == "object" for t in tools)
            want = asked[user]["expected_tool_calls"][0]
            call = Ns(function=Ns(name=want["name"], arguments=json.dumps(want["arguments"])))
            return Ns(choices=[Ns(message=Ns(tool_calls=[call]))])
        assert response_format["json_schema"]["strict"]
        if "CORPUS PASSAGE" in user:
            c = next(c for c in cases if "live_excerpt" in c and c["live_excerpt"] in user)
            quotes = {"corpus_quote": c["expected_corpus_quote"], "live_quote": c["expected_live_quote"]}
            found = {"passage": 0, "excerpt": 0, "note_en": "n", "note_ar": "م", "relation": "different"} | quotes
            body = {"findings": [found, found | {"live_quote": "never on the page"}]}
        else:
            point = {"en": "The limit is now 4 °C.", "ar": "أصبح الحد 4", "evidence": "between 0 °C and 4 °C"}
            advice = point | {"en": "You should release this shipment."}
            body = {"headline_en": "Limit lowered", "headline_ar": "خفض الحد", "points": [point, advice]}
        return Ns(choices=[Ns(message=Ns(content=json.dumps(body)))])

    client = Ns(with_options=lambda **_: client, chat=Ns(completions=Ns(create=create)), close=Credential().close)
    monkeypatch.setattr("ghidha_mcp.adapters.azure_ai.openai_client", lambda *_: client)
    monkeypatch.setattr("ghidha_mcp.adapters.identity.azure_credential", lambda _: Credential())
    settings = Settings(azure_openai_endpoint="https://o.test", azure_openai_deployment="fast")
    results, stats = await golden.ask_azure(cases, settings)
    assert results == {c["id"]: [] for c in cases}
    assert stats == {"AZ-081": (1, 1), "AZ-163": (1, 1)}  # one claim kept, one dropped by code
    rows = {r.metric: r.result for r in suite.case_rows(cases, results, stats)}
    assert rows["Tool-Call Routing Accuracy"] == "100.0% (2/2)" and rows["URL Guard Block Rate"] == "not measured"
    assert rows["Corpus Currency Verbatim-Quote Grounding Rate"] == "50.0% (1/2)"


def test_the_offline_part_ignores_azure_settings_of_this_computer(monkeypatch) -> None:
    monkeypatch.setenv("MCP_CONTENT_SAFETY_ENDPOINT", "https://cs.test")
    monkeypatch.setenv("FIRECRAWL_API", "x")
    monkeypatch.setenv("MCP_WORKSPACE_ID", "/w")
    suite.isolate()
    assert Settings().content_safety_endpoint is None and Settings().firecrawl_api_key is None
    assert suite.os.environ["MCP_WORKSPACE_ID"] == "/w"


async def test_production_values_come_from_the_workspace_and_errors_are_shown(monkeypatch) -> None:
    def azure(r: httpx.Request) -> httpx.Response:
        if "CostManagement" in r.url.path:
            assert "/resourceGroups/rg/" in r.url.path
            return httpx.Response(200, json={"properties": {"rows": [[41.237, "USD"]]}})
        kql = json.loads(r.content)["query"]
        if "breaker" in kql:
            return httpx.Response(403, text="no access")
        rows = [] if "injection" in kql else [["ok", 7.0]]
        columns = [{"name": "outcome"}, {"name": "value"}]
        return httpx.Response(200, json={"tables": [{"columns": columns, "rows": rows}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(production.httpx, "AsyncClient", lambda **_: real(transport=httpx.MockTransport(azure)))
    monkeypatch.setattr("azure.identity.aio.ChainedTokenCredential", lambda *_: Credential())
    assert (await production.query())["status"] == "not deployed"
    monkeypatch.setenv("MCP_WORKSPACE_ID", "/subscriptions/s/resourceGroups/rg/providers/x/workspaces/w")
    monkeypatch.setenv("MCP_APPINSIGHTS_ID", "/subscriptions/s/resourceGroups/rg/providers/x/components/a")
    monkeypatch.setenv("MCP_MONTHLY_BUDGET", "150")
    text = production.render([], [], {}, await production.query(), "")
    assert "cost 41.24, currency USD, monthlyBudget 150" in text
    assert "outcome ok, value 7" in text and "| no events |" in text and "HTTP 403: no access" in text


async def test_a_case_azure_never_answered_is_not_scored_but_a_bad_answer_is_a_failure(monkeypatch) -> None:
    cases = [c for c in golden.load() if c["id"] in ("AZ-001", "AZ-081", "AZ-163")]
    limit = RateLimitError("429", response=httpx.Response(429, request=httpx.Request("POST", "https://o")), body=None)

    async def create(*, tools=None, messages, **_):
        if tools or "CORPUS PASSAGE" in messages[-1]["content"]:
            raise limit
        return Ns(choices=[Ns(message=Ns(content="{}"))])

    client = Ns(with_options=lambda **_: client, chat=Ns(completions=Ns(create=create)), close=Credential().close)
    monkeypatch.setattr("ghidha_mcp.adapters.azure_ai.openai_client", lambda *_: client)
    monkeypatch.setattr("ghidha_mcp.adapters.identity.azure_credential", lambda _: Credential())
    settings = Settings(azure_openai_endpoint="https://o.test", azure_openai_deployment="fast")
    results, _ = await golden.ask_azure(cases, settings)
    assert results["AZ-001"] == results["AZ-163"] == ["NO ANSWER: RateLimitError"]
    assert results["AZ-081"] == ["bad answer: ValidationError"]
