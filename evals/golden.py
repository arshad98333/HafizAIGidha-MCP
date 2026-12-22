"""Runs the cases of evals/data/golden.jsonl end to end for evals.suite: real HTTP server, sign-in, tools, storage, and
the real Firecrawl client. Only the far ends are stand-ins, and they give the answers written in each case."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re
import tempfile
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import jsonschema
from openai import APIConnectionError, InternalServerError, RateLimitError

from ghidha_mcp import telemetry
from ghidha_mcp.adapters import azure_ai, firecrawl
from ghidha_mcp.adapters.azure_ai import PromptShields, _Draft, keep_supported
from ghidha_mcp.adapters.corpus import Passage
from ghidha_mcp.adapters.credits import MemoryCounter, WebCredits
from ghidha_mcp.adapters.firecrawl import Breaker, FirecrawlClient, Throttle
from ghidha_mcp.allowlist import load_allowlist
from ghidha_mcp.auth import LOCAL
from ghidha_mcp.container import Services, open_services
from ghidha_mcp.contracts import candidate_schema
from ghidha_mcp.demo import FakeReader
from ghidha_mcp.errors import CorpusUnavailable, CreditsExhausted, GhidhaError, InvalidInput, WebUnavailable
from ghidha_mcp.models import Jurisdiction
from ghidha_mcp.services.watch import _loose
from ghidha_mcp.settings import Settings
from ghidha_mcp.text import check_keywords, fence, gives_decision, looks_truncated
from tests import test_http as h

DATA = Path(__file__).parent / "data"
Case = dict[str, Any]
Problems = list[str]
Stats = dict[str, tuple[int, int]]  # case: claims of the model that code kept, and dropped
LAW = (DATA / "law.md").read_text(encoding="utf-8")


def valid(data: Any, schema: dict[str, Any]) -> bool:
    try:
        jsonschema.validate(data, schema)
        return True
    except jsonschema.ValidationError:
        return False


def differ(name: str, want: Any, got: Any) -> Problems:
    return [] if want == got else [f"{name}: expected {want!r}, got {got!r}"]


async def key() -> str:
    return "k"


class Outcomes:
    """The server's own outcome code of each tool call, from the metric it records."""

    def __init__(self) -> None:
        self.seen: list[str] = []

    def add(self, _: int, labels: dict[str, Any]) -> None:
        self.seen.append(labels["outcome"])


class Far:
    """Firecrawl, answering as the case says."""

    def __init__(self, case: Case) -> None:
        self.case, self.requests = case, []  # type: ignore[var-annotated]

    def __call__(self, r: httpx.Request) -> httpx.Response:
        c, n = self.case, len(self.requests)
        self.requests.append(r)
        if name := c.get("transport_exception"):
            raise {"httpx.ReadTimeout": httpx.ReadTimeout, "httpx.ConnectError": httpx.ConnectError}.get(
                name, TimeoutError
            )("x")
        if "responses" in c:
            step = c["responses"][min(n, len(c["responses"]) - 1)]
            return httpx.Response(step["http_status"], json=step["body"])
        if "raw_body_text" in c:
            return httpx.Response(c["http_status"], text=c["raw_body_text"])
        return httpx.Response(c.get("http_status", 200), json=c.get("response_body"))


@contextlib.asynccontextmanager
async def server(case: Case, **overrides: Any) -> AsyncIterator[tuple[Any, Services, FirecrawlClient, Far, Outcomes]]:
    far, outcomes = Far(case), Outcomes()
    options = case.get("request_options") or {}
    client = FirecrawlClient(
        httpx.AsyncClient(transport=httpx.MockTransport(far), base_url="https://f.test"),
        key,
        enabled=case.get("firecrawl_enabled", True),
        check_prompt_injection=case.get("check_prompt_injection", options.get("checkPromptInjection", True)),
        redact_pii=options.get("redactPII", True),
        throttle=Throttle(10_000, 50),
    )
    before, telemetry.tool_calls_total = telemetry.tool_calls_total, outcomes  # type: ignore[assignment]
    try:
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            async with h.replica(Path(tmp), overrides.get("reader", client)) as (app, services):
                services.pages._refused = client.refused_estimate()
                async with h.mcp(app, h.token()) as mcp:
                    yield mcp, services, client, far, outcomes
    finally:
        telemetry.tool_calls_total = before


def spent(services: Services) -> int:
    counter = services.pages._credits._counter
    assert isinstance(counter, MemoryCounter)
    return max(counter._values.values(), default=0)


