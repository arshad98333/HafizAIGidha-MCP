# Decisions still needed

1. **Allowlist changes made on 2026-12-22, for Corpus.Admin to confirm.** `pafn.gov.kw` (Kuwait's food authority) was added as
   Tier A. `decree.om` moved from Tier A to B: it is a private, paywalled translation site.
2. **Corpus links to correct in GHIDHA.** `read_instead` in the allowlist lists links in the corpus that hold no legal text or
   are dead (UAE law page, SFDA home page, Oman ministry page, ECOLEX for Kuwait) and the official page read in their place.
3. **PII redaction.** Firecrawl's `redactPII` is on, as designed. It may blank officials' names in legal text and could
   vary between visits. Compare a few real pages, then decide.
4. **Hosted or self-hosted Firecrawl.** Only public URLs and topic keywords are sent. `MCP_FIRECRAWL_URL` switches it.
5. **Model location.** The brief model is `GlobalStandard`: the public diff may be processed outside the UAE.
6. **Own API Management or GHIDHA's.** `--gateway` creates one. `infra/modules/apim-api.bicep` also deploys to a shared one.
7. **Who sees unverified answers,** and which outside clients are registered first.
8. **Snapshot retention.** The immutability policy is unlocked (7 days in dev, 7 years in prod). Lock it once agreed.
