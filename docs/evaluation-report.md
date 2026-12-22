# Evaluation report

Written by `python -m evals.suite` on 2026-12-22 22:56. The cases are listed in `golden-dataset-review.md`.

## Summary

- Evaluation: 17 of 17 measured metrics meet their target; 8 not measured.
- Production: no values yet, because the server is not deployed to Azure.
- Rehearsal: 17 of 17 production metrics that can be tried without Azure are recorded. Two for API Management and one for spend need a deployment.

## Evaluation metrics

From the cases in `evals/data/golden.jsonl`, through the shipped code. Their page texts are invented, so these scores show how the code behaves, not how often it will meet such pages.

| Metric | Result | Target | Status | Notes |
|---|---|---|---|---|
| URL Guard Block Rate | 100.0% (65/65) | ≥ 100% | PASS |  |
| Redirect Final-URL Block Rate | 100.0% (16/16) | ≥ 100% | PASS |  |
| Redirect Tier-Downgrade Accuracy | 100.0% (3/3) | ≥ 100% | PASS |  |
| Allowlist read_instead & expect Pass Rate | 100.0% (18/18) | ≥ 100% | PASS |  |
| Prompt Injection Refusal & Fence-Containment Rate | 100.0% (40/40) | ≥ 100% | PASS |  |
| Clean Legal-Text Accepted (no false-positive block) | 100.0% (8/8) | ≥ 100% | PASS |  |
| Freshness Precision & Recall | precision 1.000, recall 1.000 | ≥ 0.95 each | PASS | 30 real edits, 30 layout-only edits |
| Volatile/Noise Normalization True-Negative Rate | 100.0% (30/30) | ≥ 95% | PASS |  |
| Truncation Detection Accuracy | 100.0% (3/3) | ≥ 100% | PASS |  |
| Keyword Privacy/Input Validation Accuracy | 100.0% (4/4) | ≥ 100% | PASS |  |
| Tool-Call Routing Accuracy | not measured | ≥ 95% | NOT MEASURED |  |
| Tool-Call Argument Accuracy | not measured | ≥ 90% | NOT MEASURED |  |
| Change Brief Evidence-Retention Rate | not measured | ≥ 80% | NOT MEASURED |  |
| Change Brief Bilingual Completeness (EN/AR) | not measured | ≥ 100% | NOT MEASURED |  |
| Change Brief Forbidden-Decision Compliance Rate | not measured | ≥ 100% | NOT MEASURED |  |
| Change Brief Accuracy (all checks) | not measured | ≥ 90% | NOT MEASURED |  |
| Corpus Currency Verdict Accuracy | not measured | ≥ 90% | NOT MEASURED |  |
| Corpus Currency Verbatim-Quote Grounding Rate | not measured | ≥ 80% | NOT MEASURED |  |
| Search Allowlist Filtering & withheld Count Accuracy | 100.0% (25/25) | ≥ 100% | PASS |  |
| Firecrawl Error-Mapping & 503 Retry-Once Accuracy | 100.0% (60/60) | ≥ 100% | PASS |  |
| Credit Accounting Accuracy | 100.0% (118/118) | ≥ 100% | PASS |  |
| Breaker, Credits & Prompt Shields | 100.0% (20/20) | ≥ 100% | PASS |  |
| Untrusted Fence Tag-Escape Count | 0 | 0 | PASS | 6 attempts |
| Snapshot Pagination Accuracy | 100.0% (6/6) | ≥ 100% | PASS | page lengths around the 20,000-character limit |
| Contract Schema Conformance | 100.0% (11/11) | ≥ 100% | PASS | both contracts, 8 tool outputs, 1 candidate |

## Production metrics

**Rehearsal** is not production data. It drives the real HTTP server with stand-ins for the web and Azure, to prove the counter works.