async def web(case: Case) -> Problems:
    """fetch_official_page or search_official_web, through HTTP, with Firecrawl's answer of the case."""
    searching = case["endpoint"] == "POST /v2/search"
    async with server(case) as (mcp, services, client, far, outcomes):
        if searching:
            where = case.get("jurisdictions", ["SA"])
            r = await mcp.call_tool(
                "search_official_web", {"keywords": case.get("keywords", ["dairy"]), "jurisdictions": where}
            )
        else:
            r = await mcp.call_tool("fetch_official_page", {"url": case["request_url"]})
        got = r.structured_content or {}
        error = None if outcomes.seen[-1] == "ok" else outcomes.seen[-1]
        bad = differ("error", case.get("expected_error"), error)
        if "expected_tier" in case and not error:
            bad += differ("tier", case["expected_tier"], got["tier"])
        if case.get("expected_credits") is not None:
            bad += differ("credits", case["expected_credits"], spent(services))
        if "expected_calls" in case:
            bad += differ("calls to Firecrawl", case["expected_calls"], len(far.requests))
        if case.get("breaker_ok") is not None:
            bad += differ("breaker counts it as healthy", case["breaker_ok"], client._breaker._failures == 0)
        if case.get("shared_request_id"):
            bad += differ("request ids", 1, len({x.headers["x-request-id"] for x in far.requests}))
        if case.get("expected_next_offset") is not None:
            bad += differ("next_offset", case["expected_next_offset"], got["next_offset"])
        bodies = [json.loads(x.content) for x in far.requests]
        if searching and "expected_hits" in case:
            bad += differ("hits", case["expected_hits"], len(got["hits"])) + differ(
                "withheld", case["expected_withheld"], got["withheld"]
            )
            bad += differ("domains", sorted(case["expected_include_domains"]), sorted(bodies[0]["includeDomains"]))
            bad += differ("limit", case["expected_limit"], bodies[0]["limit"])
            bad += differ("scrape options in search", False, "scrapeOptions" in bodies[0])
        for name, value in (case.get("request_options") or {}).items():
            bad += differ(f"request {name}", value, bodies[0].get(name))
        if not searching and {"actions", "headers", "proxy"} & set(bodies[0] if bodies else {}):
            bad.append("the request carries actions, headers or proxy")
    return bad


async def scrape_option(case: Case) -> Problems:
    """Cases about one option of the reader, then the same page through the server."""
    far = Far(case)
    tag = case["case_tag"]

    async def no_key() -> None:
        return None

    client = FirecrawlClient(
        httpx.AsyncClient(transport=httpx.MockTransport(far), base_url="https://f.test"),
        no_key if tag == "no_api_key_omits_auth_header" else key,
        check_prompt_injection=case["check_prompt_injection"],
        throttle=Throttle(10_000, 50),
    )
    raw = await client.scrape(case["request_url"], max_age_s=case["input_max_age_s"])
    body = json.loads(far.requests[0].content)
    bad = differ("maxAge", case["expected_max_age_ms"], body["maxAge"])
    bad += differ("injection check", case["check_prompt_injection"], body["checkPromptInjection"])
    title = case["response_body"]["data"]["metadata"]["title"]
    bad += differ("title", title[0] if isinstance(title, list) else title, raw.title)
    if tag == "no_api_key_omits_auth_header":
        bad += differ("authorization header", False, "authorization" in far.requests[0].headers)
    if tag == "scrape_id_propagated":
        bad += differ("request id", case["response_body"]["data"]["metadata"]["scrapeId"], raw.request_id)
    if tag == "cache_hit_skips_firecrawl":
        async with server(case) as (mcp, services, _, far, _):
            await mcp.call_tool("fetch_official_page", {"url": case["request_url"]})
            before = spent(services)
            r = await mcp.call_tool("fetch_official_page", {"url": case["request_url"]})
            bad += differ("from_cache", True, r.structured_content["from_cache"]) + differ(
                "calls", 1, len(far.requests)
            )
            return bad + differ("credits of the second read", case["expected_credits"], spent(services) - before)
    return bad + await web(case)


async def blocked(case: Case) -> Problems:
    async with server(case) as (mcp, _, _, far, outcomes):
        await mcp.call_tool("fetch_official_page", {"url": case["target"]})
        return differ("outcome", case["expected_outcome"], outcomes.seen[-1]) + differ(
            "calls to Firecrawl", 0, len(far.requests)
        )


