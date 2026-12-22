## Live runs

Three runs on 2026-12-22 against real regulator sites and Azure services.

| Metric | Result | Notes |
|---|---|---|
| Watched pages read | 11 of 14 | Two Qatari law pages and one UAE guide could not be read |
| False changes on real pages | 0 of 22 | 11 pages visited again in two runs |
| Pages screened by Prompt Shields | every page read | A planted attack was caught |

## Limits

- The page texts in the dataset are invented. They test how the code behaves, not how often real pages do these things.
  They carry real regulator addresses, so never load them into a legal corpus.
- The prompts were improved on these same model cases, so model scores lean optimistic until new cases are added.
- A true quote does not prove a true sentence. That is why a person reviews every brief.
- Very long PDFs may be cut off at about 65,500 characters by the reader service.
- The corpus comparison and the change brief have not been scored on live pages.
