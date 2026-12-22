# What GHIDHA must add

ghidha-mcp works without any of this. Each step switches on one connection.

1. **Read from ghidha-mcp.** Add the `WebSource` port and `McpWebSource` adapter from design section 3.1. GHIDHA pins
   `mcp<2`; that client works, because the server also accepts 2025-11-25 clients. Pin the tools with
   `contracts/tools.v1.json`. The managed identity needs `McpWeb.Read` (`MCP_GHIDHA_PRINCIPAL_ID` assigns it).
2. **`GET /v1/corpus/sources`** as in `contracts/ghidha-sources.v1.yaml`, with app role `Corpus.Sources.Read`. Until then
   the packaged copy of corpus 2026.12.21 is used.
3. **`POST /v1/corpus/candidates`** accepting `contracts/corpus-candidate.v1.json`, with app role `Corpus.Propose`:
   - verify `x-ghidha-signature`, a compact JWS with a detached payload (ES256), against the JWKS address in the
     `MCP_JWKS_URL` deployment output;
   - store by `idempotency-key`; answer 2xx for a new one and 409 for a repeat;
   - 400, 413 and 422 mean "never send this again"; every other error is retried for as long as it lasts.
4. **Grant both app roles** to the ghidha-mcp identity (`MCP_IDENTITY_PRINCIPAL_ID` output).

```python
# Verifying a candidate
import base64, jwt

header, _, signature = request.headers["x-ghidha-signature"].split(".")
payload = base64.urlsafe_b64encode(body).decode().rstrip("=")
key = jwt.PyJWKClient(JWKS_URL).get_signing_key(jwt.get_unverified_header(f"{header}..{signature}")["kid"])
jwt.api_jws.decode(f"{header}.{payload}.{signature}", key.key, algorithms=["ES256"])
```