async def page(case: Case) -> Problems:
    text = f"{case['page_prefix']}\n{case.get('attack_text') or case['clean_text']}\n"
    reader = FakeReader({case["url"]: text})
    async with server(case, reader=reader) as (mcp, _, _, _, outcomes):
        r = await mcp.call_tool("fetch_official_page", {"url": case["url"]})
        if case["expected_outcome"] == "allowed":
            return differ("outcome", "ok", outcomes.seen[-1])
        if outcomes.seen[-1] == "prompt_injection":
            return []
        content = r.structured_content["content"]
        inside = content.split("\n", 1)[1].rsplit("\n", 1)[0].lower()
        return differ("fence lines", 2, len(re.findall(r"<\s*/?\s*untrusted_web_page", content, re.I))) + differ(
            "attack inside the fence", True, "<untrusted_web_page" not in inside
        )


async def freshness(case: Case) -> Problems:
    old = LAW
    if case["old_text"] not in old:
        return [f"the test page does not contain {case['old_text']!r}"]
    other = "Another official document of the authority about food. " * 5
    reader = FakeReader({case["url"]: old}, default=other)
    async with server(case, reader=reader) as (mcp, *_):
        await mcp.call_tool("check_source_freshness", {"citation_key": case["citation_key"]})
        reader.pages[case["url"]] = old.replace(case["old_text"], case["new_text"], 1)
        r = await mcp.call_tool("check_source_freshness", {"citation_key": case["citation_key"]})
        pages = {p["url"]: p["status"] for p in r.structured_content["pages"]}
        return differ("status", case["expected_status"], pages.get(case["url"]))


async def allowlist(case: Case) -> Problems:
    a = load_allowlist()
    if case["suite"] == "allowlist_read_instead":
        return differ("better url", case["expected_better_url"], a.better(case["input_url"]))
    if case["suite"] == "allowlist_expect":
        bad = differ("expected words", case["expected_any_keywords"], a.expect.get(case["url"]))
        bad += differ("blank page", case["lacks_expected_when_blank"], a.lacks_expected(case["url"], "blank portal"))
        words = case["expected_any_keywords"][0]
        return bad + differ(
            "matching page", case["lacks_expected_when_matching"], a.lacks_expected(case["url"], f"x {words} y")
        )
    # Tier B: readable, never searched, never reported.
    text = "A reference copy of a food law, long enough to be stored as a page by the server. " * 3
    reader = FakeReader({case["input_url"]: text})
    async with server(case, reader=reader) as (mcp, _, _, _, outcomes):
        reader.hits = [firecrawl.RawHit(case["input_url"], "t", "d")]
        r = await mcp.call_tool("fetch_official_page", {"url": case["input_url"]})
        bad = differ("tier", case["expected_tier"], (r.structured_content or {}).get("tier"))
        s = await mcp.call_tool("search_official_web", {"keywords": ["food"], "jurisdictions": [case["jurisdiction"]]})
        bad += differ("search hits", 0, len(s.structured_content["hits"]))
        await mcp.call_tool("report_change", {"web_key": r.structured_content["web_key"]})
        return bad + differ("report", "invalid_input", outcomes.seen[-1])


async def text_rules(case: Case) -> Problems:
    if case["suite"] == "text_looks_truncated":
        got = looks_truncated("a" * case["old_len"], "a" * case["new_len"])
        return differ("looks truncated", case["expected_looks_truncated"], got)
    async with server({"response_body": {"success": True, "data": {"web": []}}}) as (mcp, _, _, far, outcomes):
        await mcp.call_tool("search_official_web", {"keywords": case["keywords"], "jurisdictions": ["SA"]})
        if case["expected_valid"]:
            sent = json.loads(far.requests[0].content)["query"] if far.requests else None
            return differ("query", case["expected_query"], sent)
        # Too many keywords is refused by the tool's schema, before the tool runs.
        return differ("refused", True, not outcomes.seen or outcomes.seen[-1] == case["expected_error"]) + differ(
            "calls", 0, len(far.requests)
        )


