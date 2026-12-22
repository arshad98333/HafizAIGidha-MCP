# Architecture

```mermaid
flowchart LR
  C[Claude, Codex, Cursor, VS Code] -->|stdio, or HTTP with Entra sign-in| S[MCP server: 9 tools]
  J[Daily watcher job] --> W
  S --> W[Watch, page, verify and report services]
  W --> G[URL guard and allowlist] --> F[Firecrawl] --> R[Official sites]
  W --> A[Azure OpenAI, Prompt Shields]
  W --> X[(Azure AI Search: reviewed corpus)]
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

## Decisions

| Decision | Why |
|---|---|
| Hash, store and compare the whole page; cap only the view | A change in article 90 of a long law would be missed |
| Change checks skip every cache | A cached copy always looks unchanged |
| Compare with a baseline that only a watch run moves | Someone reading the page at noon would hide its change from the evening run |
| A page that loses 70% of its text is `suspect`, not `changed` | That is usually an outage or a block page |
| New request id per call | The reader service can replay the first answer for a reused id |
| Pace calls to the plan and wait out a 429 | Queued calls time out, and healthy sites look dead |
| Webhooks signed with ES256 in Key Vault, public key at `/.well-known/jwks.json` | An HMAC signature would need a shared secret |
| Credits counted in the server, per tenant, daily and monthly | A gateway cannot see what a call cost |
| Stateless Streamable HTTP with Entra OAuth | Any replica serves any request. Confirmation state is sealed with a key ring from Key Vault |
| Allowlist checked before the call and again after redirects | A redirect must not lead to an unofficial site. DNS answers are also checked when Firecrawl is self-hosted |
| `verify_corpus_currency` sends the question to Azure only | Firecrawl gets topic words from the corpus, never the user's words |
