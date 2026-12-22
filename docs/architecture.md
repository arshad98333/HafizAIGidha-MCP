# Architecture

```mermaid
flowchart LR
  C[Claude, Codex, Cursor, VS Code, GHIDHA] -->|stdio, or HTTP through API Management| S[MCP server: 9 tools]
  J[Daily watcher job] --> W
  S --> W[Watch, page and report services]
  W --> G[URL guard and allowlist] --> F[Firecrawl v2] --> R[Official sites]
  W --> A[Azure OpenAI brief, Prompt Shields]
  W --> D[(PostgreSQL, Blob, Redis)]
  W -->|signed candidate| H[GHIDHA review inbox]
```

The same code runs on a laptop and in Azure. `container.py` picks the backends:

| Concern | Laptop | Azure |
|---|---|---|
| Pages, runs, queue, audit log | SQLite | PostgreSQL, Entra sign-in |
| Page text | Files | Blob container with an immutability policy |
| Web credits | Memory, per process | Managed Redis |
| Firecrawl key | `~/.ghidha-mcp/.env` | Key Vault |
| Webhook signature | Key file | Key Vault key; the private key never leaves |
| Caller | The local user | Entra token |

A watch run is rows in the database. A page is claimed with a 12-minute lease and compared with the version that was
current when the run started, so a replica can crash midway without losing a change.

## Departures from the design, and why

| Design | Built | Reason |
|---|---|---|
| `x-request-id` derived from the URL | New id per call, shared by its one retry | Firecrawl documents that a reused id replays the original response (for its Alexandria requests); a changed page might never be seen |
| Page capped at 20,000 characters | Whole page is hashed, stored and compared; only the view is capped, with `next_offset` | A change in article 90 of a long law would be missed |
| `maxAge` cache on every fetch | Change checks send `maxAge: 0` | A cached copy always looks unchanged |
| 20 s scrape timeout; 429 never retried | 60 s for a person, 120 s in the background; calls are paced to the plan and a 429 is waited out | Live test 2026-12-22: calls over the plan's limit queued at Firecrawl until they timed out, and healthy sites looked dead |
| Compare with the last snapshot | Compare with a separate baseline that only a watch run moves | Someone reading the page at noon would hide its change from the evening run |
| Signed webhook, and no shared secrets | ES256 key in Key Vault, public key at `/.well-known/jwks.json` | An HMAC signature would need a shared secret |
| Redis map of URL to snapshot | Index lookup in PostgreSQL | One less copy to keep in step |
| Monthly credit quota in API Management | Daily and monthly credits in the server; API Management limits calls per user | The gateway cannot see what a call cost |
| App roles named like the scopes | `McpWeb.Read`, `.Watch`, `.Report` | Avoids a name clash between roles and scopes in one app registration |
| `config/allowlist.yaml` | `src/ghidha_mcp/config/allowlist.yaml` | It must ship inside the package for the one-command install |
| Redis `OSSCluster` (as in GHIDHA) | `EnterpriseCluster` | One endpoint, so the plain async client works |
| Corpus tools stay in GHIDHA; no access to its resources | `verify_corpus_currency` reads GHIDHA's search index and uses its embedding model, read-only | Requested on 2026-12-22. The question goes to Azure only; Firecrawl gets topic words taken from the corpus |

Also added: a page that loses 70% of its text is `suspect`, not `changed`, because that is usually an outage or block page.

## Decisions

- **ADR 0001: Stateless Streamable HTTP with Entra OAuth.** Any replica serves any request. Confirmation state is
  sealed with a key ring shared through Key Vault. Clients older than 2026-07-28 work, but cannot confirm over HTTP.
- **ADR 0002: Allowlist and URL guard.** Exact host or registered subdomain, https only, checked again after redirects.
  DNS answers are also checked when Firecrawl is self-hosted, because it then runs in our network.
- **ADR 0003: Per-tenant web credits.** Checked before a call and recorded after it. If the counter is down, calls go
  through and a metric is raised. Parallel calls can overshoot the limit slightly.
- **ADR 0004: Handles instead of the Tasks extension** until the Python SDK supports it.