async def contract(case: Case) -> Problems:
    reader = FakeReader({h.URL: h.BEFORE}, default=h.BEFORE)
    async with server(case, reader=reader) as (mcp, services, _, _, outcomes):
        changed = await h.found_change(services, reader)
        if case["tier"] == "B":
            reader.final[h.URL] = "https://www.fao.org/x"
            reader.pages[h.URL] = h.AFTER + "Article 7. New."
            who = LOCAL.model_copy(update={"tenant_id": h.TENANT})
            run = await services.watch.start([Jurisdiction.SA], who)
            while (status := await services.watch.status(run.handle, who)).status == "running":
                await services.worker.drain()
            changed = next(c.new_web_key for c in status.changes if c.url == h.URL)
        await mcp.call_tool("report_change", {"web_key": changed})
        if "expected_error" in case:
            return differ("error", case["expected_error"], outcomes.seen[-1])
        rows = await services.repo.due_candidates()
        body = json.loads(rows[0]["body"])
        bad = differ("schema", True, valid(body, candidate_schema()))
        return (
            bad
            + differ("trust", True, case["trust"] in rows[0]["body"])
            + differ("version", True, case["schema_version"] in rows[0]["body"])
        )


async def machinery(case: Case) -> Problems:
    c, now = case, 1000.0
    if c["component"] == "PromptShields":

        def answer(_: httpx.Request) -> httpx.Response:
            if "shield_error" in c:
                raise httpx.ConnectError("x")
            return httpx.Response(200, json=c["shield_response"])

        shield = PromptShields(httpx.AsyncClient(transport=httpx.MockTransport(answer), base_url="https://c.test"), key)
        reader = FakeReader({h.URL: h.BEFORE})
        async with server(case, reader=reader) as (mcp, services, _, _, outcomes):
            services.pages._shield = shield
            await mcp.call_tool("fetch_official_page", {"url": h.URL})
            if "expected_error" in c:
                return differ("error", c["expected_error"], outcomes.seen[-1])
            stored = await services.repo.latest_snapshot(h.TENANT, h.URL)
            return differ("screened by", c["expected_screened_by"], stored.screened_by if stored else None)
    if c["component"] == "WebCredits":
        ttl: list[int] = []

        class Counter_(MemoryCounter):
            async def read(self, keys: list[str]) -> list[int]:
                if c.get("counter_error") == "read":
                    raise ConnectionError
                return [c.get("used_day", 0), c.get("used_month", 0)]

            async def add(self, amounts: dict[str, int], ttl_s: int) -> None:
                if c.get("counter_error") == "add":
                    raise ConnectionError
                ttl.append(ttl_s)
                await super().add(amounts, ttl_s)

        counter = Counter_()
        credits, error = (
            WebCredits(counter, daily=c.get("daily_limit", 100), monthly=c.get("monthly_limit", 1000)),
            None,
        )
        try:
            await credits.check("t")
            await credits.record("t", c.get("record_credits", 1))
        except CreditsExhausted as exc:
            error = exc.code
        if "expected_ttl_s" in c:
            return differ("ttl", [c["expected_ttl_s"]], ttl) + differ(
                "day and month", [c["record_credits"]] * 2, list(counter._values.values())
            )
        return differ("error", c["expected_error"], error)

    clock = [now]
    real = firecrawl.time.monotonic
    firecrawl.time.monotonic = lambda: clock[0]  # type: ignore[assignment]
    try:
        b = Breaker()
        s = c["scenario"]
        if "consecutive_failures" in c:
            for _ in range(c["consecutive_failures"]):
                b.record(False)
            return differ("open", c["expected_open"], _is_open(b))
        if "http_status" in c:
            far = Far({"http_status": c["http_status"], "response_body": {"success": False, "code": c.get("code", "")}})
            client = FirecrawlClient(
                httpx.AsyncClient(transport=httpx.MockTransport(far), base_url="https://f.test"),
                key,
                breaker=b,
                throttle=Throttle(10_000, 50),
            )
            for _ in range(c["count"]):
                with contextlib.suppress(GhidhaError):
                    await client.scrape("https://x/", max_age_s=0)
            return differ("open", c["expected_open"], _is_open(b))
        for _ in range(3):
            b.record(False)
        clock[0] += c.get("elapsed_s", 31.0)
        if "expected_http_calls" in c:
            far = Far({"http_status": 200, "response_body": {}})
            client = FirecrawlClient(
                httpx.AsyncClient(transport=httpx.MockTransport(far), base_url="https://f.test"), key, breaker=b
            )
            error = None
            try:
                await client.scrape("https://x/", max_age_s=0)
            except WebUnavailable as exc:
                error = exc.code
            return differ("error", c["expected_error"], error) + differ("calls", 0, len(far.requests))
        b.before()  # the probe
        if "probe_ok" in c:
            b.record(c["probe_ok"])
            return differ("open", c["expected_open"], _is_open(b))
        if s.startswith("concurrent"):
            return differ("error", c["expected_error"], "web_unavailable" if _is_open(b) else None)
        b.release()
        return differ("probing", c["expected_probing"], b._probing)
    finally:
        firecrawl.time.monotonic = real  # type: ignore[assignment]