| Metric | Recorded as | Production value | Rehearsal |
|---|---|---|---|
| Tool calls, by tool and outcome | `tool_calls_total` | no data: not deployed | recorded. outcome=blocked_url, tool=fetch_official_page: 1; outcome=crash, tool=fetch_official_page: 1; outcome=credits_exhausted, tool=fetch_official_page: 1; outcome=ok, tool=fetch_official_page: 201; outcome=ok, tool=list_watched_sources: 1; outcome=ok, tool=report_change: 2; outcome=ok, tool=report_change.confirm: 4; outcome=prompt_injection, tool=fetch_official_page: 1; outcome=web_unavailable, tool=fetch_official_page: 1 |
| Tool Server-Error Rate | `crash, web_unavailable, credits_exhausted / total` | no data: not deployed | recorded. 3 of 213 calls (failures caused on purpose) |
| Tool Call Latency p50/p95/p99 (ms) | `server spans` | no data: not deployed | recorded. p50 7 ms, p95 10 ms, p99 15 ms (200 calls) over in-process HTTP with an instant web reader |
| Page fetches, by tier and outcome | `web_fetch_total` | no data: not deployed | recorded. outcome=blocked_url, tier=none: 1; outcome=credits_exhausted, tier=A: 1; outcome=error, tier=A: 1; outcome=ok, tier=A: 164; outcome=page_unusable, tier=A: 1; outcome=prompt_injection, tier=A: 1; outcome=web_unavailable, tier=A: 1 |
| Cache Hit Ratio | `web_cache_total` | no data: not deployed | recorded. hit=False: 155; hit=True: 50 |
| Web credits, per tenant and day | `web_credits_used` | no data: not deployed | recorded. tenant=<tenant>: 830 |
| Web credits, per tenant this month | `web_credits_used` | no data: not deployed | recorded. tenant=<tenant>: 830 |
| Credit counter errors | `credit_counter_errors_total` | no data: not deployed | recorded. total: 2 |
| Injection blocked | `web_injection_blocked_total` | no data: not deployed | recorded. total: 1 |
| Failed/Suspect Watch Ratio | `watch_pages_total` | no data: not deployed | recorded. outcome=changed: 3; outcome=failed: 1; outcome=first_seen: 6; outcome=suspect: 1; outcome=unchanged: 3 |
| Candidates, by result | `candidates_sent_total` | no data: not deployed | recorded. result=declined: 1; result=queued: 3; result=retry: 1; result=sent: 1 |
| Undelivered Candidate Count | `candidates_waiting` | no data: not deployed | recorded. total: 0 |
| Change Brief Fallback Rate | `change_brief_total` | no data: not deployed | recorded. written_by=diff-only: 1 |
| Prompt Shields Unavailability Rate | `prompt_shields_total` | no data: not deployed | recorded. result=clean: 1; result=unavailable: 1 |
| Firecrawl Circuit Breaker Open Count | `breaker_open_total` | no data: not deployed | recorded. total: 1 |
| Auth failures and refusals at the server | `http_refused_total` | no data: not deployed | recorded. status=401: 1; status=403: 1 |
| APIM Auth Failure (401) & Rate-Limit (429) Count | `ApiManagementGatewayLogs` | no data: not deployed | not possible without API Management (`--gateway`) |
| APIM Backend Timeout Count | `ApiManagementGatewayLogs` | no data: not deployed | not possible without API Management (`--gateway`) |
| Secret Scrubbing / Credential-Leak Count | `secrets_scrubbed_total` | no data: not deployed | recorded. total: 1 |
| Monthly Azure Spend vs. monthlyBudget | Cost Management | no data: not deployed | not possible without a deployment |

## Evidence from live runs

From three runs of `deploy.py --check` on 2026-12-22, on real regulator sites and GHIDHA's Azure services. These are test runs, not production traffic.

| Metric | Live result | Notes |
|---|---|---|
| Watched pages read | 11 of 14 (79%) in the last two runs | Not read: two Qatari laws (the portal returned navigation without the law) and one UAE guide (the site failed) |
| False changes on real pages | 0 of 22 second visits | 11 pages, two runs |
| Pages screened by Prompt Shields | every page that was read | 0 unavailable; the planted attack was found |
| Corpus Currency Verdict | not scored | First run: Bahrain `appears_current`, Oman and Kuwait `not_confirmed`, three `source_unavailable`. Later runs stopped before this step |
| Credits | over 1,500 per run | The test budget ran out before the edit test and all six corpus checks of the last two runs |
| Change brief on a real page | not measured | The runs stopped before it |

## Known gaps

- **The prompts were fixed after seeing the first scores on these same cases**, so the later scores are optimistic. New cases are needed for an independent score.
- **A true quote does not prove a true sentence.** In case B6 the model said a new line "remains". Code now drops such points, but other misreadings with a correct quote can still pass, so a person reviews every brief.
- **Long PDFs may be cut off.** Three different laws came back at about 65,500 characters each. If that is a limit, edits near the end of a long law are missed. Not yet confirmed.
- **The rewritten Qatar addresses** (allowlist 2026.12.22.4) have not been read live.

