# Runbook

| Alert | Look at | Do |
|---|---|---|
| `tool-errors` | `customMetrics` `tool_calls_total` by `outcome` | `web_unavailable`: Firecrawl status and key. `credits_exhausted`: raise `webCreditsDaily` or find the loop in `audit_log`. `crash`: traces |
| `poisoned-page` | `audit_log` where `outcome = 'prompt_injection'` | Open the page by hand. If it was altered, tell the regulator and remove the host from the allowlist. If it is ordinary law, add the sentence to `poisoned_pages_clean` in `evals/data/golden.jsonl` and narrow the pattern |
| `watch-pages-failing` | `watch_items` where `status in ('failed','suspect')`, column `detail` | 404: the page moved, so update `watch` in the allowlist. Suspect: check the site by hand; the baseline has not moved |
| `candidates-not-delivered` | `candidates.last_error` | 401 or 403: missing `Corpus.Propose` role. 422 (state `failed`): the contracts differ. Others retry by themselves |
| `secret-in-logs` | `secrets_scrubbed_total`, then log lines containing `[redacted]` | The value was masked, so nothing leaked to the logs. Find the call that logged it, fix it, and rotate that credential |

**See every metric.** `uv run python infra/scripts/deploy.py --evals` writes `docs/evaluation-report.md` with the last 24 hours
of the deployed server and the model scores. The queries are in `evals/production.py`. It uses no web credits. New events take a few minutes to appear.

**Monthly cost limit.** One limit for GHIDHA and ghidha-mcp together, 35,000 INR by default. Every 4 hours a Logic App in `rg-ghidha-cost-cap` adds up
the month's cost and, from 90% of the limit, stops the container apps and databases and closes the AI accounts to calls. Nothing is
deleted. `uv run python infra/scripts/cost_cap.py` shows the state; `start` brings the services back, `set-up --amount N` changes
the limit. After a stop, start them by hand: next month, or after raising the limit, or they are stopped again within 4 hours.
It is not exact: Azure reports cost hours to days late, and search, Redis, the registry and the gateway keep costing until deleted.

**Rotate the Firecrawl key.** Set a new version of `firecrawl-api-key`; servers pick it up within 15 minutes.

**Rotate the request-state key.** The secret is a comma-separated ring. Set `old,new`, restart; set `new,old`, restart; after
ten minutes set `new`, restart.

**Stop all web access.** Set `MCP_FIRECRAWL_ENABLED=false` on the app and the job. Stored pages keep working.

**After a deploy,** open `/ready` on the app address and run the watcher job once by hand.
