"""Deploy ghidha-mcp to Azure and test it live. Safe to run again after a failure: every step is repeatable.

    uv run python infra/scripts/deploy.py                 # connects to ../ghidha-v2's dev deployment
    uv run python infra/scripts/deploy.py --gateway       # with API Management
    uv run python infra/scripts/deploy.py --test-only     # live tests against what is deployed
    uv run python infra/scripts/deploy.py --check         # live tests now, without creating anything in Azure

Output goes to deploy-logs/ with secrets removed.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
LOGS = ROOT / "deploy-logs"
ENTRA_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")


class Failed(Exception):
    output = ""


class Log:
    def __init__(self, path: Path) -> None:
        path.parent.mkdir(exist_ok=True)
        self._file = path.open("w", encoding="utf-8")

    def __call__(self, text: str = "", *, show: bool = True) -> None:
        from ghidha_mcp.telemetry import scrub

        line = scrub(text.rstrip())
        if show:
            print(line, flush=True)
        self._file.write(f"{time.strftime('%H:%M:%S')} {line}\n")
        self._file.flush()


def read_env(path: Path) -> dict[str, str]:
    if not path.exists():
        return {}
    pairs = (x.split("=", 1) for x in path.read_text(encoding="utf-8-sig").splitlines() if "=" in x and x[:1] != "#")
    return {k.strip(): v.strip().strip('"').strip("'") for k, v in pairs}


INSTALL_AZD = "Install it with:  winget install microsoft.azd   (other systems: https://aka.ms/azd-install)"


def standard_folders() -> list[Path]:
    """Where the Azure CLIs install themselves. A terminal opened before the install does not have them on PATH."""
    if sys.platform != "win32":
        return [Path("/usr/local/bin"), Path("/opt/homebrew/bin"), Path.home() / ".local" / "bin"]
    import winreg

    folders = []
    for root, key in (
        (winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\Session Manager\Environment"),
        (winreg.HKEY_CURRENT_USER, "Environment"),
    ):
        try:
            with winreg.OpenKey(root, key) as k:
                saved = os.path.expandvars(str(winreg.QueryValueEx(k, "Path")[0]))
        except OSError:
            continue
        folders += [Path(p) for p in saved.split(";") if p.strip()]
    local = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
    folders += [local / "Programs" / "Azure Dev CLI", local / "Microsoft" / "WinGet" / "Links"]
    for variable in ("ProgramFiles", "ProgramFiles(x86)"):
        if base := os.environ.get(variable):
            folders += [Path(base) / "Azure Dev CLI", Path(base) / "Microsoft SDKs" / "Azure" / "CLI2" / "wbin"]
    return folders


def find_tools(log: Log) -> set[str]:
    """Which of azd and az are installed. Adds their folder to this process's PATH when only that was missing."""
    found = set()
    for tool in ("azd", "az"):
        if shutil.which(tool) is None:
            extra = os.pathsep.join(str(p) for p in standard_folders())
            if exe := shutil.which(tool, path=extra):
                os.environ["PATH"] += os.pathsep + str(Path(exe).parent)
                log(f"Found {tool} in {Path(exe).parent}")
        if shutil.which(tool):
            found.add(tool)
    return found


def sign_in(log: Log, tenant: str, *, need_azd: bool) -> None:
    tools = find_tools(log)
    if "azd" in tools:
        test = ("azd", "auth", "token", "--tenant-id", tenant, "--output", "json")
        login = ("azd", "auth", "login", "--tenant-id", tenant)
    elif need_azd or not tools:
        raise Failed(
            f"The Azure Developer CLI (azd) was not found on this computer.\n{INSTALL_AZD}\nThen run this again."
        )
    else:
        log("azd was not found; using the Azure CLI (az) for these tests. Deploying will need azd.")
        os.environ["AZURE_CORE_LOGIN_EXPERIENCE_V2"] = "off"  # no subscription menu; it would wait for a key press
        test = ("az", "account", "get-access-token", "--tenant", tenant, "--output", "json")
        login = ("az", "login", "--tenant", tenant, "--output", "none")
    if run(log, *test, quiet=True, check=False):
        log(f"Signed in with {test[0]}")
        return
    log(f"{test[0]} needs you to sign in to tenant {tenant}; a browser window opens.")
    run(log, *login)
    if not run(log, *test, quiet=True, check=False):
        raise Failed(f"The account you chose cannot use tenant {tenant}. Run again and pick the subscription's owner.")