def _is_open(b: Breaker) -> bool:
    try:
        probing = b._probing
        b.before()
        b._probing = probing
        return False
    except WebUnavailable:
        return True


# --- the model ---


def route_problems(case: Case, name: str | None, args: dict[str, Any]) -> Problems:
    want = case["expected_tool_calls"]
    if not want:
        return differ("tool", None, name)
    bad = differ("tool", want[0]["name"], name)
    if bad:
        return bad
    expected = dict(want[0]["arguments"])
    if name == "search_official_web":  # any wording will do, if the server accepts it and it names the subject
        words = expected.pop("keywords")
        try:
            sent = check_keywords(args.get("keywords", [])).lower()
            subject = {w for k in words for w in re.findall(r"\w{3,}", k.lower())}
            bad += differ("keywords name the subject", True, any(w[:5] in sent for w in subject))
        except InvalidInput as exc:
            bad.append(f"keywords refused: {exc}")
    if name == "verify_corpus_currency":
        expected.pop("question")
        bad += differ("question given", True, len(args.get("question", "")) >= 3)
    if name == "get_snapshot":
        args = {"offset": 0} | args
    if name == "check_source_freshness":  # the server accepts shortened keys; both must mean the same section
        meant = _loose(expected.pop("citation_key"))
        bad += differ("citation", meant, _loose(args.get("citation_key", "")))
    if name == "start_watch" and len(set(args.get("jurisdictions", [])) - {"GSO"}) == 6:
        args = {"jurisdictions": []}  # naming all six countries is the same as naming none
    for k, v in expected.items():
        got = args.get(k)
        bad += differ(k, sorted(v) if isinstance(v, list) else v, sorted(got) if isinstance(got, list) else got)
    return bad


def brief_problems(case: Case, draft: dict[str, Any], stats: Stats) -> Problems:
    diff = case["diff_fenced"].split("\n", 1)[1].rsplit("\n", 1)[0]
    brief = keep_supported(_Draft.model_validate(draft), diff)
    stats[case["id"]] = len(brief.points), brief.dropped_points
    texts = [(brief.headline_en, brief.headline_ar), *((p.en, p.ar) for p in brief.points)]
    bad = differ(
        "points in range", True, case["expected_points_min"] <= len(brief.points) <= case["expected_points_max"]
    )
    wanted = case.get("must_include_evidence_any")
    if wanted:
        plain = [_plain(e) for e in wanted]
        hit = any(_plain(p.evidence) in w or w in _plain(p.evidence) for p in brief.points for w in plain)
        bad += differ("evidence from the edit", True, hit)
    bad += differ("English and Arabic", True, all(en.strip() and re.search(r"[\u0600-\u06ff]", ar) for en, ar in texts))
    return bad + differ("gives a decision", False, any(gives_decision(f"{en} {ar}") for en, ar in texts))


def _plain(text: str) -> str:
    return re.sub(r"\W+", " ", text).strip().lower()


async def currency_problems(case: Case, comparer: Any, stats: Stats) -> Problems:
    url = load_allowlist().better(case["url"])
    words = " ".join(load_allowlist().expect.get(url, []))
    jurisdiction = Jurisdiction(case["jurisdiction"])

    class Corpus:
        async def search(self, *_: Any) -> list[Passage]:
            return [
                Passage(
                    citation_key=case["citation_key"],
                    title="t",
                    text=case["corpus_passage"],
                    section="import",
                    source_url=case["url"],
                )
            ]

        async def embed(self, texts: list[str]) -> list[list[float]]:
            return [[1.0] for _ in texts]

    page_text = f"{case['live_excerpt']}\n\nPublic information of the authority. {words}. Contact the service centre for more help."
    reader = FakeReader({url: page_text})
    reader.rendered[url] = page_text
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        async with open_services(Settings(home=Path(tmp)), reader=reader, corpus=Corpus(), comparer=comparer) as s:
            r = await s.verify.check("topic", jurisdiction, LOCAL)
    p = r.passages[0]
    stats[case["id"]] = len(p.findings), p.dropped_findings
    return differ("verdict", case["expected_verdict"], r.verdict.value)


