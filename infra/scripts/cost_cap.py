"""One monthly cost limit for GHIDHA and ghidha-mcp together, enforced by stopping them.

    uv run python infra/scripts/cost_cap.py                  # what was spent, what would be stopped
    uv run python infra/scripts/cost_cap.py set-up           # limit 35000, stops at 90% of it
    uv run python infra/scripts/cost_cap.py stop             # stop both projects now
    uv run python infra/scripts/cost_cap.py start            # start them again
    uv run python infra/scripts/cost_cap.py drill            # let Azure really stop them once, check it, start again

`set-up` creates a Logic App that adds up the month's cost of both resource groups every 4 hours. At the limit it stops
the container apps and databases and closes the AI accounts to calls. Nothing is deleted, and nothing starts again by
itself. Azure reports cost hours late (up to a day), and some services cannot be paused; hence 90%.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
import uuid
from pathlib import Path
from typing import Any

import httpx

sys.path.insert(0, str(Path(__file__).parent))
import deploy

HOME, APP, LIMIT = "rg-ghidha-cost-cap", "logic-ghidha-cost-cap", "ghidha-both-projects"
MCP_GROUP = "rg-ghidha-mcp-dev"
ROLE = "GHIDHA cost cap: stop services"
COST_READER = "72fafb9e-0641-4937-9268-a91bfd8191a3"  # built-in Cost Management Reader
ACTIONS = [
    "Microsoft.App/*/read", "Microsoft.App/containerApps/stop/action",
    "Microsoft.DBforPostgreSQL/*/read", "Microsoft.DBforPostgreSQL/flexibleServers/stop/action",
    "Microsoft.CognitiveServices/*/read", "Microsoft.CognitiveServices/accounts/write",
]  # fmt: skip
APPS, DATABASES, MODELS = (
    "microsoft.app/containerapps", "microsoft.dbforpostgresql/flexibleservers", "microsoft.cognitiveservices/accounts",
)  # fmt: skip
VERSIONS = {APPS: "2024-03-01", DATABASES: "2024-08-01", MODELS: "2024-10-01"}
# Billed by use only: nothing is left to pay once the services above are stopped.
FREE_WHEN_IDLE = ("microsoft.app/", "microsoft.insights/components", "microsoft.keyvault/", "microsoft.managedidentity/",
                  "microsoft.operationalinsights/", "microsoft.storage/", "microsoft.alertsmanagement/")  # fmt: skip
ARM = "https://management.azure.com"
COST = "providers/Microsoft.CostManagement/query?api-version=2024-08-01"
MONTH: dict[str, Any] = {
    "type": "ActualCost", "timeframe": "MonthToDate",
    "dataset": {"granularity": "None", "aggregation": {"cost": {"name": "Cost", "function": "Sum"}}},
}  # fmt: skip


BUDGETS = "2023-11-01"
KEEP = ("category", "amount", "timeGrain", "timePeriod", "filter", "notifications")


def describe_budget(b: dict[str, Any]) -> str:
    p = b["properties"]
    group = (
        b["id"].split("/resourceGroups/")[1].split("/")[0] if "/resourceGroups/" in b["id"] else "whole subscription"
    )
    spent = p.get("currentSpend", {})
    lines = [f"{b['name']}  ({group}): {p['amount']:g} {spent.get('unit', '')}, spent {spent.get('amount', 0):.2f}"]
    for n in p.get("notifications", {}).values():
        runs = [g.rsplit("/", 1)[-1] for g in n.get("contactGroups") or []]
        kind = n.get("thresholdType", "Actual").lower()
        lines.append(
            f"    at {n['threshold']:g}% {kind}: email" + (f", and runs action group {', '.join(runs)}" if runs else "")
        )
    return "\n".join(lines)


class Azure:
    def __init__(self, http: httpx.AsyncClient, subscription: str) -> None:
        self.http, self.root = http, f"/subscriptions/{subscription}"

    async def call(self, method: str, path: str, version: str = "", body: Any = None, *, patient: bool = False) -> Any:
        params = {"api-version": version} if version else None
        for wait in [5, 10, 20, 30, 60, 0] if patient else [0]:
            r = await self.http.request(method, path, params=params, json=body)
            # A new identity or role takes a moment to be known everywhere; the cost service limits its callers.
            if not r.is_error or not wait or r.status_code not in (400, 403, 404, 429, 503):
                break
            await asyncio.sleep(wait)
        if r.is_error:
            raise deploy.Failed(f"{method} {path.split('?')[0]}: HTTP {r.status_code} {r.text[:300]}")
        return r.json() if r.content else {}

    async def register(self, provider: str) -> None:
        """A subscription must switch on a service once before its first use. Raw calls do not do that by themselves."""
        path = f"{self.root}/providers/{provider}"
        for attempt in range(36):
            if (await self.call("GET", path, "2021-04-01"))["registrationState"] == "Registered":
                return
            if attempt == 0:
                print(f"Switching on {provider} for this subscription; this can take a few minutes.")
                await self.call("POST", f"{path}/register", "2021-04-01")
            await asyncio.sleep(10)
        raise deploy.Failed(f"{provider} is still being switched on. Run this again in a few minutes.")

    async def groups(self, names: list[str]) -> list[str]:
        found = (await self.call("GET", f"{self.root}/resourcegroups", "2024-03-01"))["value"]
        wanted = {n.lower() for n in names}
        return [g["id"] for g in found if g["name"].lower() in wanted]

    async def resources(self, group: str) -> list[dict[str, Any]]:
        return list((await self.call("GET", f"{group}/resources", "2024-03-01"))["value"])

    async def spent(self, group: str) -> tuple[dict[str, float], str]:
        """This month's cost by resource type, and the currency."""
        by_type = MONTH | {"dataset": MONTH["dataset"] | {"grouping": [{"type": "Dimension", "name": "ResourceType"}]}}
        p = (await self.call("POST", f"{group}/{COST}", body=by_type, patient=True))["properties"]
        names = [c["name"] for c in p["columns"]]
        rows = [dict(zip(names, row, strict=True)) for row in p["rows"]]
        costs: dict[str, float] = {}
        for r in rows:
            kind = r["ResourceType"].lower()
            costs[kind] = costs.get(kind, 0) + r.get("Cost", r.get("cost", 0))
        return costs, rows[0]["Currency"] if rows else ""

    async def workflow(self) -> dict[str, Any] | None:
        path = f"{self.root}/resourceGroups/{HOME}/providers/Microsoft.Logic/workflows/{APP}"
        r = await self.http.get(path, params={"api-version": "2019-05-01"})
        if r.status_code == 404:
            return None
        r.raise_for_status()
        return dict(r.json())