def run(log: Log, *command: str, check: bool = True, quiet: bool = False) -> str:
    """Stream a command to the log; `quiet` keeps its output out (tokens, environment values)."""
    exe = shutil.which(command[0])
    if exe is None:
        raise Failed(f"{command[0]} is not installed or not on PATH")
    if not quiet:
        log(f"\n> {' '.join(command)}")
    p = subprocess.Popen(  # noqa: S603
        [exe, *command[1:]], cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        encoding="utf-8", errors="replace", stdin=None,
    )  # fmt: skip
    assert p.stdout
    lines = []
    for line in p.stdout:
        lines.append(line)
        if not quiet and line.strip():
            text = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line)
            log(text, show=not text.startswith('{"time"'))  # the server's own log lines go to the file only
    code = p.wait()
    if check and code != 0:
        failed = Failed(f"`{' '.join(command[:3])}` failed with code {code}")
        failed.output = "".join(lines)
        raise failed
    return "".join(lines) if code == 0 else ""


# Azure's own faults, and a new database that still refuses changes. What was created stays, so trying again is quick.
PASSING = ("InternalServerError", "ServerIsBusy")


def provision(log: Log, env: str, attempts: int = 5) -> None:
    for left in reversed(range(attempts)):
        try:
            run(log, "azd", "provision", "-e", env, "--no-prompt")
            return
        except Failed as exc:
            reason = next((x for x in PASSING if x in exc.output), None)
            if not reason:
                raise
            if not left:
                raise Failed(
                    f"Azure answered {reason} {attempts} times. If it is the database, its size may be "
                    "short in this region: run this again with --database-size Standard_B2s (costs more), or try later."
                ) from exc
            log(f"Azure answered {reason}. This usually passes; trying again in two minutes.")
            time.sleep(120)


def azd_values(log: Log, env: str) -> dict[str, str]:
    out = run(log, "azd", "env", "get-values", "-e", env, quiet=True, check=False)
    return {k: v.strip().strip('"') for k, v in (x.split("=", 1) for x in out.splitlines() if "=" in x)}


def ghidha_settings(folder: Path) -> dict[str, str]:
    """Names and addresses of the GHIDHA deployment, from its azd environment. No secrets are read."""
    config = folder / ".azure" / "config.json"
    if not config.exists():
        raise Failed(f"No azd environment in {folder}. Pass --ghidha <folder>.")
    name = json.loads(config.read_text(encoding="utf-8"))["defaultEnvironment"]
    v = read_env(folder / ".azure" / name / ".env")
    host = re.compile(r"https://([^./]+)\.")
    return {
        "subscription": v["AZURE_SUBSCRIPTION_ID"],
        "location": v["AZURE_LOCATION"],
        "MCP_GHIDHA_RESOURCE_GROUP": v["AZURE_RESOURCE_GROUP"],
        "MCP_GHIDHA_SEARCH_NAME": host.match(v["GHIDHA_SEARCH_ENDPOINT"]).group(1),  # type: ignore[union-attr]
        "MCP_GHIDHA_AI_NAME": host.match(v["GHIDHA_CONTENT_SAFETY_ENDPOINT"]).group(1),  # type: ignore[union-attr]
        # In GHIDHA's template this is the object ID of its API identity.
        "MCP_GHIDHA_PRINCIPAL_ID": v.get("GHIDHA_REDIS_PRINCIPAL_ID", ""),
        "MCP_OWNER_EMAIL": v.get("GHIDHA_OWNER_EMAIL", ""),  # without it there are no alerts and no cost limit
    }


def tenant_of(subscription: str) -> str:
    """The tenant that owns the subscription. Azure names it in its answer to a request without a token.

    GHIDHA's sign-in settings are no guide: they can point to a separate customer (External ID) tenant."""
    import httpx

    r = httpx.get(f"https://management.azure.com/subscriptions/{subscription}?api-version=2022-12-01", timeout=30)
    found = ENTRA_ID.search(r.headers.get("www-authenticate", ""))
    if not found:
        raise Failed("Could not find the subscription's tenant; pass --tenant")
    return found.group(0)


