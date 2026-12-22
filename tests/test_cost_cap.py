"""The cost limit against a small stand-in for Azure, which also runs the Logic App's own definition."""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

import httpx
import pytest

sys.path.insert(0, str(Path("infra/scripts").resolve()))
import cost_cap
import deploy

SUB = "/subscriptions/s"
G1, G2 = f"{SUB}/resourceGroups/rg-ghidha-dev", f"{SUB}/resourceGroups/rg-ghidha-mcp-dev"
APP1, APP2 = f"{G1}/providers/Microsoft.App/containerApps/api", f"{G2}/providers/Microsoft.App/containerApps/mcp"
PG = f"{G2}/providers/Microsoft.DBforPostgreSQL/flexibleServers/pg"
AI = f"{G1}/providers/Microsoft.CognitiveServices/accounts/ai"
PRIVATE = f"{G1}/providers/Microsoft.CognitiveServices/accounts/private"
SEARCH = f"{G1}/providers/Microsoft.Search/searchServices/srch"
OLD = f"{G1}/providers/Microsoft.Consumption/budgets/budget-ghidha"
GUARD = f"{SUB}/providers/Microsoft.Consumption/budgets/guard"


class FakeAzure:
    def __init__(self) -> None:
        self.costs = {G1: {"microsoft.search/searchservices": 9000.0, "microsoft.app/containerapps": 1000.5}, G2: {}}
        self.currency = "INR"
        self.state = {APP1: "Running", APP2: "Running", PG: "Ready", AI: "Enabled", PRIVATE: "Disabled"}
        notice = {"enabled": True, "operator": "GreaterThan", "threshold": 80, "contactEmails": ["o@x.test"]}
        self.objects: dict[str, dict] = {
            OLD: {"properties": {"amount": 500.0, "category": "Cost", "notifications": {"a": notice}}},
            GUARD: {
                "properties": {
                    "amount": 500.0,
                    "notifications": {"a": notice | {"contactGroups": ["/x/ag-cost-guard"]}},
                }
            },
        }
        self.runs: list[dict] = []
        self.spent = 0.0
        self.logic_apps = "NotRegistered"

    def rows(self, group: str, by_type: bool) -> list[list]:
        costs = self.costs[group]
        if by_type:
            return [[v, k, self.currency] for k, v in costs.items()]
        return [[sum(costs.values()), self.currency]] if costs else []

    def run_logic_app(self) -> None:
        """Follows the definition itself: its queries, its sum, its limit and its calls."""
        d = next(o for p, o in self.objects.items() if p.endswith(cost_cap.APP))["properties"]["definition"]
        answers = {}
        for name, action in d["actions"].items():
            if name.startswith("Cost_"):
                group = (
                    action["inputs"]["uri"].removeprefix(cost_cap.ARM).split("/providers/Microsoft.CostManagement")[0]
                )
                answers[name] = {
                    "properties": {"rows": self.rows(group, "grouping" in action["inputs"]["body"]["dataset"])}
                }
        functions = {
            "body": answers.__getitem__, "first": lambda x: x[0], "union": lambda a, b: a + b, "float": float,
            "createArray": lambda *x: list(x), "string": str, "add": lambda a, b: a + b,
        }  # fmt: skip
        self.spent = eval(d["actions"]["Spent"]["inputs"].removeprefix("@"), functions)
        values = {k: v["defaultValue"] for k, v in d["parameters"].items()}
        if self.spent >= values["stopAt"]:
            for each in d["actions"]["Over_the_limit"]["actions"].values():
                kind = re.fullmatch(r"@parameters\('(\w+)'\)", each["foreach"]).group(1)
                call = next(iter(each["actions"].values()))["inputs"]
                for item in values[kind]:
                    self.change(call["method"], item["uri"].removeprefix(cost_cap.ARM).split("?")[0], call.get("body"))
        self.runs.insert(0, {"id": f"/run{len(self.runs)}", "name": f"r{len(self.runs)}",
                             "properties": {"status": "Succeeded", "startTime": "2026-12-22T15:00:00Z"}})  # fmt: skip

    def change(self, method: str, path: str, body) -> None:
        if method == "PATCH":
            self.state[path] = body["properties"]["publicNetworkAccess"]
        else:
            resource, verb = path.rsplit("/", 1)
            self.state[resource] = "Stopped" if verb == "stop" else "Running"

    def __call__(self, r: httpx.Request) -> httpx.Response:
        path, body = r.url.path, json.loads(r.content) if r.content else None
        ok = lambda x: httpx.Response(200, json=x)  # noqa: E731
        if path.endswith("/providers/Microsoft.Logic/register"):
            self.logic_apps = "Registered"
            return ok({})
        if path.endswith("/providers/Microsoft.Logic"):
            return ok({"registrationState": self.logic_apps})
        if "Microsoft.Logic" in path and r.method == "PUT" and self.logic_apps != "Registered":
            return httpx.Response(409, json={"error": {"code": "MissingSubscriptionRegistration"}})
        if path.endswith("/resourcegroups"):
            return ok(
                {"value": [{"name": g.rsplit("/", 1)[-1], "id": g} for g in (G1, G2, f"{SUB}/resourceGroups/other")]}
            )
        if path.endswith("/resources"):
            every = [*self.state, SEARCH]
            return ok(
                {"value": [{"id": i, "type": "/".join(i.split("/")[6:8])} for i in every if i.startswith(path[:-10])]}
            )
        if path.endswith("CostManagement/query"):
            rows = self.rows(path.split("/providers/")[0], by_type=True)
            return ok(
                {"properties": {"columns": [{"name": n} for n in ("Cost", "ResourceType", "Currency")], "rows": rows}}
            )
        if path.endswith("/budgets"):
            return ok(
                {
                    "value": [
                        {"id": p, "name": p.rsplit("/", 1)[-1]} | o
                        for p, o in self.objects.items()
                        if p.rsplit("/", 1)[0] == path
                    ]
                }
            )
        if path.endswith("/triggers/every_4_hours/run"):
            self.run_logic_app()
            return httpx.Response(202)
        if path.endswith("/runs"):
            return ok({"value": self.runs})
        if path.endswith("/actions/Spent"):
            return ok({"properties": {"outputsLink": {"uri": "https://signed.test/x"}}})
        if path in self.state and r.method == "GET":
            s = self.state[path]
            return ok(
                {"properties": {"publicNetworkAccess": s, "runningStatus": s} | ({"state": s} if path == PG else {})}
            )
        if path.rsplit("/", 1)[0] in self.state or path in self.state:
            self.change(r.method, path, body)
            return httpx.Response(202)
        if r.method == "PUT":
            self.objects[path] = {"id": path} | body | {"identity": {"principalId": "p"}}
            return ok(self.objects[path])
        return ok(self.objects[path]) if path in self.objects else httpx.Response(404)