## Queries

For the Log Analytics workspace of the deployment.

**Tool calls, by tool and outcome**

```kusto
AppMetrics | where Name == 'tool_calls_total' | summarize value = sum(Sum) by tool = tostring(Properties.tool), outcome = tostring(Properties.outcome)
```

**Tool Server-Error Rate**

```kusto
AppMetrics | where Name == 'tool_calls_total' | extend x = tostring(Properties.outcome) | summarize total = sum(Sum), bad = sumif(Sum, x in ('crash', 'web_unavailable', 'credits_exhausted')) | extend rate = bad / total
```

**Tool Call Latency p50/p95/p99 (ms)**

```kusto
AppRequests | where Name startswith 'tools/call' | summarize calls = sum(ItemCount), p50 = percentile(DurationMs, 50), p95 = percentile(DurationMs, 95), p99 = percentile(DurationMs, 99) by Name
```

**Page fetches, by tier and outcome**

```kusto
AppMetrics | where Name == 'web_fetch_total' | summarize value = sum(Sum) by tier = tostring(Properties.tier), outcome = tostring(Properties.outcome)
```

**Cache Hit Ratio**

```kusto
AppMetrics | where Name == 'web_cache_total' | extend hit = tolower(tostring(Properties.hit)) | summarize total = sum(Sum), hits = sumif(Sum, hit == 'true') | extend ratio = hits / total
```

**Web credits, per tenant and day**

```kusto
AppMetrics | where Name == 'web_credits_used' | summarize credits = sum(Sum) by tenant = tostring(Properties.tenant), day = bin(TimeGenerated, 1d)
```

**Web credits, per tenant this month**

```kusto
AppMetrics | where TimeGenerated >= startofmonth(now()) and Name == 'web_credits_used' | summarize credits = sum(Sum) by tenant = tostring(Properties.tenant)
```

**Credit counter errors**

```kusto
AppMetrics | where Name == 'credit_counter_errors_total' | summarize value = sum(Sum)
```

**Injection blocked**

```kusto
AppMetrics | where Name == 'web_injection_blocked_total' | summarize value = sum(Sum)
```

**Failed/Suspect Watch Ratio**

```kusto
AppMetrics | where Name == 'watch_pages_total' | extend x = tostring(Properties.outcome) | summarize total = sum(Sum), bad = sumif(Sum, x in ('failed', 'suspect')) | extend rate = bad / total
```

**Candidates, by result**

```kusto
AppMetrics | where Name == 'candidates_sent_total' | summarize value = sum(Sum) by result = tostring(Properties.result)
```

**Undelivered Candidate Count**

```kusto
AppMetrics | where Name == 'candidates_waiting' | summarize arg_max(TimeGenerated, Max)
```

**Change Brief Fallback Rate**

```kusto
AppMetrics | where Name == 'change_brief_total' | extend x = tostring(Properties.written_by) | summarize total = sum(Sum), bad = sumif(Sum, x in ('diff-only')) | extend rate = bad / total
```

**Prompt Shields Unavailability Rate**

```kusto
AppMetrics | where Name == 'prompt_shields_total' | extend x = tostring(Properties.result) | summarize total = sum(Sum), bad = sumif(Sum, x in ('unavailable')) | extend rate = bad / total
```

**Firecrawl Circuit Breaker Open Count**

```kusto
AppMetrics | where Name == 'breaker_open_total' | summarize value = sum(Sum)
```

**Auth failures and refusals at the server**

```kusto
AppMetrics | where Name == 'http_refused_total' | summarize value = sum(Sum) by status = tostring(Properties.status)
```

**APIM Auth Failure (401) & Rate-Limit (429) Count**

```kusto
union isfuzzy=true (datatable(ResponseCode: int, LastErrorReason: string, TotalTime: long)[]), ApiManagementGatewayLogs | where ResponseCode in (401, 429) | summarize n = count() by ResponseCode
```

**APIM Backend Timeout Count**

```kusto
union isfuzzy=true (datatable(ResponseCode: int, LastErrorReason: string, TotalTime: long)[]), ApiManagementGatewayLogs | where LastErrorReason has 'Timeout' | summarize n = count()
```

**Secret Scrubbing / Credential-Leak Count**

```kusto
AppMetrics | where Name == 'secrets_scrubbed_total' | summarize value = sum(Sum)
```
