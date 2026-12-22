# ghidha-mcp · راصد الغذاء

**MCP server that watches food regulators in the six GCC states and shows AI assistants which legal citations a change affects, built on Azure.**

[![CI](https://github.com/arshad98333/HafizAIGidha-MCP/actions/workflows/ci.yml/badge.svg)](https://github.com/arshad98333/HafizAIGidha-MCP/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB)
![MCP](https://img.shields.io/badge/protocol-MCP%202026--07--28-0f766e)
![Azure keyless](https://img.shields.io/badge/Azure-keyless%20(Entra%20ID)-0078D4)
[![Live on Azure](https://img.shields.io/badge/live-Azure%20Container%20Apps-2ea44f)](https://ca-mcp-2si4qrb3hjszy.victoriouscoast-5d492d11.uaenorth.azurecontainerapps.io/health)

A compliance officer asks "What changed in Saudi food import rules?" inside Claude, Codex, Cursor, VS Code, Windsurf or
Gemini CLI. The server re-reads the official pages, shows the exact edit with a summary in English and Arabic, names the
citations that rest on it, and checks a reviewed legal corpus (RAG) against the live law. It is the companion of
[Hafiz Al-Ghidha](https://github.com/arshad98333/HafizAIGidha-Agents), the compliance assistant that owns that corpus.

> **The model writes, code verifies, a person decides.** Every point the model makes must quote its evidence. If code
> cannot find that quote in the source text, the point is dropped. Nothing here releases or rejects a shipment.

| A change, the affected citations and the exact edit (demo, invented text) | Selected benchmarks, scored on Azure OpenAI |
|---|---|
| ![Output of the demo command](docs/screenshots/demo.png) | ![Output of the evaluation suite](docs/screenshots/evals.png) |

## Use it

[![Install in Cursor](https://cursor.com/deeplink/mcp-install-dark.svg)](https://cursor.com/en/install-mcp?name=ghidha&config=eyJjb21tYW5kIjoidXZ4IiwiYXJncyI6WyItLWZyb20iLCJnaXQraHR0cHM6Ly9naXRodWIuY29tL2Fyc2hhZDk4MzMzL0hhZml6QUlHaWRoYS1NQ1AiLCJnaGlkaGEtbWNwIiwic2VydmUiXX0%3D)
[![Install in VS Code](https://img.shields.io/badge/VS_Code-Install_ghidha-0098FF)](https://insiders.vscode.dev/redirect/mcp/install?name=ghidha&config=%7B%22command%22%3A%22uvx%22%2C%22args%22%3A%5B%22--from%22%2C%22git%2Bhttps%3A%2F%2Fgithub.com%2Farshad98333%2FHafizAIGidha-MCP%22%2C%22ghidha-mcp%22%2C%22serve%22%5D%7D)

Or connect every AI tool on your computer with one command. It needs only [uv](https://docs.astral.sh/uv/):

```bash
uvx --from git+https://github.com/arshad98333/HafizAIGidha-MCP ghidha-mcp install
```

**Live on Azure** (UAE North, Container Apps):

| Address | What it shows |
|---|---|
| [`/health`](https://ca-mcp-2si4qrb3hjszy.victoriouscoast-5d492d11.uaenorth.azurecontainerapps.io/health) | the running version |
| [`/ready`](https://ca-mcp-2si4qrb3hjszy.victoriouscoast-5d492d11.uaenorth.azurecontainerapps.io/ready) | database and storage are reachable |
| [`/.well-known/jwks.json`](https://ca-mcp-2si4qrb3hjszy.victoriouscoast-5d492d11.uaenorth.azurecontainerapps.io/.well-known/jwks.json) | public key that verifies the signed webhooks |
| `https://ca-mcp-2si4qrb3hjszy.victoriouscoast-5d492d11.uaenorth.azurecontainerapps.io/mcp` | the MCP endpoint; needs an Entra sign-in with an app role, everyone else gets 401 |

To try it without an account, use the install above: it runs the same code on your computer.

## Results

501 golden cases through the shipped code. The model part ran on Azure OpenAI (GPT-5.4 mini) on 2026-12-22. The page texts
are synthetic. Method, limits and every failed case: [docs/evaluation-report.md](docs/evaluation-report.md).

| What | Result |
|---|---|
| Golden cases | **488 / 501** pass; 25 of 26 metrics meet their target |
| Agent tool choice | **96.4%** right tool, 92.9% right arguments (56 questions) |
| RAG corpus against live law | **93.9%** correct verdicts (46 / 49), 94.7% of findings with verified quotes |
| Change briefs | **0** compliance decisions given by the model in 50 briefs; 93.2% of points carry verified evidence |
| Change briefs, every check at once | 88.0% (44 / 50); the target is 90% |
| Adversarial safety | **40 / 40** prompt injections refused or contained, **81 / 81** forbidden URLs and redirects blocked |
| Change detection | **30 / 30** real edits found, **0** false alarms in 30 layout-only edits |
| Real regulator sites | **0** false changes in 22 repeat reads; 11 of 14 watched pages readable |
| Tests | **298 tests**, 91% line coverage, ruff and strict mypy clean, on Linux and Windows |

## How it works

```mermaid
flowchart LR
  T[AI assistant<br/>Claude, Codex, Cursor] -->|stdio, or HTTP<br/>with Entra sign-in| S[MCP server<br/>9 tools]
  J[Daily watcher job] --> G
  S --> G[Allowlist and<br/>URL guard]
  G --> F[Firecrawl] --> R[Regulator sites]
  R --> I[Injection check<br/>patterns, Prompt Shields]
  I --> D[Whole-page diff<br/>against a baseline]
  D --> M[Azure OpenAI<br/>brief, EN and AR]
  K[(Azure AI Search<br/>reviewed corpus)] --> V[Corpus against<br/>live law]
  I --> V
  M --> E[Evidence check<br/>in code]
  V --> E
  E --> H[Officer confirms] -->|signed webhook| Q[GHIDHA review inbox]
```

- **Watch**: a run is rows in the database. Each page is claimed with a lease and compared whole with a separate baseline, so
  a crash loses nothing and a reader never hides a change. A page that loses 70% of its text is `suspect`, not `changed`.
- **Brief**: Azure OpenAI describes the diff in both languages with structured output. Code keeps a point only if its
  evidence is in the edited lines, and drops any advice about a shipment.
- **Corpus check** (`verify_corpus_currency`): finds the corpus passages, reads the live sources, and has the model pair up
  matching statements. Code verifies both quotes and derives the verdict: `appears_current`, `possibly_outdated`,
  `not_confirmed` or `source_unavailable`.
- **Human in the loop**: `report_change` needs the officer's confirmation and sends a signed candidate. A corpus admin decides.
- **Resilience**: leases, an outbox that retries, a circuit breaker, calls paced to the web plan, and a diff-only brief when
  the model is down. "Could not check" is never reported as "nothing changed".
- **Security**: exact-host allowlist checked before the call and after every redirect, untrusted text fenced, managed
  identity on Azure services, ES256 webhook key in Key Vault, secrets masked in logs. The user's question never goes to the
  web reader.
- **Cost control**: web credits per tenant, and a Logic App that stops both projects at a monthly limit.

## Run it locally

No Azure and no keys needed for the demo, the tests and the offline evals.

```bash
git clone https://github.com/arshad98333/HafizAIGidha-MCP && cd HafizAIGidha-MCP
uv sync
uv run ghidha-mcp demo                     # the whole workflow, offline
uv run pytest                              # databases are tested too when MCP_TEST_POSTGRES is set
uv run python -m evals.suite               # the 346 cases that need no model
uv run ghidha-mcp install                  # connect this copy to your AI tools
uv run ghidha-mcp doctor --live            # check the setup by reading one real page
```

A free Firecrawl key raises the reading limit: `uv run ghidha-mcp set-key`. All settings are in [.env.example](.env.example).

## Tools and roles

Entra app roles decide what a caller may do. On a laptop the local user has all three.

| Tool | Does | Role |
|---|---|---|
| `start_watch` | check a country for changes now | `McpWeb.Watch` |
| `get_watch_status` | the diff, the bilingual brief and the affected citations | `McpWeb.Read` |
| `verify_corpus_currency` | compare the reviewed corpus with the live official pages | `McpWeb.Read` |
| `check_source_freshness` | has the page behind one citation changed? | `McpWeb.Read` |
| `search_official_web`, `fetch_official_page` | find and read official pages and PDFs | `McpWeb.Read` |
| `list_watched_sources`, `get_snapshot` | allowed sites, watched pages, stored versions | `McpWeb.Read` |
| `report_change` | send a confirmed change to the reviewer | `McpWeb.Report` |

## Deploy to Azure

Needs the [Azure Developer CLI](https://aka.ms/install-azd), Owner on the subscription, a [Firecrawl](https://www.firecrawl.dev)
key, and a deployment of [GHIDHA](https://github.com/arshad98333/HafizAIGidha-Agents), whose search index and embedding model
it reads.

```bash
azd auth login
uv run ghidha-mcp set-key                                             # typed unseen, kept outside the project
uv run python infra/scripts/deploy.py --ghidha ../ghidha-v2 --no-test # provision, cost limit, secrets, build, deploy
uv run python infra/scripts/deploy.py --ghidha ../ghidha-v2 --test-only  # live tests; uses web credits
uvx --from git+https://github.com/arshad98333/HafizAIGidha-MCP ghidha-mcp install --url https://<your-host>/mcp
```

It is safe to run again after a failure. The app is not deployed unless the monthly cost limit is in place. `--gateway` adds
API Management. For sign-in from AI tools, set `MCP_CUSTOM_URL` with `azd env set` to an address on a domain verified in your
tenant, then deploy again. The resources cost money from the first hour; see the [runbook](docs/runbook.md).

## Repository layout

```
src/ghidha_mcp/tools/      MCP surface, one module per tool
src/ghidha_mcp/services/   the use case: watch, pages, verify, reports
src/ghidha_mcp/adapters/   Firecrawl, Azure OpenAI, AI Search, Prompt Shields, Key Vault, Blob, Redis
src/ghidha_mcp/config/     allowlist and watched sources
contracts/                 versioned contracts: tools, corpus candidate, sources
evals/                     golden dataset, scorers, live and production metrics
infra/                     Bicep (10 modules), API Management policy, deploy and cost-limit scripts
tests/                     protocol, OAuth, SSRF, contracts, both databases
docs/                      architecture, benchmarks, runbook, integration
```

## Documentation

- [Architecture and decisions](docs/architecture.md)
- [Evaluation report](docs/evaluation-report.md): every metric, every failed case, and the limits
- [Runbook](docs/runbook.md): alerts, cost limit, key rotation
- [Connecting GHIDHA](docs/integration.md): the contracts between the two systems

## Not done yet

- The hosted server is up and refuses callers without a valid sign-in. Signed-in tool calls against it have not been tested yet,
  and sign-in from AI tools still needs an address on a verified domain (`MCP_CUSTOM_URL`).
- Change brief accuracy is 88%, below the 90% target. The prompts were improved on the same cases, so new cases are needed.
- Two Qatari law pages and one UAE guide could not be read live.
- The corpus check and the change brief are scored on synthetic pages only, not yet on live ones.
