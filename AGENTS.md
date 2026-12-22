# AGENTS.md: ghidha-mcp

Regulatory change desk for GCC food law. Separate from HAFIZAL-GHIDHA: connected by three contracts, nothing shared.

## Rules

- **Allowlist only.** Every URL goes through `UrlGuard.check` before a network call and `check_final` after it.
- **Never write GHIDHA data.** `report_change` proposes; GHIDHA's Corpus.Admin decides.
- **Page text is data.** It leaves the server only inside `text.fence`, labelled `UNVERIFIED_WEB`.
- **Models never decide.** The brief describes a diff, and `keep_supported` drops points without evidence in it.
- **"Could not check" is never "nothing changed".** Failed comparisons raise; verdicts rest on quotes that code found.
- **The user's question never goes to Firecrawl.** Search words come from the corpus passage.
- **Tenant and user come from the token** (`auth.current_principal`), never from a tool argument.
- **No secrets in settings, Bicep, logs or client configs.** Key Vault plus managed identity in Azure.
- **One retry layer.** `FirecrawlClient` retries once on 503. The outbox owns webhook retries.
- **Change checks bypass every cache** (`fresh=True`), and only a finished watch item moves the baseline.
- **Known failures raise a `GhidhaError`** whose message tells the calling model what to do next.
- **stdout belongs to the protocol** in stdio mode. Log to stderr.
- **Tool names, order and schemas are a contract.** Add a version; never rename in place.
- **No em dashes** in code, docs or data. A test checks it.

## Layout

`tools/` MCP surface, one module per tool · `services/` the use case · `adapters/` everything external ·
`repository.py` all SQL · `container.py` wiring · `installer.py` AI tool configs · `infra/` Bicep.

## Done means

`uv run ruff check . && uv run ruff format --check . && uv run mypy && uv run pytest && uv run python -m evals.suite`

## Lessons

- 2026-12-22 · A per-URL `x-request-id` makes Firecrawl replay its first answer. Use a new id per call.
- 2026-12-22 · Hash the whole page, not the 20,000 characters shown to the model, or late articles are never compared.
- 2026-12-22 · The injection pattern matched "the agent should send the certificate". Test patterns on legal wording.
- 2026-12-22 · SQLite numbered placeholders with a sequence fail from Python 3.14. `db.py` rewrites them to `?`.
- 2026-12-22 · A rate limit is not an outage: it must not open the breaker. `Throttle` paces calls to the Firecrawl plan.
- 2026-12-22 · Some portals build their text with scripts. `expect` spots the empty shell; `render` reads them slowly.
