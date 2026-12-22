# ghidha-mcp

A regulatory change desk for GCC food law, as an MCP server. It answers one question for a compliance officer:
**"What changed on the official regulator websites, and which of our citations does it affect?"**

It works from Claude, Codex, Cursor, VS Code, Windsurf, Gemini CLI and any other MCP client.

## Install: one command

You need [uv](https://docs.astral.sh/uv/). It fetches Python 3.12 by itself.

```bash
uvx --from git+https://github.com/arshad98333/HafizAIGidha-MCP ghidha-mcp install
```

Working on the code? From a clone, run `uv run ghidha-mcp install` instead.

This finds the AI tools on your computer and connects each one. Your other servers and settings stay as they are, and a
backup is kept beside each file. Restart the tool and ask:

> What changed in Saudi food import rules? Use ghidha.

| Do this | `ghidha-mcp ...` |
|---|---|
| Connect only some tools | `install codex cursor` |
| Store your Firecrawl key | `set-key` |
| Check the setup, reading one real page | `doctor --live` |
| See the whole use case offline, with invented text | `demo` |
| Connect to a deployed server | `install --url https://<host>/mcp` |
| Print the entry for another MCP client | `install --print` |
| Remove it | `uninstall` |

## The use case

1. **Watch.** `start_watch` re-reads the watched pages of a country. A daily job does the same in Azure.
2. **Explain.** `get_watch_status` returns the change brief: the exact diff, a summary in English and Arabic written by
   Azure OpenAI, and the GHIDHA citation keys that rest on the page. Code removes any summary point whose evidence is
   not in the diff.
3. **Report.** The officer confirms, and `report_change` sends a signed candidate to GHIDHA, where a Corpus.Admin
   decides. If GHIDHA is down the candidate waits and is sent again.

**Is our corpus still the latest?** `verify_corpus_currency` finds the passages in GHIDHA's search index with GHIDHA's own
embedding model, reads the live source pages and newer official pages through Firecrawl, and has Azure OpenAI pair up
matching statements. Code keeps a pair only if both quotes exist, and derives the verdict: `appears_current`,
`possibly_outdated`, `not_confirmed` or `source_unavailable`.

The first run for a country records the starting versions, so changes appear from the second run on.

Everything returned is labelled `UNVERIFIED_WEB`. Nothing here decides about a shipment or writes to GHIDHA's corpus.

| Tool | Purpose | Permission |
|---|---|---|
| `search_official_web` | Find pages on official sites, by topic keywords | `web.read` |
| `fetch_official_page` | Read one page or PDF; returns a `WEB:` key | `web.read` |
| `check_source_freshness` | Has the page behind a citation changed? | `web.read` |
| `list_watched_sources` | Allowed sites and watched pages | `web.read` |
| `get_snapshot` | Read a stored version | `web.read` |
| `get_watch_status` | Progress and the change brief | `web.read` |
| `start_watch` | Check for changes now | `web.watch` |
| `verify_corpus_currency` | Compare what the reviewed corpus says on a topic with the live official pages | `web.read` |
| `report_change` | Send a change to GHIDHA, after confirmation | `web.report` |

## Local settings

Put these in `~/.ghidha-mcp/.env` or the environment. All are optional; see `.env.example` for the rest. Store the Firecrawl
key with `set-key`: it is typed unseen and saved outside the project folder. In Azure it lives in Key Vault.

| Setting | Effect |
|---|---|
| `MCP_FIRECRAWL_API_KEY` | Without it Firecrawl allows only a few calls. Use `set-key` |
| `MCP_AZURE_OPENAI_ENDPOINT`, `MCP_AZURE_OPENAI_DEPLOYMENT` | Bilingual brief. Signs in with `az login`; no key |
| `MCP_SEARCH_ENDPOINT`, `MCP_EMBEDDING_ENDPOINT` | GHIDHA's corpus and embedding model, for `verify_corpus_currency` |
| `MCP_FIRECRAWL_REQUESTS_PER_MINUTE`, `MCP_FIRECRAWL_AT_ONCE` | What your Firecrawl plan allows; 10 and 2 fit the Free plan |
| `MCP_AZURE_TENANT_ID` | When `az login` defaults to another tenant |
| `MCP_CONTENT_SAFETY_ENDPOINT` | Adds Azure Prompt Shields to the built-in injection check |
| `MCP_GHIDHA_API_URL`, `MCP_GHIDHA_API_AUDIENCE` | Where reports go. Without it they wait in a local queue |

## Deploy to Azure

```bash
uv run python infra/scripts/deploy.py --evals   # model scores only; no web credits, creates nothing
uv run python infra/scripts/deploy.py --check   # live test of the real sites; creates nothing
uv run python infra/scripts/deploy.py           # deploy, then test live
```

It reads the subscription, search index and embedding model of `../ghidha-v2` from its azd environment, provisions, sets the
monthly cost limit, stores the Firecrawl key in Key Vault, deploys, waits for the server and tests it. Run it again after a
failure. The live tests can use more than 1,500 web credits and take 10 to 15 minutes on the Firecrawl Free plan.

It creates its own resource group: Container App (one replica always on), daily watcher job, Azure OpenAI and Content Safety,
PostgreSQL, Blob Storage, Managed Redis, Container Registry, Key Vault, Application Insights and an Entra app registration.
It costs money from the first hour; [the runbook](docs/runbook.md) explains the cost limit. `--gateway` adds API Management. In GHIDHA's resource group it adds two role
assignments, to read the search index and to use the embedding model.

Then:

1. Assign the app roles `McpWeb.Read`, `McpWeb.Watch` and `McpWeb.Report` to Entra groups.
2. For sign-in from AI tools, set `MCP_CUSTOM_URL` to the MCP address on a domain verified in your tenant. Entra rejects
   the sign-in when the resource address and the scope do not match (AADSTS9010010). Services such as GHIDHA do not need this.
3. Connect GHIDHA: set `MCP_GHIDHA_URL`, `MCP_GHIDHA_AUDIENCE` and `MCP_GHIDHA_PRINCIPAL_ID`, with `azd env set`, and run the deploy command again.

## Develop

```bash
uv sync
uv run pytest                      # offline; set MCP_TEST_POSTGRES to include PostgreSQL
uv run python -m evals.suite       # every metric, from evals/data/golden.jsonl
uv run python -m evals.live        # real sites and Azure; uses web credits
uv run ruff check . && uv run mypy
uv run ghidha-mcp export-contracts # after an intended change to a tool
npx @modelcontextprotocol/inspector uv run ghidha-mcp serve
```

- [docs/architecture.md](docs/architecture.md): how it fits together, and where it departs from the design and why
- [docs/ghidha-side.md](docs/ghidha-side.md): what GHIDHA must add
- [docs/runbook.md](docs/runbook.md): alerts and what to do
- [docs/open-questions.md](docs/open-questions.md): decisions still needed
