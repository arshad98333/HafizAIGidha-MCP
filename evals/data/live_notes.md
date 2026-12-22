## Live runs

Four runs on 2026-12-22 and 2026-12-23 against real regulator sites and Azure services, the last one with the deployed server.

| Metric | Result | Notes |
|---|---|---|
| Watched pages read | 13 of 14 | Latest run. One Qatari guide could not be delivered by its site |
| False changes on real pages | 0 of 35 | Pages visited again in three runs |
| Pages screened by Prompt Shields | every page read | A planted attack was caught |
| Deployed server | 4 of 4 checks pass | Refuses callers without a token, shows nine tools to a signed-in user, finishes a watch run, compares the corpus with live law |

## Limits

- The page texts in the dataset are invented. They test how the code behaves, not how often real pages do these things.
  They carry real regulator addresses, so never load them into a legal corpus.
- The prompts were improved on these same model cases, so model scores lean optimistic until new cases are added.
- A true quote does not prove a true sentence. That is why a person reviews every brief.
- Very long PDFs may be cut off at about 65,500 characters by the reader service.
- On live pages the corpus comparison has worked, but neither it nor the change brief has been scored there yet.
- Reading costs grow with PDFs: they are billed per page. With PII redaction on, one check of 14 pages cost about 750 web
  credits. It is now off, because the sources are public law. The new cost has not been measured yet.