def credential(tenant: str):  # type: ignore[no-untyped-def]
    from azure.identity.aio import AzureCliCredential, AzureDeveloperCliCredential, ChainedTokenCredential

    return ChainedTokenCredential(AzureDeveloperCliCredential(tenant_id=tenant), AzureCliCredential(tenant_id=tenant))


async def store_secrets(log: Log, values: dict[str, str], tenant: str, firecrawl_key: str | None) -> None:
    from azure.core.exceptions import HttpResponseError, ResourceNotFoundError
    from azure.keyvault.secrets.aio import SecretClient

    async with credential(tenant) as cred, SecretClient(values["MCP_VAULT_URL"], cred) as vault:
        wanted = {"mcp-request-state-keys": (secrets.token_hex(32), False), "firecrawl-api-key": (firecrawl_key, True)}
        for name, (value, replace) in wanted.items():
            for attempt in range(24):  # a role assigned a moment ago can take minutes to work
                try:
                    try:
                        current = (await vault.get_secret(name)).value
                    except ResourceNotFoundError:
                        current = None
                    if value and (current is None or (replace and current != value)):
                        await vault.set_secret(name, value)
                        log(f"Key Vault: {name} stored")
                    elif current:
                        log(f"Key Vault: {name} already there")
                    else:
                        raise Failed("No Firecrawl key: run `uv run ghidha-mcp set-key`")
                    break
                except HttpResponseError as exc:
                    if exc.status_code != 403 or attempt == 23:
                        raise
                    log("Waiting for the Key Vault role to take effect...")
                    await asyncio.sleep(15)


async def finish_containers(log: Log, values: dict[str, str], tenant: str, replicas: int) -> None:
    """azd updates only the server's image. Give the watcher job the same one, and set the minimum replicas."""
    import httpx

    async with credential(tenant) as cred, httpx.AsyncClient(timeout=60) as http:
        token = await cred.get_token("https://management.azure.com/.default")
        headers = {"authorization": f"Bearer {token.token}"}

        async def patch(resource: str, change) -> None:  # type: ignore[no-untyped-def]
            url = f"https://management.azure.com{resource}?api-version=2024-03-01"
            body = (await http.get(url, headers=headers)).raise_for_status().json()
            template = body["properties"]["template"]
            change(template)
            r = await http.patch(url, headers=headers, json={"properties": {"template": template}})
            if r.is_error:
                raise Failed(f"Updating {resource.rsplit('/', 1)[-1]} failed: HTTP {r.status_code} {r.text[:300]}")

        image = values["SERVICE_MCP_IMAGE_NAME"]
        await patch(values["MCP_WATCH_JOB_ID"], lambda t: t["containers"][0].update(image=image))
        await patch(values["MCP_APP_ID"], lambda t: t["scale"].update(minReplicas=replicas))
        log(f"Watcher job image and server minimum of {replicas} set")

        url = values["MCP_APP_URL"]
        for _ in range(40):
            try:
                ready, health = await http.get(f"{url}/ready"), await http.get(f"{url}/health")
                if ready.status_code == 200 and health.status_code == 200:
                    log(f"Server is ready: {url} {health.text}")
                    return
                state = f"HTTP {ready.status_code}"
            except httpx.HTTPError as exc:
                state = type(exc).__name__
            log(f"Waiting for the server ({state})...")
            await asyncio.sleep(10)
        raise Failed("The server did not become ready in 7 minutes; see the container logs")


INDEX_API = "2025-09-01"