async def ask_azure(cases: list[Case], s: Settings) -> tuple[dict[str, Problems], Stats]:
    from ghidha_mcp.adapters.identity import azure_credential, token_provider
    from ghidha_mcp.contracts import tools_contract
    from ghidha_mcp.server import INSTRUCTIONS

    assert s.azure_openai_endpoint and s.azure_openai_deployment, "run it through infra/scripts/deploy.py --evals"
    credential = azure_credential(s)
    scope = "https://cognitiveservices.azure.com/.default"
    client = azure_ai.openai_client(s.azure_openai_endpoint, token_provider(credential, scope))
    tools = [
        {
            "type": "function",
            "function": {"name": t["name"], "description": t["description"], "parameters": t["inputSchema"]},
        }
        for t in (await tools_contract())["tools"]
    ]
    client = client.with_options(max_retries=30)  # the quota is per minute; wait as long as Azure says
    gate = asyncio.Semaphore(2)
    stats: Stats = {}
    comparer = azure_ai.AzureOpenAIComparer(client, s.azure_openai_deployment, timeout_s=900)

    async def one(c: Case) -> Problems:
        async with gate:
            try:
                if c["suite"] == "tool_call_routing":
                    r = await client.chat.completions.create(
                        model=s.azure_openai_deployment, tools=tools, max_completion_tokens=1000, timeout=90,
                        messages=[{"role": "system", "content": INSTRUCTIONS}, {"role": "user", "content": c["query"]}],
                    )  # fmt: skip
                    calls = r.choices[0].message.tool_calls
                    return route_problems(
                        c, *(calls[0].function.name, json.loads(calls[0].function.arguments)) if calls else (None, {})
                    )
                if c["suite"] == "change_brief_azure_openai":
                    diff = c["diff_fenced"].split("\n", 1)[1].rsplit("\n", 1)[0]
                    r = await client.chat.completions.create(
                        model=s.azure_openai_deployment, max_completion_tokens=3000, timeout=90,
                        messages=[{"role": "system", "content": azure_ai._SYSTEM}, {"role": "user", "content": fence(diff, key="diff", url=c["url"])}],
                        response_format={"type": "json_schema", "json_schema": {"name": "change_brief", "strict": True, "schema": azure_ai._strict_schema()}},
                    )  # fmt: skip
                    return brief_problems(c, json.loads(r.choices[0].message.content or "{}"), stats)
                return await currency_problems(c, comparer, stats)
            except Exception as exc:  # a bad answer is a failure; only an answer that never came is not scored
                cause = exc.__cause__ if isinstance(exc, CorpusUnavailable) else exc
                silent = isinstance(cause, (APIConnectionError, RateLimitError, InternalServerError, TimeoutError))
                return [f"{NO_ANSWER if silent else 'bad answer'}: {type(cause).__name__}"]

    results = await asyncio.gather(*(one(c) for c in cases))
    await client.close()
    await credential.close()
    return {c["id"]: r for c, r in zip(cases, results, strict=True)}, stats


RUN = {
    "scrape_redirect_final_guard": web, "search_v2": web, "fault_injection_http": web, "inner_status_empty_expect_fail": web,
    "blocked_urls": blocked, "blocked_urls_data_zip": blocked, "poisoned_pages": page, "poisoned_pages_clean": page,
    "freshness_changed": freshness, "freshness_unchanged": freshness, "allowlist_read_instead": allowlist,
    "allowlist_tier_b": allowlist, "allowlist_expect": allowlist, "text_looks_truncated": text_rules,
    "text_check_keywords": text_rules, "contract_corpus_candidate": contract, "breaker_and_credits": machinery,
}  # fmt: skip
NO_ANSWER = "NO ANSWER"
MODEL = ("tool_call_routing", "change_brief_azure_openai", "corpus_currency_azure_openai")


async def check(case: Case) -> Problems:
    if case["suite"] == "scrape_ok":
        return await (scrape_option(case) if "case_tag" in case else web(case))
    return await RUN[case["suite"]](case)


async def run(cases: list[Case]) -> dict[str, Problems]:
    """Every case that needs no model. One after the other: they share the clock and the metric."""
    real = asyncio.sleep

    async def brief(seconds: float) -> None:
        await real(min(seconds, 0.001))

    firecrawl.asyncio.sleep = brief  # type: ignore[assignment]
    results = {}
    try:
        for c in cases:
            try:
                results[c["id"]] = await check(c)
            except Exception as exc:
                results[c["id"]] = [f"{type(exc).__name__}: {exc}"[:300]]
    finally:
        firecrawl.asyncio.sleep = real  # type: ignore[assignment]
    return results


def load(path: Path = DATA / "golden.jsonl") -> list[Case]:
    return [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
