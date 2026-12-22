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