async def ensure_index(log: Log, ghidha: dict[str, str], folder: Path, tenant: str) -> None:
    """Make sure GHIDHA's corpus is searchable. Fills the versioned index from GHIDHA's own built corpus only when it
    is missing or empty; an index that holds documents, and the alias, are never touched."""
    import httpx

    from ghidha_mcp.adapters.azure_ai import openai_client
    from ghidha_mcp.adapters.identity import token_provider

    version = (folder / "corpus" / "LATEST").read_text(encoding="utf-8").strip()
    source = folder / "corpus" / version
    definition = json.loads((source / "index.json").read_text(encoding="utf-8"))
    name, base = definition["name"], f"https://{ghidha['MCP_GHIDHA_SEARCH_NAME']}.search.windows.net"
    async with credential(tenant) as cred, httpx.AsyncClient(base_url=base, timeout=60) as http:
        token = token_provider(cred, "https://search.azure.com/.default")

        async def call(method: str, path: str, body: object) -> httpx.Response:
            headers = {"authorization": f"Bearer {await token()}"}
            r = await http.request(method, path, params={"api-version": INDEX_API}, json=body, headers=headers)
            if r.is_error and r.status_code != 404:
                raise Failed(f"Azure AI Search {method} {path}: HTTP {r.status_code} {r.text[:300]}")
            return r

        async def count(index: str) -> int:
            r = await call("POST", f"/indexes/{index}/docs/search", {"search": "*", "count": True, "top": 0})
            return -1 if r.status_code == 404 else int(r.json()["@odata.count"])

        for index in ("legal-corpus", name):
            if (n := await count(index)) > 0:
                log(f"GHIDHA index {index}: {n} passages, ready")
                return
        rows = [json.loads(x) for x in (source / "chunks.jsonl").read_text(encoding="utf-8").splitlines() if x]
        log(f"GHIDHA index {name} is empty; filling it with {len(rows)} passages of corpus {version}")
        for synonyms in {m for f in definition["fields"] for m in f.get("synonymMaps") or []}:
            text = (source / "synonyms.txt").read_text(encoding="utf-8")
            await call("PUT", f"/synonymmaps/{synonyms}", {"name": synonyms, "format": "solr", "synonyms": text})
        await call("PUT", f"/indexes/{name}", definition)
        ai = f"https://{ghidha['MCP_GHIDHA_AI_NAME']}.cognitiveservices.azure.com"
        client = openai_client(ai, token_provider(cred, "https://cognitiveservices.azure.com/.default"))
        client = client.with_options(max_retries=10)  # the embedding quota is per minute; wait it out
        fields = {f["name"] for f in definition["fields"]}
        size = next(f["dimensions"] for f in definition["fields"] if f["name"] == "text_vector")
        for i in range(0, len(rows), 16):
            batch = rows[i : i + 16]
            made = await client.embeddings.create(model="embedding", input=[r["text"] for r in batch], dimensions=size)
            value = [
                {
                    "@search.action": "mergeOrUpload",
                    **{k: v for k, v in r.items() if k in fields},
                    "text_vector": d.embedding,
                }
                for r, d in zip(batch, made.data, strict=True)
            ]
            result = (await call("POST", f"/indexes/{name}/docs/index", {"value": value})).json()
            if bad := [x["errorMessage"] for x in result["value"] if not x["status"]]:
                raise Failed(f"Azure AI Search refused passages: {bad[0]}")
            log(f"  {min(i + 16, len(rows))} of {len(rows)}")
        for _ in range(12):  # new documents become searchable after a moment
            if await count(name) >= len(rows):
                break
            await asyncio.sleep(5)
        log(f"GHIDHA index {name}: {await count(name)} passages, ready")


def live_tests(log: Log, ghidha: dict[str, str], tenant: str, values: dict[str, str], evals_only: bool = False) -> None:
    """With `values` of a deployment, its models and server are used; without, GHIDHA's models and no server."""
    ai = f"https://{ghidha['MCP_GHIDHA_AI_NAME']}.cognitiveservices.azure.com"
    models = values.get("MCP_BRIEF_ENDPOINT") or ai
    os.environ.update({
        "MCP_AZURE_TENANT_ID": tenant, "MCP_AZURE_OPENAI_ENDPOINT": models, "MCP_CONTENT_SAFETY_ENDPOINT": models,
        "MCP_AZURE_OPENAI_DEPLOYMENT": "brief" if "MCP_BRIEF_ENDPOINT" in values else "fast",
        "MCP_SEARCH_ENDPOINT": f"https://{ghidha['MCP_GHIDHA_SEARCH_NAME']}.search.windows.net",
        "MCP_EMBEDDING_ENDPOINT": ai,
        **{k: v for k, v in values.items() if k in ("MCP_WORKSPACE_ID", "MCP_APPINSIGHTS_ID", "MCP_MONTHLY_BUDGET")},
    })  # fmt: skip
    suite = [sys.executable, "-m", "evals.suite", "--azure"] + (["--production"] if values else [])
    if evals_only:
        run(log, *suite)
        return
    command = [sys.executable, "-m", "evals.live", "--report", str(LOGS / "live-tests.json")]
    if values:
        command += ["--url", values["MCP_SERVER_URL"], "--scope", values["MCP_SCOPE_PREFIX"]]
    run(log, *command)
    run(log, *suite)