def target(resource_id: str, kind: str) -> dict[str, Any]:
    return {"id": resource_id, "kind": kind}


def known_targets(flow: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not flow:
        return []
    value = flow["properties"]["definition"]["parameters"]["targets"]["defaultValue"]
    return [target(t["id"], t["kind"]) for t in value]


async def find_targets(az: Azure, groups: list[str], flow: dict[str, Any] | None) -> list[dict[str, Any]]:
    """What can be stopped. An AI account counts only if it is open now, or if an earlier set-up saw it open."""
    before = {t["id"].lower() for t in known_targets(flow)}
    found = []
    for group in groups:
        for r in await az.resources(group):
            kind = r["type"].lower()
            if kind == MODELS and r["id"].lower() not in before:
                account = await az.call("GET", r["id"], VERSIONS[MODELS])
                if account["properties"].get("publicNetworkAccess", "Enabled") != "Enabled":
                    continue
            if kind in VERSIONS:
                found.append(target(r["id"], kind))
    return found


def request(t: dict[str, Any], *, stop: bool) -> tuple[str, str, Any]:
    if t["kind"] == MODELS:
        return "PATCH", t["id"], {"properties": {"publicNetworkAccess": "Disabled" if stop else "Enabled"}}
    return "POST", f"{t['id']}/{'stop' if stop else 'start'}", None


def definition(groups: list[str], targets: list[dict[str, Any]], stop_at: float) -> dict[str, Any]:
    identity = {"type": "ManagedServiceIdentity", "audience": f"{ARM}/"}
    costs = {
        f"Cost_{i}": {
            "type": "Http", "runAfter": {},
            "inputs": {"method": "POST", "uri": f"{ARM}{g}/{COST}", "body": MONTH, "authentication": identity,
                       "retryPolicy": {"type": "exponential", "count": 6, "interval": "PT30S"}},
        }
        for i, g in enumerate(groups)
    }  # fmt: skip
    total = "float('0')"
    for name in costs:  # a month without cost has no rows; then the added [0] is the first one
        first = f"first(first(union(body('{name}')['properties']['rows'], createArray(createArray(0)))))"
        total = f"add({total}, float(string({first})))"

    def each(kinds: str, inputs: dict[str, Any]) -> dict[str, Any]:
        call = {"type": "Http", "inputs": inputs | {"authentication": identity}}
        return {
            "type": "Foreach",
            "foreach": f"@parameters('{kinds}')",
            "runAfter": {},
            "actions": {f"Stop_{kinds}": call},
        }

    def with_uri(models: bool) -> list[dict[str, Any]]:
        chosen = [t for t in targets if (t["kind"] == MODELS) is models]
        return [{"uri": f"{ARM}{request(t, stop=True)[1]}?api-version={VERSIONS[t['kind']]}"} for t in chosen]

    closed = {"properties": {"publicNetworkAccess": "Disabled"}}
    return {
        "$schema": "https://schema.management.azure.com/providers/Microsoft.Logic/schemas/2016-06-01/workflowdefinition.json#",
        "contentVersion": "1.0.0.0",
        "parameters": {
            "stopAt": {"type": "Float", "defaultValue": stop_at},
            "targets": {"type": "Array", "defaultValue": targets},
            "services": {"type": "Array", "defaultValue": with_uri(False)},
            "models": {"type": "Array", "defaultValue": with_uri(True)},
        },
        "triggers": {"every_4_hours": {"type": "Recurrence", "recurrence": {"frequency": "Hour", "interval": 4}}},
        "actions": costs
        | {
            "Spent": {"type": "Compose", "inputs": f"@{total}", "runAfter": {n: ["Succeeded"] for n in costs}},
            "Over_the_limit": {
                "type": "If", "runAfter": {"Spent": ["Succeeded"]},
                "expression": {"and": [{"greaterOrEquals": ["@outputs('Spent')", "@parameters('stopAt')"]}]},
                "actions": {
                    "Services": each("services", {"method": "POST", "uri": "@item()['uri']"}),
                    "Models": each("models", {"method": "PATCH", "uri": "@item()['uri']", "body": closed}),
                },
            },
        },
    }  # fmt: skip


async def put_workflow(
    az: Azure, location: str, groups: list[str], targets: list[dict[str, Any]], stop_at: float
) -> Any:
    body = {"location": location, "identity": {"type": "SystemAssigned"}, "tags": {"app": "ghidha-cost-cap"},
            "properties": {"state": "Enabled", "definition": definition(groups, targets, stop_at)}}  # fmt: skip
    path = f"{az.root}/resourceGroups/{HOME}/providers/Microsoft.Logic/workflows/{APP}"
    return await az.call("PUT", path, "2019-05-01", body, patient=True)


async def set_up(az: Azure, groups: list[str], a: argparse.Namespace, location: str, email: str) -> None:
    if not email:
        raise deploy.Failed("GHIDHA has no owner email (GHIDHA_OWNER_EMAIL), so nobody would be told. Pass --email.")
    spent = 0.0
    for group in groups:
        costs, currency = await az.spent(group)
        spent += sum(costs.values())
        if currency and currency != a.currency:
            raise deploy.Failed(f"Azure bills in {currency}, not {a.currency}. Pass --currency and an --amount in it.")
    stop_at = a.amount * a.stop_at / 100
    if spent >= stop_at and not a.yes:
        raise deploy.Failed(
            f"This month already cost {spent:.0f} {a.currency}, so both projects would stop at once. "
            "Add --yes if you want that, or pass a higher --amount."
        )
    await az.register("Microsoft.Logic")
    await az.call("PUT", f"{az.root}/resourcegroups/{HOME}", "2024-03-01", {"location": location})
    targets = await find_targets(az, groups, await az.workflow())
    flow = await put_workflow(az, location, groups, targets, stop_at)

    seed = uuid.uuid5(uuid.NAMESPACE_URL, az.root + ROLE)
    role = f"{az.root}/providers/Microsoft.Authorization/roleDefinitions/{seed}"
    rights = {
        "roleName": ROLE,
        "type": "CustomRole",
        "assignableScopes": [az.root],
        "permissions": [{"actions": ACTIONS}],
    }
    await az.call("PUT", role, "2022-04-01", {"properties": rights})
    reader = f"{az.root}/providers/Microsoft.Authorization/roleDefinitions/{COST_READER}"
    principal = flow["identity"]["principalId"]
    for group in groups:
        for r in (role, reader):
            name = uuid.uuid5(uuid.NAMESPACE_URL, f"{group.lower()}|{r}|{principal}")
            body = {
                "properties": {"roleDefinitionId": r, "principalId": principal, "principalType": "ServicePrincipal"}
            }
            path = f"{group}/providers/Microsoft.Authorization/roleAssignments/{name}"
            await az.call("PUT", path, "2022-04-01", body, patient=True)

    # The notices by email. This budget counts both groups together.
    path = f"{az.root}/providers/Microsoft.Consumption/budgets/{LIMIT}"
    r = await az.http.get(path, params={"api-version": BUDGETS})
    old = r.json() if r.is_success else {}
    notice = {"enabled": True, "operator": "GreaterThanOrEqualTo", "contactEmails": [email]}
    names = [g.rsplit("/", 1)[-1] for g in groups]
    body = {
        **({"eTag": old["eTag"]} if "eTag" in old else {}),
        "properties": {
            "category": "Cost", "amount": a.amount, "timeGrain": "Monthly",
            "timePeriod": old.get("properties", {}).get("timePeriod") or {"startDate": time.strftime("%Y-%m-01T00:00:00Z")},
            "filter": {"dimensions": {"name": "ResourceGroupName", "operator": "In", "values": names}},
            "notifications": {
                "half": notice | {"threshold": 50}, "near": notice | {"threshold": 80}, "stop": notice | {"threshold": a.stop_at},
                "forecast": notice | {"threshold": 100, "thresholdType": "Forecasted"},
            },
        },
    }  # fmt: skip
    await az.call("PUT", path, BUDGETS, body)
    await check_budgets(az, groups, a.amount)
    print(f"Limit {a.amount} {a.currency} a month for {' and '.join(names)} together; services stop at {stop_at:.0f}.")

    spent = await run_once(az)
    print(f"Azure ran the check itself: {spent:.2f} {a.currency} so far this month.")


async def check_budgets(az: Azure, groups: list[str], amount: int | None = None) -> None:
    """Warn about any budget that can start something by itself. With `amount`, give the older budgets of these two
    groups, which only send email, the same amount."""
    for scope in [az.root, *groups]:
        for b in (await az.call("GET", f"{scope}/providers/Microsoft.Consumption/budgets", BUDGETS))["value"]:
            p = b["properties"]
            if any(n.get("contactGroups") for n in p.get("notifications", {}).values()):
                print("CHECK THIS BUDGET, it can start an action by itself:\n" + describe_budget(b))
            elif amount and scope != az.root and p["amount"] != amount:
                kept = {k: v for k, v in p.items() if k in KEEP} | {"amount": amount}
                await az.call("PUT", b["id"], BUDGETS, {"eTag": b.get("eTag"), "properties": kept})
                print(f"{b['name']}: {p['amount']:g} is now {amount}")


async def run_once(az: Azure) -> float:
    """Start the Logic App now, wait for it, and return the cost it saw."""
    flow = await az.workflow()
    assert flow
    began = {r["name"] for r in (await az.call("GET", f"{flow['id']}/runs", "2019-05-01"))["value"]}
    for _ in range(6):  # until the new role assignments work
        await az.call("POST", f"{flow['id']}/triggers/every_4_hours/run", "2019-05-01")
        run: dict[str, Any] = {}
        for _ in range(60):
            runs = (await az.call("GET", f"{flow['id']}/runs", "2019-05-01"))["value"]
            run = next((r for r in runs if r["name"] not in began), {})
            if run and run["properties"]["status"] not in ("Running", "Waiting"):
                break
            await asyncio.sleep(5)
        if not run:
            continue
        began.add(run["name"])
        r = await az.http.get(f"{run['id']}/actions/Spent", params={"api-version": "2019-05-01"})
        link = r.json().get("properties", {}).get("outputsLink", {}).get("uri") if r.is_success else None
        if link:
            async with httpx.AsyncClient(timeout=30) as plain:  # a signed link; it must not get our token
                return float((await plain.get(link)).json())
        await asyncio.sleep(30)
    raise deploy.Failed("Azure could not read the costs. THE LIMIT IS NOT ACTIVE. Run set-up again in 10 minutes.")


async def switch(az: Azure, targets: list[dict[str, Any]], *, stop: bool) -> None:
    # Databases first when starting, so that the apps find them.
    order = sorted(targets, key=lambda t: (t["kind"] == APPS) is not stop)
    for t in order:
        method, path, body = request(t, stop=stop)
        name = t["id"].rsplit("/", 1)[-1]
        try:
            await az.call(method, path, VERSIONS[t["kind"]], body)
            print(f"  {'stopping' if stop else 'starting'} {name}")
        except deploy.Failed as exc:
            print(f"  {name}: {str(exc)[-200:]}")


async def is_stopped(az: Azure, t: dict[str, Any]) -> bool:
    p = (await az.call("GET", t["id"], VERSIONS[t["kind"]]))["properties"]
    if t["kind"] == MODELS:
        return bool(p.get("publicNetworkAccess") == "Disabled")
    return (p.get("state") or p.get("runningStatus")) == "Stopped"


async def drill(az: Azure, groups: list[str]) -> None:
    flow = await az.workflow()
    if not flow:
        raise deploy.Failed("Run set-up first")
    targets, location = known_targets(flow), flow["location"]
    limit = float(flow["properties"]["definition"]["parameters"]["stopAt"]["defaultValue"])
    try:
        await put_workflow(az, location, groups, targets, 0)
        await run_once(az)
        left = targets
        for _ in range(60):
            left = [t for t in left if not await is_stopped(az, t)]
            if not left:
                break
            await asyncio.sleep(10)
    finally:
        await put_workflow(az, location, groups, targets, limit)
        await switch(az, targets, stop=False)
    if left:
        raise deploy.Failed(f"The limit did NOT stop: {', '.join(t['id'].rsplit('/', 1)[-1] for t in left)}")
    print(
        f"PASS: Azure stopped all {len(targets)} services. They are starting again; the limit is back at {limit:.0f}."
    )


async def show(az: Azure, groups: list[str], currency: str) -> None:
    days, total, fixed = max(1, time.gmtime().tm_mday), 0.0, 0.0
    flow = await az.workflow()
    targets = await find_targets(az, groups, flow)
    covered = {t["id"].lower() for t in known_targets(flow)}
    for group in groups:
        costs, unit = await az.spent(group)
        currency = unit or currency
        total += sum(costs.values())
        print(f"\n{group.rsplit('/', 1)[-1]}: {sum(costs.values()):.2f} {currency} this month")
        for kind, cost in sorted(costs.items(), key=lambda x: -x[1])[:12]:
            pausable = kind in VERSIONS or kind.startswith(FREE_WHEN_IDLE)
            fixed += 0 if pausable else cost / days
            print(f"  {cost:10.2f}  {kind}" + ("" if pausable else "   <- keeps costing after a stop"))
    print(
        f"\nBoth together: {total:.2f} {currency}. About {fixed:.0f} {currency} a day cannot be paused, only deleted."
    )
    print("Stopped at the limit:")
    for t in targets:
        state = "stopped now" if await is_stopped(az, t) else "running"
        print(
            f"  {t['id'].rsplit('/', 1)[-1]} ({state})"
            + ("" if t["id"].lower() in covered else "  NOT COVERED: run set-up")
        )
    await check_budgets(az, groups)
    if not flow:
        print("\nNO LIMIT IS ACTIVE. Run: uv run python infra/scripts/cost_cap.py set-up")
        return
    stop_at = float(flow["properties"]["definition"]["parameters"]["stopAt"]["defaultValue"])
    runs = (await az.call("GET", f"{flow['id']}/runs", "2019-05-01"))["value"]
    last = f"{runs[0]['properties']['status']} at {runs[0]['properties']['startTime'][:16]} UTC" if runs else "never"
    print(f"\nLimit active: stops at {stop_at:.0f} {currency}. Last check by Azure: {last}.")


async def main(a: argparse.Namespace) -> int:
    ghidha = deploy.ghidha_settings(a.ghidha.resolve())
    credential = deploy.credential(deploy.tenant_of(ghidha["subscription"]))
    async with credential, httpx.AsyncClient(base_url=ARM, timeout=90) as http:
        http.headers["authorization"] = f"Bearer {(await credential.get_token(f'{ARM}/.default')).token}"
        az = Azure(http, ghidha["subscription"])
        groups = await az.groups([ghidha["MCP_GHIDHA_RESOURCE_GROUP"], a.mcp_group])
        await act(az, groups, a, ghidha["location"], a.email or ghidha["MCP_OWNER_EMAIL"])
    return 0


async def act(az: Azure, groups: list[str], a: argparse.Namespace, location: str, email: str) -> None:
    if a.command == "set-up":
        await set_up(az, groups, a, location, email)
    elif a.command == "drill":
        await drill(az, groups)
    elif a.command in ("stop", "start"):
        flow = await az.workflow()
        await switch(az, known_targets(flow) or await find_targets(az, groups, flow), stop=a.command == "stop")
    else:
        await show(az, groups, a.currency)


def arguments(argv: list[str] | None = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("command", nargs="?", default="show", choices=["show", "set-up", "stop", "start", "drill"])
    p.add_argument("--amount", type=int, default=35000, help="for both projects together, per month")
    p.add_argument("--stop-at", type=int, default=90, choices=range(1, 101), metavar="PERCENT")
    p.add_argument("--currency", default="INR")
    p.add_argument("--email")
    p.add_argument("--yes", action="store_true", help="set the limit even if it stops both projects right away")
    p.add_argument("--mcp-group", default=MCP_GROUP)
    p.add_argument("--ghidha", type=Path, default=deploy.ROOT.parent / "ghidha-v2")
    return p.parse_args(argv)


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main(arguments())))
    except (deploy.Failed, httpx.HTTPError) as exc:
        print(f"\nSTOPPED: {exc}")
        sys.exit(1)
