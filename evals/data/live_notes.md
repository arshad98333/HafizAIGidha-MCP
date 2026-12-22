## Live runs

Latest run on 2026-12-23, against real regulator sites, Azure services and the deployed server: **30 checks pass, 1 site
failed to deliver, 1 check failed**.

| Check | Result | Notes |
|---|---|---|
| Watched pages read | 13 of 14 | One Qatari guide was not delivered by its own site |
| Same page read again, same settings | 0 false changes in 48 reads | Four runs |
| Planted edit on a real page | found and explained | Azure OpenAI brief in English and Arabic, with evidence |
| Corpus against live law, six countries | 6 of 6 gave an answer | 3 `appears_current`, 1 `possibly_outdated` (Qatar), 2 `not_confirmed`. Not scored |
| Attack text | caught | Prompt Shields; every page read was screened |
| Web credits for one check of 14 pages | 200 | About 750 before PII redaction was switched off |
| Deployed server: sign-in | pass | Refuses callers without a token, shows nine tools to a signed-in user |
| Deployed server: watch run | 2 of 5 pages read | The other three met the daily credit limit (500, used by two test runs) |
| Deployed server: corpus check | **failed** | Same credit limit. It passed in the run before |

**What failed or needs work**

- The live test hid the credit limit behind a general error.
- The two pages read on the server were reported as changed. The likely cause is the changed redaction setting, not the law.
- In the Qatar check, two of four quote pairs were real quotes about different points.
- The corpus says that Qatar Law 8 of 1990 has 33 articles and the official portal says 35. A person must check this.
- After the deployment, the previous version still answered for a short time.

## Limits

- The page texts in the dataset are invented. They test how the code behaves, not how often real pages do these things.
  They carry real regulator addresses, so never load them into a legal corpus.
- The prompts were improved on these same model cases, so model scores lean optimistic until new cases are added.
- A true quote does not prove a true sentence. That is why a person reviews every brief.
- Long PDFs seem to be cut off: three different ones came back with about 65,500 characters. Later changes could be missed.
- The corpus comparison and the change brief work on live pages, but they have only been scored on synthetic ones.