def deploy(log: Log, a: argparse.Namespace) -> None:
    ghidha = ghidha_settings(a.ghidha.resolve())
    subscription, location = a.subscription or ghidha["subscription"], a.location or ghidha["location"]
    tenant = a.tenant or tenant_of(subscription)
    log(f"Environment {a.env}, subscription {subscription}, tenant {tenant}, {location}")
    sign_in(log, tenant, need_azd=not (a.check or a.evals))

    if a.evals:
        live_tests(log, ghidha, tenant, azd_values(log, a.env) if shutil.which("azd") else {}, evals_only=True)
        return

    asyncio.run(ensure_index(log, ghidha, a.ghidha.resolve(), tenant))
    if a.check:
        live_tests(log, ghidha, tenant, {})
        return

    if not a.test_only:
        if not azd_values(log, a.env):
            run(log, "azd", "env", "new", a.env, "--subscription", subscription, "--location", location, "--no-prompt")
        settings = {
            "AZURE_SUBSCRIPTION_ID": subscription, "AZURE_LOCATION": location, "AZURE_TENANT_ID": tenant,
            "MCP_STAGE": a.stage, "MCP_DEPLOY_GATEWAY": str(a.gateway).lower(),
            "MCP_DATABASE_SIZE": a.database_size,
            **{k: v for k, v in ghidha.items() if k.startswith("MCP_")},
        }  # fmt: skip
        for key, value in settings.items():
            if value:
                run(log, "azd", "env", "set", key, value, "-e", a.env, quiet=True)
        provision(log, a.env)
        values = azd_values(log, a.env)
        # No cost limit, no deployment.
        group, folder = values["AZURE_RESOURCE_GROUP"], str(a.ghidha.resolve())
        run(log, sys.executable, "infra/scripts/cost_cap.py", "set-up", "--mcp-group", group, "--ghidha", folder)
        from ghidha_mcp.settings import get_settings

        saved = get_settings().firecrawl_api_key
        key = saved.get_secret_value() if saved else None
        asyncio.run(store_secrets(log, values, tenant, key))
        run(log, "azd", "deploy", "-e", a.env, "--no-prompt")
        values = azd_values(log, a.env)
        asyncio.run(finish_containers(log, values, tenant, 2 if a.stage == "prod" else 1))

    values = azd_values(log, a.env)
    log(f"\nMCP server: {values['MCP_SERVER_URL']}")
    if a.no_test:
        return
    live_tests(log, ghidha, tenant, values)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--env", default="ghidha-mcp-dev")
    p.add_argument("--stage", default="dev", choices=["dev", "staging", "prod"])
    p.add_argument("--ghidha", type=Path, default=ROOT.parent / "ghidha-v2", help="folder of the GHIDHA project")
    p.add_argument("--subscription")
    p.add_argument("--tenant")
    p.add_argument("--location")
    p.add_argument("--database-size", default="Standard_B1ms", help="burstable PostgreSQL size outside production")
    p.add_argument("--gateway", action="store_true", help="add API Management (a large part of the monthly cost)")
    p.add_argument("--test-only", action="store_true")
    p.add_argument("--check", action="store_true", help="fill GHIDHA's index if empty, then test live; no deployment")
    p.add_argument("--evals", action="store_true", help="only write docs/evaluation-report.md; uses no web credits")
    p.add_argument("--no-test", action="store_true")
    a = p.parse_args()
    os.chdir(ROOT)
    log = Log(LOGS / f"deploy-{time.strftime('%Y%m%d-%H%M%S')}.log")
    try:
        deploy(log, a)
    except Failed as exc:
        log(f"\nSTOPPED: {exc}")
        return 1
    except Exception as exc:
        import traceback

        log(traceback.format_exc())
        log(f"\nSTOPPED: {type(exc).__name__}")
        return 1
    done = "deployed" if a.no_test else "live tests passed"
    log(f"\nDONE: {'see docs/evaluation-report.md' if a.evals else done}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