@pytest.fixture
def azure(monkeypatch):
    fake = FakeAzure()

    async def no_wait(_: float) -> None: ...

    real = httpx.AsyncClient
    signed = httpx.MockTransport(
        lambda r: httpx.Response(500 if "authorization" in r.headers else 200, json=fake.spent)
    )
    monkeypatch.setattr(cost_cap.httpx, "AsyncClient", lambda **_: real(transport=signed))
    monkeypatch.setattr(cost_cap.asyncio, "sleep", no_wait)
    http = real(transport=httpx.MockTransport(fake), base_url=cost_cap.ARM, headers={"authorization": "Bearer t"})
    return fake, cost_cap.Azure(http, "s")


async def do(az, *argv: str) -> None:
    await cost_cap.act(az, [G1, G2], cost_cap.arguments([*argv]), "uaenorth", "owner@x.test")


async def test_both_projects_share_one_limit_and_running_services_are_left_alone_below_it(azure, capsys) -> None:
    fake, az = azure
    await do(az, "set-up")
    shown = capsys.readouterr().out
    assert "stop at 31500" in shown and "10000.50 INR so far" in shown  # one group has no cost rows at all
    assert fake.state[APP1] == "Running" and fake.state[AI] == "Enabled"
    b = next(o for p, o in fake.objects.items() if p.endswith(cost_cap.LIMIT))["properties"]
    assert b["amount"] == 35000 and b["filter"]["dimensions"]["values"] == ["rg-ghidha-dev", "rg-ghidha-mcp-dev"]
    assert fake.objects[OLD]["properties"]["amount"] == 35000  # the old 500 of GHIDHA
    assert fake.objects[GUARD]["properties"]["amount"] == 500 and "CHECK THIS BUDGET" in shown


async def test_stops_everything_that_can_be_stopped_when_the_sum_reaches_the_limit(azure, capsys) -> None:
    fake, az = azure
    await do(az, "set-up")
    fake.costs[G1], fake.costs[G2] = {"x/y": 20000.0}, {"x/y": 11499.0}
    fake.run_logic_app()
    assert fake.state[APP1] == "Running"
    fake.costs[G2] = {"x/y": 11500.0}  # neither project alone is near the limit
    fake.run_logic_app()
    assert fake.state == {APP1: "Stopped", APP2: "Stopped", PG: "Stopped", AI: "Disabled", PRIVATE: "Disabled"}
    fake.state[PG] = "Ready"  # Azure starts a stopped database again after 7 days
    fake.run_logic_app()
    assert fake.state[PG] == "Stopped"
    await do(az, "set-up", "--amount", "50000")  # while stopped: the AI account must stay on the list
    await do(az, "start")
    assert fake.state[AI] == "Enabled" and fake.state[APP2] == "Running" and fake.state[PRIVATE] == "Disabled"


async def test_drill_really_stops_and_then_restores(azure, capsys) -> None:
    fake, az = azure
    await do(az, "set-up")
    await do(az, "drill")
    assert "PASS: Azure stopped all 4 services" in capsys.readouterr().out
    assert fake.state[APP1] == "Running" and fake.state[AI] == "Enabled"
    fake.run_logic_app()
    assert fake.state[APP1] == "Running"  # the real limit is back


async def test_show_says_what_is_missing_and_what_keeps_costing(azure, capsys) -> None:
    _, az = azure
    await do(az)
    assert "NO LIMIT IS ACTIVE" in capsys.readouterr().out
    await do(az, "set-up")
    await do(az)
    shown = capsys.readouterr().out
    assert "microsoft.search/searchservices   <- keeps costing" in shown and "Limit active: stops at 31500 INR" in shown
    assert "NOT COVERED" not in shown


async def test_refuses_another_currency_before_creating_anything(azure) -> None:
    fake, az = azure
    fake.currency = "USD"
    with pytest.raises(deploy.Failed, match="bills in USD"):
        await do(az, "set-up")
    assert set(fake.objects) == {OLD, GUARD}


async def test_asks_before_a_limit_that_would_stop_everything_at_once(azure) -> None:
    fake, az = azure
    fake.costs[G2] = {"x/y": 30000.0}
    with pytest.raises(deploy.Failed, match="would stop at once"):
        await do(az, "set-up")
    assert fake.state[APP1] == "Running" and set(fake.objects) == {OLD, GUARD}
    await do(az, "set-up", "--yes")
    assert fake.state[APP1] == "Stopped"
