"""Command line: `ghidha-mcp install` for people, `serve` for clients, `watch` for the daily job."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import json
import sys
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

from ghidha_mcp import __version__


def out(text: str = "") -> None:
    print(text, flush=True)


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):  # Arabic output on a Windows console
        with contextlib.suppress(AttributeError, ValueError):
            stream.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    p = argparse.ArgumentParser(prog="ghidha-mcp", description="Regulatory change desk for GCC food law (MCP server)")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="cmd", required=True)

    keys = "claude-code, claude-desktop, codex, cursor, vscode, windsurf, gemini"
    for name, text in (("install", "connect this server to your AI tools"), ("uninstall", "remove it again")):
        c = sub.add_parser(name, help=text)
        c.add_argument("clients", nargs="*", help=f"default: every tool found on this computer. One of: {keys}")
        if name == "install":
            c.add_argument("--url", help="connect to a deployed server instead, e.g. https://host/mcp")
            c.add_argument("--print", action="store_true", dest="show", help="print the entry for any other MCP client")

    c = sub.add_parser("serve", help="run the MCP server (stdio)")
    c.add_argument("--http", action="store_true", help="Streamable HTTP instead of stdio")
    sub.add_parser("demo", help="see the whole use case offline, with invented text")
    c = sub.add_parser("doctor", help="check the setup")
    c.add_argument("--live", action="store_true", help="also read one official page (uses web credits)")
    sub.add_parser("set-key", help="store your Firecrawl key on this computer")
    c = sub.add_parser("watch", help="check watched pages and print the change brief (the daily job)")
    c.add_argument("jurisdictions", nargs="*", metavar="COUNTRY", help="AE SA QA KW OM BH; default all")
    c.add_argument("--report", action="store_true", help="send every change to GHIDHA for review")
    c = sub.add_parser("report", help="send one detected change to GHIDHA for review")
    c.add_argument("web_key")
    c.add_argument("--yes", action="store_true", help="do not ask for confirmation")
    sub.add_parser("export-contracts", help="write contracts/*.json from the code (run in the repository)")

    a = p.parse_args(argv)
    if a.cmd in ("install", "uninstall"):
        sys.exit(_install(a))
    commands: dict[str, Any] = {
        "serve": _serve,
        "demo": _demo,
        "doctor": _doctor,
        "set-key": _set_key,
        "watch": _watch,
        "report": _report,
        "export-contracts": _export,
    }
    sys.exit(_run(commands[a.cmd](a)))


def _run(work: Coroutine[Any, Any, int]) -> int:
    from pydantic import ValidationError

    from ghidha_mcp.errors import GhidhaError

    try:
        return asyncio.run(work)
    except KeyboardInterrupt:
        return 130
    except GhidhaError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except ValidationError as exc:
        print("Configuration problem:", *(f"  {e['msg']}" for e in exc.errors()), sep="\n", file=sys.stderr)
        return 2


def _install(a: argparse.Namespace) -> int:
    from ghidha_mcp.installer import InstallError, Launch, clients, local_launch, shell_command, snippet

    url = getattr(a, "url", None)
    if url and not url.startswith(("https://", "http://127.0.0.1", "http://localhost")):
        out("--url must start with https://")
        return 2
    if getattr(a, "show", False):
        out(snippet(Launch(url=url) if url else local_launch()))
        return 0
    known = {c.key: c for c in clients()}
    if unknown := set(a.clients) - set(known):
        out(f"Unknown tool: {', '.join(sorted(unknown))}. Choose from: {', '.join(known)}")
        return 2
    chosen = [known[k] for k in a.clients] or [c for c in known.values() if c.found]
    launch = Launch(url=url) if url else local_launch()
    if not chosen:
        out("No supported AI tool was found. Add this to your tool's MCP settings:\n")
        out(snippet(launch))
        return 1
    done = failed = 0
    for c in chosen:
        try:
            if a.cmd == "uninstall":
                out(f"  {'removed' if c.remove(c.path) else 'not installed':<14}{c.label}")
                continue
            if url and not c.supports_url:
                out(f"  {'skipped':<14}{c.label}: add {url} under Settings > Connectors")
                continue
            c.install(c.path, launch)
            done += 1
            out(f"  {'connected':<14}{c.label}")
        except (InstallError, OSError) as exc:
            failed += 1
            out(f"  {'FAILED':<14}{c.label}: {exc}")
    if a.cmd == "install" and done:
        out('\nRestart the tool, then ask: "What changed in Saudi food import rules? Use ghidha."')
        if not url:
            out(f"\nTo add your Firecrawl key:  {shell_command('set-key')}")
            out(f"To check the setup:         {shell_command('doctor --live')}")
    if failed:
        out("\nFor a tool that failed, add this by hand:\n" + snippet(launch))
    return 1 if failed else 0


async def _serve(a: argparse.Namespace) -> int:
    from ghidha_mcp import telemetry
    from ghidha_mcp.container import open_services
    from ghidha_mcp.server import build_server, http_app
    from ghidha_mcp.settings import get_settings

    s = get_settings()
    telemetry.configure(s)
    if not a.http:
        async with open_services(s) as services, services.background():
            await build_server(services).run_stdio_async()
        return 0

    import httpx
    import uvicorn

    protected = bool(s.entra_tenant_id and s.entra_client_id)
    if not protected and s.http_host not in ("127.0.0.1", "localhost", "::1"):
        print("Refusing to listen on a network address without Entra sign-in configured.", file=sys.stderr)
        return 2
    async with open_services(s) as services, httpx.AsyncClient(timeout=10) as entra:
        app = http_app(services, auth_http=entra if protected else None)
        config = uvicorn.Config(
            app, host=s.http_host, port=s.http_port, log_config=None, access_log=False,
            timeout_graceful_shutdown=25, server_header=False,
        )  # fmt: skip
        await uvicorn.Server(config).serve()
    return 0


async def _demo(_: argparse.Namespace) -> int:
    from ghidha_mcp.demo import run_demo

    await run_demo(out)
    return 0


async def _watch(a: argparse.Namespace) -> int:
    from ghidha_mcp import telemetry
    from ghidha_mcp.auth import LOCAL
    from ghidha_mcp.container import open_services
    from ghidha_mcp.errors import InvalidInput
    from ghidha_mcp.models import Jurisdiction, Principal
    from ghidha_mcp.settings import get_settings
    from ghidha_mcp.tools.get_watch_status import describe_status

    s = get_settings()
    telemetry.configure(s)
    try:
        wanted = [Jurisdiction(j.upper()) for j in a.jurisdictions]
    except ValueError as exc:
        raise InvalidInput(f"{exc}. Use {', '.join(Jurisdiction)}.") from exc
    who = LOCAL
    if s.env == "azure":
        who = Principal(
            tenant_id=s.service_tenant_id,
            user_id="watcher",
            client_id=s.azure_client_id or "watcher",
            scopes=LOCAL.scopes,
            is_service=True,
        )
    async with open_services(s) as services:
        run = await services.watch.start(wanted, who, auto_report=a.report)
        while True:
            await services.worker.drain()
            status = await services.watch.status(run.handle, who)
            if status.status == "done":
                break
            await asyncio.sleep(2)  # another replica holds the last pages
        if a.report:
            await services.reports.report_missed(who)
        await services.reports.deliver()
    out(describe_status(status))
    # All pages failing means the reader or the network is broken: make the job run red.
    return 1 if status.counts.get("failed", 0) == status.total else 0


async def _report(a: argparse.Namespace) -> int:
    from ghidha_mcp.auth import LOCAL
    from ghidha_mcp.container import open_services
    from ghidha_mcp.settings import get_settings

    async with open_services(get_settings()) as services:
        page, change = await services.reports.preview(a.web_key, LOCAL)
        out(f"{page.snapshot.url}\nCorpus keys: {', '.join(change.source.citation_keys) or 'none'}\n\n{change.diff}\n")
        if not a.yes and (await asyncio.to_thread(input, "Send this change for review? [y/N] ")).lower() != "y":
            out("Nothing was sent.")
            return 1
        r = await services.reports.report(a.web_key, LOCAL)
        out(f"{r.status}: {r.detail}")
    return 0


async def _doctor(a: argparse.Namespace) -> int:
    from ghidha_mcp.allowlist import load_allowlist
    from ghidha_mcp.auth import LOCAL
    from ghidha_mcp.container import open_services
    from ghidha_mcp.errors import GhidhaError
    from ghidha_mcp.installer import clients, shell_command
    from ghidha_mcp.settings import get_settings

    s = get_settings()
    problems = 0

    def line(ok: bool | None, what: str, detail: str) -> None:
        out(f"  {'ok  ' if ok else 'FAIL' if ok is False else 'note'}  {what}: {detail}")

    allowlist = load_allowlist(s.allowlist_path)
    line(True, "Allowlist", f"{len(allowlist.entries)} hosts, version {allowlist.version}")
    line(
        True if s.firecrawl_api_key or s.self_hosted_firecrawl else None,
        "Firecrawl key",
        "set" if s.firecrawl_api_key else f"not set; run {shell_command('set-key')}",
    )
    ai = bool(s.azure_openai_endpoint and s.azure_openai_deployment)
    line(ai or None, "Azure OpenAI brief", s.azure_openai_deployment or "not set; briefs show line counts and the diff")
    line(bool(s.ghidha_api_url) or None, "GHIDHA", s.ghidha_api_url or "not set; reports wait in the local queue")
    for c in clients():
        if c.found:
            text = c.path.read_text(encoding="utf-8", errors="replace") if c.path.exists() else ""
            line('"ghidha"' in text or "mcp_servers.ghidha" in text or None, c.label, str(c.path))
    try:
        async with open_services(s) as services:
            await services.repo.ping()
            line(True, "Storage", str(s.postgres_host or s.home))
            if a.live:
                try:
                    page = await services.pages.fetch("https://www.sfda.gov.sa/en/regulations", LOCAL, fresh=True)
                    line(True, "Live read", f"{page.snapshot.url}, {page.snapshot.chars} characters")
                except GhidhaError as exc:
                    problems += 1
                    line(False, "Live read", str(exc))
    except Exception as exc:
        problems += 1
        line(False, "Storage", f"{type(exc).__name__}: {exc}")
    return 1 if problems else 0


async def _set_key(_: argparse.Namespace) -> int:
    """Typed, not passed as an argument, so it stays out of shell history and AI tool configs."""
    import getpass

    from ghidha_mcp.settings import home_dir

    key = (await asyncio.to_thread(getpass.getpass, "Firecrawl API key (not shown): ")).strip()
    if not key or any(c.isspace() for c in key):
        out("That is not a key. Nothing was saved.")
        return 1
    out(f"Saved in {await asyncio.to_thread(save_setting, home_dir() / '.env', 'MCP_FIRECRAWL_API_KEY', key)}")
    out("Restart your AI tool so it picks up the key.")
    return 0


def save_setting(path: Path, name: str, value: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    lines = [x for x in lines if not x.startswith(f"{name}=")] + [f"{name}={value}"]
    path.touch(mode=0o600)
    path.chmod(0o600)  # touch leaves the rights of an existing file alone
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


async def _export(_: argparse.Namespace) -> int:
    from ghidha_mcp.contracts import candidate_schema, tools_contract

    root = Path("contracts")
    for name, data in (("tools.v1.json", await tools_contract()), ("corpus-candidate.v1.json", candidate_schema())):
        (root / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
        out(f"wrote {root / name}")
    return 0
