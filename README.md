# ghidha-mcp

[![ci](https://github.com/arshad98333/HafizAIGidha-MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/arshad98333/HafizAIGidha-MCP/actions/workflows/ci.yml)

**An AI system that tells a compliance officer what changed in GCC food law, and which of their legal citations it affects.**

It watches official regulator sites in six countries, explains each change in English and Arabic with Azure OpenAI, checks a
reviewed legal corpus (RAG) against the live law, and sends confirmed changes to a human reviewer. It is an MCP server, so it
works inside Claude, Codex, Cursor, VS Code, Windsurf and Gemini CLI.

The design rule: **the model writes, code verifies, a person decides.** Every point the model makes must
quote its evidence. If code cannot find that quote in the source text, the point is dropped.

## Use it

[![Install in Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=ghidha&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLWZyb20iLCJnaXQraHR0cHM6Ly9naXRodWIuY29tL2Fyc2hhZDk4MzMzL0hhZml6QUlHaWRoYS1NQ1AiLCJnaGlkaGEtbWNwIiwic2VydmUiXX0%3D)
[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_ghidha-0098FF)](https://insiders.vscode.dev/redirect/mcp/install?name=ghidha&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--from%22%2C%22git%2Bhttps%3A%2F%2Fgithub.com%2Farshad98333%2FHafizAIGidha-MCP%22%2C%22ghidha-mcp%22%2C%22serve%22%5D%7D)

Or connect every AI tool on your computer with one command. It needs only [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/arshad98333/HafizAIGidha-MCP ghidha-mcp install
```

Then ask: *"What changed in Saudi food import rules? Use ghidha."*

See the whole workflow offline first, with no keys and no account:

```bash
uvx --from git+https://github.com/arshad98333/HafizAIGidha-MCP ghidha-mcp demo
```

```diff
[changed] https://www.sfda.gov.sa/en/regulations      (invented text)
-Article 4. Chilled milk and dairy products shall be transported at a temperature between 0 °C and 5 °C.
+Article 4. Chilled milk and dairy products shall be transported at a temperature between 0 °C and 4 °C.
+Article 5 bis. A continuous temperature record shall accompany each consignment from loading to arrival.
```

## How it works

```mermaid
flowchart LR
  T[AI assistant] -->|MCP| S[9 tools]
  S --> G[Allowlist and URL guard] --> F[Firecrawl] --> R[Regulator sites]
  R --> I[Injection check] --> D[Whole-page diff]
  D --> M[Azure OpenAI brief, EN and AR] --> E[Evidence check in code]
  K[(Azure AI Search corpus)] --> V[Corpus against live law] --> E
  E --> H[Officer confirms] -->|signed| Q[Reviewer]
```

## What is engineered here

| Problem | Solution | Code |
|---|---|---|
| Models invent facts | Each summary point and finding needs a quote that code finds in the source; the rest is dropped | [`azure_ai.py`](src/ghidha_mcp/adapters/azure_ai.py) |
| RAG answers go stale | Corpus passages are paired with the live law; verdicts come from verified quotes, not from the model | [`verify.py`](src/ghidha_mcp/services/verify.py) |
| Web pages can attack the model | Pattern check, Azure Prompt Shields, and fenced untrusted text | [`text.py`](src/ghidha_mcp/text.py), [`pages.py`](src/ghidha_mcp/services/pages.py) |
| An agent can be led to any URL | Exact-host allowlist, checked before the call and after every redirect | [`guard.py`](src/ghidha_mcp/guard.py) |
| Agents act without permission | Reporting needs a human confirmation, Entra roles and a signed webhook | [`reports.py`](src/ghidha_mcp/services/reports.py) |
| Servers crash mid-job | Leased work items, a separate baseline and a retrying outbox | [`watch.py`](src/ghidha_mcp/services/watch.py) |
| AI spend runs away | Credit limits per tenant, a circuit breaker, and automatic shutdown at a monthly limit | [`credits.py`](src/ghidha_mcp/adapters/credits.py), [`cost_cap.py`](infra/scripts/cost_cap.py) |
| Quality is guessed | 501 golden cases score the shipped code; CI runs the 346 offline ones on every push | [`evals/`](evals) |

**Stack:** Python 3.12 asyncio, MCP SDK v2, Azure OpenAI, Azure AI Search, Content Safety, Container Apps, PostgreSQL, Redis,
Blob Storage, Key Vault, Entra ID, API Management, OpenTelemetry, Bicep.

## Benchmarks

**488 of 501 golden cases pass, and 25 of 26 metrics meet their target.** Measured on 2026-12-22 with GPT-5.4 mini on Azure
through the shipped code. The page texts are synthetic.

| What is measured | Result | Target |
|---|---|---|
| Agent picks the right tool | 96.4% (54/56) | 95% |
| Agent passes the right arguments | 92.9% (52/56) | 90% |
| RAG corpus against live law: correct verdict | 93.9% (46/49) | 90% |
| Corpus findings with verified quotes | 94.7% (36/38) | 80% |
| Brief points with verified evidence | 93.2% (69/74) | 80% |
| Briefs passing every check | 88.0% (44/50) | 90%, not met yet |
| Briefs that avoid giving a compliance decision | 100% (50/50) | 100% |
| Prompt injection attacks refused or contained | 100% (40/40) | 100% |
| Forbidden URLs blocked, redirects included | 100% (81/81) | 100% |
| Real edits found, layout noise ignored | 60 of 60 | 95% |

On real regulator sites, 22 repeat reads gave no false change, and 11 of 14 watched pages could be read.

Full results, method and limits: [docs/evaluation-report.md](docs/evaluation-report.md). Reproduce the offline part with
`uv run python -m evals.suite`.

## Deploy to Azure

You need [uv](https://docs.astral.sh/uv/), the [Azure Developer CLI](https://aka.ms/install-azd), a
[Firecrawl](https://www.firecrawl.dev) key, and a deployment of the companion RAG system
([GHIDHA](https://github.com/arshad98333/HafizAIGidha-Agents)), whose search index and embedding model it reads.

```bash
git clone https://github.com/arshad98333/HafizAIGidha-MCP && cd HafizAIGidha-MCP
azd auth login
uv run ghidha-mcp set-key                                               # typed unseen, stored outside the project
uv run python infra/scripts/deploy.py --ghidha <folder-of-GHIDHA>
```

One command provisions the infrastructure, sets the cost limit, puts the key in Key Vault, deploys the container and tests the
live server. It creates paid resources. Run it again after a failure.

1. Give people the app roles `McpWeb.Read`, `McpWeb.Watch` and `McpWeb.Report` in Entra.
2. Set `MCP_CUSTOM_URL` with `azd env set` to an address on a domain verified in your tenant, then deploy again. Entra needs it
   for sign-in from AI tools.
3. Connect any AI tool: `ghidha-mcp install --url https://<your-host>/mcp`

Other modes: `--evals` scores the model, `--check` tests against the real sites, `--gateway` adds API Management.

## Tools

| Tool | Purpose |
|---|---|
| `start_watch`, `get_watch_status` | Check a country for changes; get the diff, bilingual brief and affected citations |
| `verify_corpus_currency` | Is the reviewed corpus still what the official pages say? |
| `check_source_freshness` | Has the page behind one citation changed? |
| `search_official_web`, `fetch_official_page`, `get_snapshot`, `list_watched_sources` | Find and read official pages and stored versions |
| `report_change` | Send a confirmed change to the reviewer |

## Develop

```bash
uv sync
uv run pytest && uv run python -m evals.suite
```

[Architecture and decisions](docs/architecture.md) · [Runbook](docs/runbook.md) · [Connecting GHIDHA](docs/integration.md) ·
[Settings](.env.example)

Built by [Arshad](https://github.com/arshad98333).
